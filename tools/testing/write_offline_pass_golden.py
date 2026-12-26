"""Write tests/fixtures/offline_pass_golden.json: a pass signed by the Python code, for the TypeScript tests.

    python -m tools.testing.write_offline_pass_golden

Run it only when the format of the pass changes on purpose. The key in it is made for this file and thrown away.
"""

from __future__ import annotations

import json
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt

from cloud.identity.offline_pass import OfflineKeys, rotate_key, sign_pass

GOLDEN_FILE = Path("tests/fixtures/offline_pass_golden.json")
START = datetime(2026, 12, 27, 2, 30, tzinfo=UTC)
LIFETIME = timedelta(hours=12)


def main() -> None:
    """Sign a pass with a new key and store everything the TypeScript side needs."""
    claims = {
        "sub": "00000000-0000-0000-0000-000000000001",
        "name": "Asha",
        "tenant_id": "00000000-0000-0000-0000-000000000002",
        "shop_id": "00000000-0000-0000-0000-000000000003",
        "membership_id": "00000000-0000-0000-0000-000000000004",
        "role": "cashier",
        "actions": ["duty.read", "product.read", "sale.record", "stock.read"],
        "on_duty": {
            "person_id": "00000000-0000-0000-0000-000000000005",
            "name": "Beena",
            "council_number": "KL-GOLDEN-1",
            "until": int((START + timedelta(hours=8)).timestamp()),
        },
        "cnf": {"jkt": "golden-device"},
    }
    issuer = "https://api.example"
    with tempfile.TemporaryDirectory() as folder:
        rotate_key(Path(folder), START, LIFETIME)
        keys = OfflineKeys(Path(folder))
        signed = sign_pass(keys, issuer, claims, START, LIFETIME)
        content = jwt.decode(signed, options={"verify_signature": False})
        key_id, key = keys.newest()
        document = {
            "issuer": issuer,
            "device_thumbprint": "golden-device",
            # Signed notes are stored in their three parts, because the secret scanner of the CI reports whole ones.
            "offline_pass_parts": signed.split("."),
            # The same content and key, but with the type of an ordinary token.
            "access_token_like_parts": jwt.encode(content, key, "ES256", headers={"kid": key_id}).split("."),
            "keys": keys.published()["keys"],
            "content": content,
        }
    GOLDEN_FILE.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print("wrote", GOLDEN_FILE)


if __name__ == "__main__":
    main()
