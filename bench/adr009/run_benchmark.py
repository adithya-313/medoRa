"""ADR-009 benchmark: our own rule table, zen-engine or Open Policy Agent.

    uv run --with zen-engine==2.1.8 python -m bench.adr009.run_benchmark --opa /path/to/opa    proves the hard rules (any computer)
    uv run python -m bench.adr009.run_benchmark --machine laptop                               measures the speed of the winner so far

The rules are in docs/adr/ADR-009-criteria.md. All candidates get the same rows of the rule table. For zen and opa they are translated
into the language of that program first; the translation is part of the benchmark, not of medoRa.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import platform
import random
import socket
import subprocess
import tempfile
import time
import urllib.request
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from bench.adr009.reference import expected_answers
from bench.postgres_tools import percentile, update_json
from cloud.compliance.rules import FACTS, Condition, Facts, RuleError, decide, read_condition, rule_from_texts
from data.master.curated import read_curated
from data.master.tables import split_list
from tools.compliance.write_shared_cases import random_fact

RESULTS_PATH = Path("bench/adr009/results/results.json")
CARTS, LINES, TIMED_CARTS = 2_000, 20, 1_000
SEED = 9
# The answer for one line: rule -> (outcome, citation). Also rules that allow the sale are in it.
Answer = dict[str, tuple[str, str]]
Row = dict[str, Any]
# Takes the lines of a cart and the day, returns one answer per line.
Ask = Callable[[Sequence[Facts], date], list[Answer]]
# Takes the rule table and returns a function that answers with these rules.
Load = Callable[[list[Row]], Ask]


def rule_rows() -> list[Row]:
    """The rule table as it is loaded into the database."""
    return [
        {name: text or None for name, text in row.items()}
        | {name: split_list(row[name]) for name in ("applies_to", "broken_if")}
        for row in read_curated()["compliance_rules"]
    ]


# --- Candidate 1: our own table ---------------------------------------------------------------------------------------------------


def load_table(rows: list[Row]) -> Ask:
    """The evaluator of medoRa, cloud/compliance/rules.py."""
    rules = [rule_from_texts(row) for row in rows]

    def ask(lines: Sequence[Facts], day: date) -> list[Answer]:
        answers = [decide(rules, facts, day) for facts in lines]
        return [{one.rule_key: (one.outcome, one.citation) for one in answer} for answer in answers]

    return ask


# --- Candidate 2: zen-engine ------------------------------------------------------------------------------------------------------


def as_condition(text: str) -> Condition:
    """Take a condition apart. A fact that we do not know is let through, to see what the other program does with it (H5)."""
    try:
        return read_condition(text)
    except RuleError:
        fact, comparison, value = text.split(" ")
        return Condition(fact, comparison, (value,))


def in_zen(text: str) -> str:
    """Translate one condition into the language of zen."""
    condition = as_condition(text)
    fact, comparison, values = condition.fact, condition.comparison, condition.values
    is_blank = f"({fact} == null or trim(string({fact})) == '')"
    if comparison == "missing":
        return is_blank
    if comparison == "given":
        return f"not {is_blank}"
    if comparison in ("above", "below"):
        return f"({fact} != null and {fact} {'>' if comparison == 'above' else '<'} {values[0]})"
    if FACTS.get(fact, ("choice",))[0] == "yes_no":
        return f"({fact} != null and {fact} == {'true' if values[0] == 'yes' else 'false'})"
    if comparison == "is not":
        return f"({fact} != null and {fact} != '{values[0]}')"
    return f"({fact} != null and {fact} in [{', '.join(repr(value) for value in values)}])"


def as_number(day: str) -> int:
    """ "2027-01-09" -> 20270109."""
    return int(day.replace("-", ""))


def zen_table(rows: list[Row]) -> str:
    """A decision table with two lines per rule: broken, and respected."""
    lines = []
    for row in rows:
        # zen cannot compare texts with >=, so 9 January 2027 is given to it as the number 20270109.
        days = f"day >= {as_number(row['starts_on'])}"
        if row["ends_on"]:
            days += f" and day < {as_number(row['ends_on'])}"
        concerned = " and ".join([days, *(in_zen(text) for text in row["applies_to"])])
        broken = "(" + " and ".join(in_zen(text) for text in row["broken_if"]) + ")"
        for condition, outcome in ((broken, row["outcome"]), (f"not {broken}", "allow")):
            lines.append(
                {
                    "_id": f"{row['rule_key']}-{outcome}",
                    "when": f"{concerned} and {condition}",
                    "key": json.dumps(row["rule_key"]),
                    "outcome": json.dumps(outcome),
                    "citation": json.dumps(row["citation"]),
                }
            )
    outputs = [{"id": name, "name": name, "field": name} for name in ("key", "outcome", "citation")]
    content = {
        "hitPolicy": "collect",
        "inputs": [{"id": "when", "name": "when"}],
        "outputs": outputs,
        "rules": lines,
    }
    place = {"x": 0, "y": 0}
    nodes = [
        {"id": "in", "name": "in", "type": "inputNode", "position": place},
        {"id": "rules", "name": "rules", "type": "decisionTableNode", "position": place, "content": content},
        {"id": "out", "name": "out", "type": "outputNode", "position": place},
    ]
    edges = [
        {"id": "1", "sourceId": "in", "targetId": "rules", "type": "edge"},
        {"id": "2", "sourceId": "rules", "targetId": "out", "type": "edge"},
    ]
    return json.dumps({"contentType": "application/vnd.gorules.decision", "nodes": nodes, "edges": edges})


def load_zen(rows: list[Row]) -> Ask:
    """zen-engine, a library inside our own program."""
    import zen  # type: ignore[import-not-found]  # only installed for this benchmark

    decision = zen.ZenEngine().create_decision(zen_table(rows))

    def ask(lines: Sequence[Facts], day: date) -> list[Answer]:
        found = [decision.evaluate({**facts, "day": as_number(day.isoformat())})["result"] for facts in lines]
        return [{one["key"]: (one["outcome"], one["citation"]) for one in answer} for answer in found]

    return ask


# --- Candidate 3: Open Policy Agent -----------------------------------------------------------------------------------------------


def in_rego(text: str) -> str:
    """Translate one condition into Rego, the language of Open Policy Agent. "f" stands for the facts of the line."""
    condition = as_condition(text)
    fact, comparison, values = f"f.{condition.fact}", condition.comparison, condition.values
    if comparison == "missing":
        return f"is_missing({fact})"
    if comparison == "given":
        return f"not is_missing({fact})"
    if comparison in ("above", "below"):
        return f"{fact} != null; {fact} {'>' if comparison == 'above' else '<'} {values[0]}"
    if FACTS.get(condition.fact, ("choice",))[0] == "yes_no":
        return f"{fact} == {'true' if values[0] == 'yes' else 'false'}"
    if comparison == "is not":
        return f'{fact} != null; {fact} != "{values[0]}"'
    return f"{fact} in {{{', '.join(json.dumps(value) for value in values)}}}"


def rego_policy(rows: list[Row]) -> str:
    """The rule table as a policy file."""
    parts = [
        "package medora",
        "is_missing(x) if x == null",
        'is_missing(x) if { is_string(x); trim_space(x) == "" }',
        "answers := [answer | some f in input.lines; answer := {a | some a in line(f)}]",
        "line(f) := {a | some k, c in concerned with input.f as f; a := verdict(k, c, f)}",
    ]
    for number, row in enumerate(rows):
        active = [f'input.day >= "{row["starts_on"]}"'] + (
            [f'input.day < "{row["ends_on"]}"'] if row["ends_on"] else []
        )
        head = json.dumps(row["rule_key"])
        applies = "; ".join(["f := input.f", *active, *(in_rego(text) for text in row["applies_to"])])
        parts.append(f"concerned[{head}] := {number} if {{ {applies} }}")
        broken = "; ".join(in_rego(text) for text in row["broken_if"])
        parts.append(f"broken({number}, f) if {{ {broken} }}")
        outcome, citation = json.dumps(row["outcome"]), json.dumps(row["citation"])
        parts.append(f"rule_data[{number}] := [{outcome}, {citation}]")
    parts.append("verdict(k, c, f) := [k, rule_data[c][0], rule_data[c][1]] if broken(c, f)")
    parts.append('verdict(k, c, f) := [k, "allow", rule_data[c][1]] if not broken(c, f)')
    return "\n".join(parts) + "\n"


def send(address: str, method: str, body: bytes, kind: str) -> Any:
    """Send something to the running program and read its JSON answer."""
    request = urllib.request.Request(address, body, {"Content-Type": kind}, method=method)
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.loads(answer.read() or b"null")


@contextmanager
def running_opa(program: Path) -> Iterator[Load]:
    """Start Open Policy Agent, and stop it at the end."""
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        address = f"127.0.0.1:{free.getsockname()[1]}"
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(
            [program, "run", "--server", "--disable-telemetry", "--addr", address], stdout=log, stderr=log
        )
        try:
            for _ in range(100):
                try:
                    send(f"http://{address}/health", "GET", b"", "application/json")
                    break
                except OSError:
                    time.sleep(0.1)

            def load(rows: list[Row]) -> Ask:
                send(f"http://{address}/v1/policies/medora", "PUT", rego_policy(rows).encode(), "text/plain")

                def ask(lines: Sequence[Facts], day: date) -> list[Answer]:
                    body = json.dumps({"input": {"lines": list(lines), "day": day.isoformat()}}).encode()
                    found = send(f"http://{address}/v1/data/medora/answers", "POST", body, "application/json")
                    return [
                        {key: (outcome, citation) for key, outcome, citation in one}
                        for one in found["result"]
                    ]

                return ask

            yield load
        finally:
            process.terminate()
            process.wait()


# --- The checks -------------------------------------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Cart:
    """The lines of one bill and its day."""

    lines: list[Facts]
    day: date


def make_carts(number: int, lines: int | None = None) -> list[Cart]:
    """Random bills, always the same ones. lines: how many each has; None: between 1 and 20."""
    chance = random.Random(SEED)
    return [
        Cart(
            [
                {name: random_fact(chance, name) for name in FACTS}
                for _ in range(lines or chance.randint(1, LINES))
            ],
            date(2026, 6, 1) + timedelta(days=chance.randint(0, 900)),
        )
        for _ in range(number)
    ]


def wrong_carts(ask: Ask, rows: list[Row], carts: list[Cart]) -> int:
    """How many bills are answered differently from the simple reference."""
    citations = {row["rule_key"]: row["citation"] for row in rows}
    wrong = 0
    for cart in carts:
        expected = [
            {
                key: (outcome, citations[key])
                for key, outcome in expected_answers(facts, cart.day).items()
                if key in citations
            }
            for facts in cart.lines
        ]
        wrong += ask(cart.lines, cart.day) != expected
    return wrong


def refuses_unknown_fact(load: Load, rows: list[Row]) -> bool:
    """H5: a rule names the fact "patient_nane", a typing mistake. Does loading it fail?"""
    mistake = {
        **rows[0],
        "rule_key": "typing.mistake",
        "applies_to": [],
        "broken_if": ["patient_nane is Ravi"],
    }
    try:
        load([*rows, mistake])
    except Exception as problem:  # every candidate has its own kind of error
        print("  refused:", str(problem)[:120])
        return True
    return False


def prove(load: Load, is_at_the_counter: bool) -> dict[str, Any]:
    """Check the hard rules for one candidate."""
    rows, carts = rule_rows(), make_carts(CARTS)
    wrong = wrong_carts(load(rows), rows, carts)
    # H3: take a rule away while the program is running. Its answers must be gone, all others must stay.
    wrong_after_update = wrong_carts(load(rows[1:]), rows[1:], carts[:200])
    return {
        "carts": CARTS,
        "wrong_carts": wrong,
        "H1_right": wrong == 0,
        # The comparison above includes the allowed rules and their citations, so H1 and H2 are proved together.
        "H2_explains_itself": wrong == 0,
        "H3_updates_without_release": wrong_after_update == 0,
        "H4_same_at_the_counter": is_at_the_counter,
        "H5_wrong_rules_refused": refuses_unknown_fact(load, rows),
    }


def measure(load: Load) -> float:
    """M1: p95 in milliseconds for bills with 20 lines."""
    ask, times = load(rule_rows()), []
    for cart in make_carts(TIMED_CARTS, LINES):
        start = time.perf_counter()
        ask(cart.lines, cart.day)
        times.append((time.perf_counter() - start) * 1000)
    return round(percentile(times, 95), 2)


def main() -> None:
    """Prove the hard rules, or measure the speed on the laptop."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--machine", choices=["laptop"])
    parser.add_argument("--opa", type=Path)
    options = parser.parse_args()
    if options.machine:
        speed = measure(load_table)
        machine = {
            "machine": options.machine,
            "system": platform.platform(),
            "processor": platform.processor(),
        }
        update_json(RESULTS_PATH, ["environment"], machine | {"python": platform.python_version()})
        update_json(RESULTS_PATH, ["p95_ms", "table"], speed)
        print("table: p95", speed, "ms for a bill with 20 lines")
        return
    if options.opa is None:
        parser.error("--opa is needed: the path of the program Open Policy Agent 1.4.2")
    # H4 follows from how a candidate is built. table: desktop/src/compliance/rules.ts, compared with Python by a test. zen: the same
    # table was read by @gorules/zen-engine in Node. opa: it is a second program, which the criteria do not allow at the counter.
    results = {"table": prove(load_table, True), "zen": prove(load_zen, True)}
    with running_opa(options.opa) as load_opa:
        results["opa"] = prove(load_opa, False)
    for name, result in results.items():
        print(name, result)
        update_json(RESULTS_PATH, ["candidates", name], result)


if __name__ == "__main__":
    main()
