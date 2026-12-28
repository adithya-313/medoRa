"""Write docs/adr/ADR-013-sync.md from the measured results.

    python -m bench.adr013.write_adr

The results come from .github/workflows/adr013.yml. The decision follows the rule in docs/adr/ADR-013-criteria.md, not a person.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

RESULTS = Path("bench/adr013/results")
DOCUMENT = Path("docs/adr/ADR-013-sync.md")
OPERATIONS = 10_000
# Everything of ours that exchanges data, without tests and without what every candidate would need as well (legal checks, tasks, screens).
OWN_FILES = [
    "desktop/core/src/sync.rs",
    "desktop/core/src/hlc.rs",
    "desktop/src/sync/worker.ts",
    "cloud/sync/events.py",
    "cloud/sync/changes.py",
    "cloud/sync/clock.py",
]
CANDIDATES: dict[str, dict[str, Any]] = {
    "outbox": {
        "name": "our outbox",
        "files": OWN_FILES,
        "programs": 0,
        "servers": "none",
        "licence": "our own",
        "is_free": True,
    },
    "electric": {
        "name": "Electric",
        "files": ["bench/adr013/candidates/electric.ts", "bench/adr013/candidates/write_api.ts"],
        "programs": 1,
        "servers": "Electric",
        "licence": "Apache 2.0",
        "is_free": True,
    },
    "powersync": {
        "name": "PowerSync",
        "files": ["bench/adr013/candidates/powersync.ts", "bench/adr013/candidates/write_api.ts"],
        "programs": 2,
        "servers": "PowerSync service, its own database",
        "licence": "service: FSL (not for a competing product), library: Apache 2.0",
        "is_free": True,
    },
    "crsqlite": {
        "name": "cr-sqlite",
        "files": ["bench/adr013/candidates/crsqlite.ts"],
        "programs": 1,
        "servers": "a SQLite node beside PostgreSQL",
        "licence": "MIT or Apache 2.0, last release January 2024",
        "is_free": True,
    },
}


def count_lines(files: list[str]) -> int:
    """Lines of code without empty lines and comments."""
    count = 0
    for name in files:
        in_text = False
        for line in Path(name).read_text(encoding="utf-8").splitlines():
            text = line.strip()
            if text.count('"""') == 1:
                in_text = not in_text
                continue
            if text and not in_text and not text.startswith(("//", "/*", "*", "#", '"""')):
                count += 1
    return count


def read_results() -> dict[str, dict[str, Any]]:
    """The measured file of every candidate that could be started."""
    return {
        name: json.loads((RESULTS / f"{name}.json").read_text(encoding="utf-8"))
        for name in CANDIDATES
        if (RESULTS / f"{name}.json").exists()
    }


def failed_rules(result: dict[str, Any]) -> list[str]:
    """The hard rules that a run has broken."""
    failed = []
    if result["h1_lost"] > 0:
        failed.append(f"H1 ({result['h1_lost']} bills lost)")
    if result["h2_foreign_or_doubled"] > 0:
        failed.append(f"H2 ({result['h2_foreign_or_doubled']} bills too many)")
    if not result["h3_all_equal"]:
        failed.append("H3 (copies differ after two minutes)")
    if result["h4_forged_bill_was_believed"]:
        failed.append("H4 (a changed bill was believed)")
    return failed


def choose(results: dict[str, dict[str, Any]]) -> str:
    """The decision rule: ours stays if it passes everything; otherwise the passing one with the fewest programs, then lines."""
    passed = [name for name in CANDIDATES if name in results and not failed_rules(results[name])]
    if "outbox" in passed:
        return "outbox"
    if not passed:
        raise SystemExit("no candidate passes; the criteria have no answer for that")
    return min(
        passed,
        key=lambda name: (CANDIDATES[name]["programs"], count_lines(CANDIDATES[name]["files"])),
    )


def text(results: dict[str, dict[str, Any]], notes: str) -> str:
    """The whole document."""
    rows = []
    for name, about in CANDIDATES.items():
        lines = count_lines(about["files"])
        if name not in results:
            rows.append(
                f"| {about['name']} | not run | – | – | {lines} | {about['servers']} | {about['licence']} |"
            )
            continue
        result = results[name]
        failed = ", ".join(failed_rules(result)) or "none"
        rows.append(
            f"| {about['name']} | {failed} | {result['h1_lost']} / {result['h2_foreign_or_doubled']} | {result['healing_seconds']:.0f} | "
            f"{lines} | {about['servers']} | {about['licence']} |"
        )
    chosen = CANDIDATES[choose(results)]["name"]
    return f"""# ADR-013: how counters and the cloud exchange their data

Status: accepted. Rules: [ADR-013-criteria.md](ADR-013-criteria.md), committed before anything was measured.
This file is written by `bench/adr013/write_adr.py` from `bench/adr013/results/`. Do not edit it by hand.

## Decision

**{chosen}**, by the decision rule of the criteria.

## Results

{OPERATIONS:,} sales on three counters. The lines lose, double and delay messages and are cut again and again. All candidates ran on the same
machine of GitHub.

| candidate | hard rules broken | bills lost / too many | seconds until all copies agree | lines we have to keep | more programs on the server | licence |
| --- | --- | --- | --- | --- | --- | --- |
{chr(10).join(rows)}

{notes}"""


def main() -> None:
    """Write the document."""
    notes = (RESULTS / "notes.md").read_text(encoding="utf-8")
    DOCUMENT.write_text(text(read_results(), notes), encoding="utf-8")
    print(f"Wrote {DOCUMENT}")


if __name__ == "__main__":
    main()
