"""Reads numbers.yaml, the one place for all limits of the owner app.

NUMBERS["risk"]["weeks"]  ->  8
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

FILE = Path(__file__).with_name("numbers.yaml")
# Read once, when the program starts. safe_load only makes numbers, texts and lists; it can never run anything that stands in the file.
NUMBERS: dict[str, Any] = yaml.safe_load(FILE.read_text(encoding="utf-8"))
