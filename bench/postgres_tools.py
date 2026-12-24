"""Helpers shared by the database benchmarks (ADR-004 and ADR-005)."""

from __future__ import annotations

import json
import math
import platform
import statistics
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg

Connection = psycopg.Connection[Any]


def percentile(values: list[float], percent: float) -> float:
    """Return the smallest measured value that at least `percent` % of all values do not exceed.

    p95 = 8 ms means: 95 of 100 requests took 8 ms or less. It says more about waiting customers than the
    average, which hides the slow ones.

    Raises:
        ValueError: If there are no values.
    """
    if not values:
        raise ValueError("no values")
    position = math.ceil(len(values) * percent / 100) - 1
    return sorted(values)[max(position, 0)]


def time_repeated(action: Callable[[int], object], repetitions: int) -> dict[str, float]:
    """Run an action several times and return its median and p95 in milliseconds.

    Args:
        action: Called with the repetition number, so that it can use different data each time.
        repetitions: How often to run it. One extra run beforehand is not counted: it fills the caches, as they
            would be in a database that is in use.
    """
    action(0)
    milliseconds: list[float] = []
    for number in range(repetitions):
        started = time.perf_counter()
        action(number)
        milliseconds.append((time.perf_counter() - started) * 1000)
    return {
        "p50_ms": round(statistics.median(milliseconds), 3),
        "p95_ms": round(percentile(milliseconds, 95), 3),
    }


def run_writers(
    database_url: str, writers: int, seconds: float, work: Callable[[Connection, int, int], None]
) -> float:
    """Let several connections write at the same time and return the total writes per second.

    Args:
        database_url: Database to write to. Every writer opens its own connection, like separate tills.
        writers: Number of connections.
        seconds: How long to keep writing.
        work: Does one complete transaction. Called with the connection, the writer's number and a counter.

    Raises:
        RuntimeError: If any writer failed. A benchmark with failed writers would report a wrong number.
    """
    counts = [0] * writers
    errors: list[BaseException] = []
    barrier = threading.Barrier(writers + 1)
    stop = threading.Event()

    def write(number: int) -> None:
        """Wait until all writers are connected, then write until told to stop."""
        try:
            with psycopg.connect(database_url, autocommit=True) as connection:
                barrier.wait(timeout=60)
                while not stop.is_set():
                    work(connection, number, counts[number])
                    counts[number] += 1
        except BaseException as error:
            errors.append(error)
            barrier.abort()

    threads = [threading.Thread(target=write, args=(number,)) for number in range(writers)]
    for thread in threads:
        thread.start()
    try:
        barrier.wait(timeout=60)
    except threading.BrokenBarrierError:
        pass  # A writer failed before the start; its error is raised below.
    started = time.perf_counter()
    stop.wait(timeout=seconds)
    stop.set()
    elapsed = time.perf_counter() - started
    for thread in threads:
        thread.join()
    if errors:
        raise RuntimeError(f"{len(errors)} writers failed") from errors[0]
    return round(sum(counts) / elapsed, 1)


def describe_environment(connection: Connection, machine: str) -> dict[str, str]:
    """Record where the numbers come from: the computer, the PostgreSQL version and its main settings."""
    row = connection.execute(
        "SELECT version(), current_setting('shared_buffers'), current_setting('synchronous_commit'), "
        "current_setting('fsync')"
    ).fetchone()
    assert row is not None  # A SELECT without FROM always returns one row.
    return {
        "machine": machine,
        "python": platform.python_version(),
        "postgresql": str(row[0]),
        "shared_buffers": str(row[1]),
        "synchronous_commit": str(row[2]),
        "fsync": str(row[3]),
    }


def update_json(path: Path, keys: list[str], value: object) -> None:
    """Store one value in a nested JSON file, creating the file and the levels above it if needed.

    The benchmarks run in short steps, so each step adds its own part to the same results file.
    """
    document: dict[str, Any] = {}
    if path.exists():
        document = json.loads(path.read_text(encoding="utf-8"))
    level = document
    for key in keys[:-1]:
        level = level.setdefault(key, {})
    level[keys[-1]] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
