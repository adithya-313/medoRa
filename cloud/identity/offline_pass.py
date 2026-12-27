"""The offline pass: what lets a counter keep selling when the internet is gone.

While online, the counter asks for a pass every now and then. The pass is a signed note: "Asha, cashier in this shop, may do
these things on this device until 21:40". Without internet, the desktop app checks the signature with a public key it
already has (desktop/src/identity/offline_pass.ts), so nobody can edit the note to get more rights or more time.

What the pass is not: the API never accepts it as a login. It has another issuer, another audience and another type than an
access token. When the internet is back, the counter signs in normally and the API checks everything again.

Limit: a job that ends while a counter is offline stays usable there until the pass runs out, at most 12 hours.
"""

from __future__ import annotations

import json
import os
import secrets
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)

from cloud.identity.proofs import PUBLIC_KEY_FIELDS
from cloud.identity.tokens import ALGORITHM

PASS_TYPE = "medora-offline+jwt"
AUDIENCE = "medora-desktop-offline"
TIME_FORMAT = "%Y%m%dT%H%M%SZ"


class OfflineKeys:
    """The private keys that sign offline passes, one file per key in one folder.

    A file name starts with the time the key was made, such as 20261227T083000Z-9f2c41aa.pem. The newest key signs. Older
    ones are only published, so that passes signed by them stay valid. The files are read for every pass, so a new key works
    without a restart. The folder must be readable by the API only and must never be committed.
    """

    def __init__(self, folder: Path) -> None:
        """Remember the folder."""
        self.folder = folder

    def files(self) -> list[Path]:
        """List the key files, oldest first. The time at the start of the name makes this the alphabetical order."""
        return sorted(self.folder.glob("*.pem"))

    def newest(self) -> tuple[str, ec.EllipticCurvePrivateKey]:
        """Return ID and private key of the newest key.

        Raises:
            RuntimeError: If the folder has none. Create one with: python -m cloud.identity.rotate_offline_key <folder>
        """
        files = self.files()
        if not files:
            raise RuntimeError(f"no signing key in {self.folder}; run cloud.identity.rotate_offline_key")
        return files[-1].stem, read_key(files[-1])

    def find_public(self, key_id: str) -> ec.EllipticCurvePublicKey | None:
        """The public half of a key, also of one that was deleted long ago. None: never one of ours.

        A counter can be without internet for longer than a key lives. Its sales still have to be proved when they arrive.
        """
        # The name comes from outside. Comparing it with the names that exist keeps it from becoming a path.
        for path in (*self.files(), *sorted(self.folder.glob("*.pub"))):
            if path.stem == key_id:
                if path.suffix == ".pem":
                    return read_key(path).public_key()
                key = load_pem_public_key(path.read_bytes())
                return key if isinstance(key, ec.EllipticCurvePublicKey) else None
        return None

    def published(self) -> dict[str, Any]:
        """Return all public keys in the usual format (JWKS)."""
        return {"keys": [public_jwk(path.stem, read_key(path)) for path in self.files()]}


def read_key(path: Path) -> ec.EllipticCurvePrivateKey:
    """Read one private key. Raises ValueError if the file contains another kind of key."""
    key = load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValueError(f"{path.name} is not an elliptic-curve key")
    return key


def public_jwk(key_id: str, key: ec.EllipticCurvePrivateKey) -> dict[str, str]:
    """Describe the public half of a key as JSON."""
    jwk: dict[str, Any] = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    return {
        **{name: jwk[name] for name in PUBLIC_KEY_FIELDS},
        "kid": key_id,
        "alg": ALGORITHM,
        "use": "sig",
    }


def rotate_key(folder: Path, now: datetime, pass_lifetime: timedelta) -> tuple[str, list[str]]:
    """Make a new signing key and delete the ones that no valid pass can need any more.

    Example with passes that live 12 hours: key A was replaced by key B at 08:00. The last pass signed by A ends at 20:00 at
    the latest. A rotation after 20:00 deletes A; an earlier one keeps it.

    Args:
        folder: Where the keys are. Created if needed.
        now: Current time in UTC.
        pass_lifetime: How long passes live.

    Returns:
        The new key's ID and the IDs of the deleted keys.
    """
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_id = f"{now.strftime(TIME_FORMAT)}-{secrets.token_hex(4)}"
    pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
    )
    # Written under another name first and then renamed: the API can never read a half-written key. mkstemp makes the
    # file readable for its owner only.
    descriptor, temporary = tempfile.mkstemp(dir=folder, suffix=".new")
    with os.fdopen(descriptor, "wb") as file:
        file.write(pem)
    Path(temporary).rename(folder / f"{key_id}.pem")

    files = OfflineKeys(folder).files()
    deleted: list[str] = []
    # Each key was in use until the next one was made.
    for old, successor in zip(files, files[1:], strict=False):
        replaced_at = datetime.strptime(successor.stem.split("-")[0], TIME_FORMAT).replace(tzinfo=UTC)
        if replaced_at + pass_lifetime < now:
            # The private half goes. The public half stays, to check sales that arrive late.
            public = read_key(old).public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
            kept = old.with_suffix(".pub")
            kept.write_bytes(public)
            # Not secret, but nobody else has to write here: a foreign key in this folder could sign passes that we would believe.
            kept.chmod(0o600)
            old.unlink()
            deleted.append(old.stem)
    return key_id, deleted


def sign_pass(
    keys: OfflineKeys, issuer: str, claims: dict[str, Any], now: datetime, lifetime: timedelta
) -> str:
    """Sign one pass.

    Args:
        keys: The signing keys.
        issuer: Public address of this API.
        claims: Who may do what, where and on which device.
        now: Start of the pass.
        lifetime: How long it is valid.
    """
    key_id, key = keys.newest()
    content = {
        **claims,
        "iss": issuer,
        "aud": AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + lifetime).timestamp()),
    }
    return jwt.encode(content, key, algorithm=ALGORITHM, headers={"kid": key_id, "typ": PASS_TYPE})
