"""Reads the names of the fields in a TypeScript type, so that a test can compare them with an answer of the API."""

from __future__ import annotations

import re
from pathlib import Path

INNER_OBJECT = re.compile(r"\{[^{}]*\}")


def fields_of(file: str, name: str) -> set[str]:
    """The fields of one type, for example fields_of("desktop/src/cloud/owner.ts", "Week"). The fields of objects inside it are left out."""
    text = Path(file).read_text(encoding="utf-8")
    start = text.index(f"export type {name} = {{") + len(f"export type {name} = {{")
    # The type ends where the next one begins.
    body = text[start:].split("\nexport ", 1)[0].rsplit("}", 1)[0]
    while INNER_OBJECT.search(body):
        body = INNER_OBJECT.sub("", body)
    return set(re.findall(r"(\w+)\??:", body))
