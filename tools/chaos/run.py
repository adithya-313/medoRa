"""Run the chaos test: three real counters and the real API, with failing internet, shop network and power.

    python -m tools.chaos.run                         600 operations, about a minute
    python -m tools.chaos.run --operations 10000      the full run of the exit gate
    python -m tools.chaos.run --delay-bills 100       also measures how long 100 bills per counter need after the internet comes back

Needs Docker or MEDORA_TEST_POSTGRES_URL, Node, and the program `drive` (cargo build --release -p medora-core --bin drive, or --program).
The same seed gives the same decisions; the moments at which things meet are still different every time, like in a real shop.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import uvicorn

from tools.chaos.judge import Verdict, judge
from tools.trial.server import prepared

PROGRAMS = (Path("desktop/target/release/drive"), Path("desktop/target/release/drive.exe"))
# Where the program lies, if not in this folder. The showcase of Phase 1 needs it: it runs all tests in a fresh copy, where nothing is built.
PROGRAM_VARIABLE = "MEDORA_DRIVE"
# From docs/sync/conflict-rules.md: 95 of 100 bills are in the cloud within this time after the internet is back.
DELAY_TARGET_MS = 10_000
# Packs per batch. So few that the counters fight for the last ones towards the end of the run.
LEAST_STRIPS = 20
OPERATIONS_PER_STRIP = 25
NO_LIMIT = 1_000_000


@dataclasses.dataclass(frozen=True)
class Result:
    """What came out."""

    verdicts: list[Verdict]
    hashes: dict[str, str]
    journal: dict[str, Any]

    @property
    def is_good(self) -> bool:
        """True if no rule was broken and, if it was measured, the delay is short enough."""
        delay = self.delay_ms
        return all(verdict.is_good for verdict in self.verdicts) and (
            delay is None or delay <= DELAY_TARGET_MS
        )

    @property
    def delay_ms(self) -> int | None:
        """The delay that 95 of 100 bills keep (p95). None: not measured."""
        delays = sorted(self.journal["delays_ms"])
        return delays[math.ceil(len(delays) * 0.95) - 1] if delays else None


def find_program(given: str | None) -> str:
    """The counter's core as a program."""
    given = given or os.environ.get(PROGRAM_VARIABLE)
    found = [Path(given)] if given else [path for path in PROGRAMS if path.exists()]
    if not found or not found[0].exists():
        raise SystemExit("build it first: cd desktop && cargo build --release -p medora-core --bin drive")
    return str(found[0].resolve())


def free_port() -> int:
    """A port that nobody uses now."""
    with socket.socket() as opened:
        opened.bind(("127.0.0.1", 0))
        return int(opened.getsockname()[1])


def run_chaos(operations: int, seed: int, delay_bills: int, program: str) -> Result:
    """Start cloud and counters, let them fight, and judge."""
    port = free_port()
    # The counters reach the cloud through lines of their own, but all of them know it by this address.
    public_url = f"http://127.0.0.1:{port}"
    with (
        prepared(public_url, max(LEAST_STRIPS, operations // OPERATIONS_PER_STRIP), NO_LIMIT) as trial,
        tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder,
    ):
        server = uvicorn.Server(uvicorn.Config(trial.app, host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.05)
        shop_id = str(trial.shop.world.shop_id)
        settings = {
            "seed": seed,
            "operations": operations,
            "apiPort": port,
            "publicUrl": public_url,
            "shopId": shop_id,
            "program": program,
            "folder": folder,
            "delayBills": delay_bills,
        }
        node = shutil.which("node")
        if node is None:
            raise SystemExit("Node is not installed")
        subprocess.run([node, "desktop/chaos/run.ts", json.dumps(settings)], check=True)
        journal = json.loads((Path(folder) / "journal.json").read_text(encoding="utf-8"))
        verdicts, hashes = judge(trial.admin_url, shop_id, journal)
        server.should_exit = True
        thread.join(timeout=10)
    return Result(verdicts, hashes, journal)


def describe(result: Result) -> str:
    """The result in words."""
    journal = result.journal
    lines = [
        f"{journal['settings']['operations']} operations in {journal['seconds']:.0f} s, seed {journal['settings']['seed']}",
        "  " + ", ".join(f"{name}: {count}" for name, count in sorted(journal["counts"].items())),
    ]
    for name, counts in journal["lines"].items():
        lines.append(f"  {name}: " + ", ".join(f"{what} {count}" for what, count in counts.items()))
    for verdict in result.verdicts:
        lines.append(f"  {'ok ' if verdict.is_good else 'BAD'} {verdict.rule}")
        lines.extend(f"        {problem}" for problem in verdict.problems[:5])
    lines.extend(f"  {name}: {value[:16]}" for name, value in result.hashes.items())
    lines.append(f"  everything had arrived {journal['healed_ms'] / 1000:.1f} s after the lines were healed")
    if result.delay_ms is not None:
        lines.append(
            f"  95 of 100 bills were in the cloud {result.delay_ms / 1000:.1f} s after the internet came back (target {DELAY_TARGET_MS / 1000:.0f} s)"
        )
    return "\n".join(lines)


def main(arguments: list[str]) -> int:
    """Run and print. The exit code is 1 if a rule was broken."""
    parser = argparse.ArgumentParser(prog="python -m tools.chaos.run")
    parser.add_argument("--operations", type=int, default=600)
    parser.add_argument("--seed", type=int, default=20261228)
    parser.add_argument("--delay-bills", type=int, default=0)
    parser.add_argument("--program", help="path of the program drive")
    parser.add_argument("--save", type=Path, help="write journal and verdicts as JSON")
    options = parser.parse_args(arguments)
    result = run_chaos(options.operations, options.seed, options.delay_bills, find_program(options.program))
    print(describe(result))
    if options.save is not None:
        verdicts = {verdict.rule: verdict.problems[:20] for verdict in result.verdicts}
        everything = {
            "verdicts": verdicts,
            "hashes": result.hashes,
            "delay_ms": result.delay_ms,
            "journal": result.journal,
        }
        options.save.write_text(json.dumps(everything), encoding="utf-8")
    return 0 if result.is_good else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
