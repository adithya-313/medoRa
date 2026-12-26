"""Replace the key that signs offline passes.

    python -m cloud.identity.rotate_offline_key /etc/medora/offline-keys

Run it once to create the first key, then regularly (for example every 90 days), and at once if a key may have been
copied. Counters notice nothing: they get the new public key together with their next pass.

After a theft, also delete the stolen key's file. Passes signed by it then stop being renewed with that key; counters that
are offline at that moment keep working until their pass runs out.
"""

from __future__ import annotations

import dataclasses
import sys
from datetime import UTC, datetime
from pathlib import Path

from cloud.identity.offline_pass import rotate_key
from cloud.identity.settings import IdentitySettings


def main(arguments: list[str]) -> int:
    """Make a new key. Returns 0, or 2 for a wrong command line."""
    if len(arguments) != 1:
        print("Usage: python -m cloud.identity.rotate_offline_key <folder>")
        return 2
    defaults = {field.name: field.default for field in dataclasses.fields(IdentitySettings)}
    key_id, deleted = rotate_key(Path(arguments[0]), datetime.now(UTC), defaults["offline_pass_lifetime"])  # type: ignore[arg-type]
    print(f"new key: {key_id}; deleted: {', '.join(deleted) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
