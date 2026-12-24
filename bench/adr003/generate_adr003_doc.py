import json
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
RESULTS = ROOT / "bench" / "adr003" / "results" / "results.json"
ADR = ROOT / "docs" / "adr" / "ADR-003-mutation-tool.md"


def run(cmd: list[str]) -> tuple[int | None, str]:
    """Run a command and return (exit_code, first_output_line)."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        out = (proc.stdout or proc.stderr).strip()
        detail = out.splitlines()[0][:200] if out else ""
        return proc.returncode, detail
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)[:200]


def native(tool: str) -> dict[str, Any]:
    """Record a native Windows attempt for M4 after container benchmarking."""
    if tool == "mutmut":
        cmd = ["mutmut", "--version"]
    elif tool == "cosmic-ray":
        cmd = ["cosmic-ray", "--version"]
    else:
        cmd = [sys.executable, "-m", "pytest", "--gremlins", "--help"]
    code, detail = run(cmd)
    if code is None:
        return {
            "native_windows": "no",
            "exit_code": None,
            "note": f"native Windows attempt failed to run: {detail}",
        }
    return {
        "native_windows": "yes" if code == 0 else "no",
        "exit_code": code,
        "note": f"native Windows host attempt exited {code}: {detail}",
    }


def fmt(value: Any) -> str:
    """Format metric values for markdown tables."""
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


def correction_section(data: dict[str, Any]) -> list[str]:
    """Explain the mutmut re-measurement, with every number taken from results.json.

    Returns the Markdown lines of a "Correction" section, or no lines if nothing was re-measured.
    """
    correction = data.get("mutmut_correction")
    if correction is None:
        return []
    old = correction["superseded"]
    new = data["candidates"]["mutmut"]
    return [
        "## Correction",
        f"The first mutmut result (M1 {fmt(old['M1'])} s, M2 {old['M2']}, M3 {fmt(old['M3'])}%) was wrong and is "
        "replaced above. mutmut runs the tests inside a copy of the project, and `pytest.ini` was missing from "
        "that copy, so pytest imported the original code for two of the three target files. Those mutants were "
        "reported as `no tests`, and the harness did not record that count.",
        "",
        f"With `pytest.ini` copied, mutmut tests {new['M2']} mutants and scores {fmt(new['M3'])}%. The harness now "
        "refuses a run in which any target file has no tested mutant.",
        "",
        f"- Only mutmut was re-measured, on {correction['date']}, in: {correction['environment']}. The other two "
        "tools keep their original `python:3.12` container timings, so M1 is not from identical environments.",
        f"- The decision does not depend on that difference: the next fastest tool needs "
        f"{correction['next_fastest_ratio']:.1f} times as long as mutmut.",
        "",
    ]


def refresh_windows_answers(data: dict[str, Any]) -> None:
    """Ask every tool whether it runs natively on Windows (M4) and store the answers in data.

    Only a Windows computer can answer this. Anywhere else, the answers recorded earlier are kept.
    """
    if platform.system() != "Windows":
        return
    for tool in data["candidates"]:
        data["candidates"][tool]["M4"] = native(tool)


def main() -> None:
    """Merge host M4 attempts into results.json and render ADR-003 markdown."""
    data = json.loads(RESULTS.read_text(encoding="utf-8"))
    refresh_windows_answers(data)
    RESULTS.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    lines: list[str] = []
    lines.append("# ADR-003: Mutation Testing Tool")
    lines.append("")
    winner = data["decision"].get("winner")
    lines.append("## Status")
    if winner:
        lines.append(f"Accepted (`{winner}` selected)")
    else:
        lines.append("Accepted (no eligible winner)")
    lines.append("")
    lines.append("## Context")
    lines.append(
        "Phase 1 Round 7a benchmarks mutation-testing candidates for `medoRa` on "
        "Windows-hosted Docker against fixed targets, per `docs/adr/ADR-003-criteria.md`."
    )
    lines.append("")
    lines.append("## Candidates")
    for tool, version in data["tool_versions"].items():
        lines.append(f"- `{tool}` {version} ({data['licence_urls'][tool]})")
    lines.append("")
    lines.append("## Targets")
    lines.append("- Source: " + ", ".join(f"`{x}`" for x in data["target_files"]))
    lines.append("- Tests: " + ", ".join(f"`{x}`" for x in data["unit_tests"]))
    lines.append(
        f"- Execution: `{data['image']}` container (`{data['container']}`), repo "
        "mounted at `/repo`, `uv sync --group dev --group adr003`."
    )
    lines.append("")
    lines.append("## Hard Rules (H1-H5) and Metrics")
    lines.append("")
    lines.append(
        "| Candidate | H1 | H2 | H3 | H4 | H5 | M1 median (s) | M2 mutants | M3 (%) | M4 native Windows |"
    )
    lines.append("|---|:---:|:---:|:---:|:---:|:---:|---:|---:|---:|---|")
    for name in ["mutmut", "cosmic-ray", "pytest-gremlins"]:
        cand = data["candidates"][name]
        m4 = cand.get("M4") or {}
        m4s = f"{m4.get('native_windows')} (exit {m4.get('exit_code')})"
        lines.append(
            f"| {name} | {'PASS' if cand['H1'] else 'FAIL'} | "
            f"{'PASS' if cand['H2'] else 'FAIL'} | {'PASS' if cand['H3'] else 'FAIL'} | "
            f"{'PASS' if cand['H4'] else 'FAIL'} | {'PASS' if cand['H5'] else 'FAIL'} | "
            f"{fmt(cand.get('M1'))} | {fmt(cand.get('M2'))} | {fmt(cand.get('M3'))} | {m4s} |"
        )
    lines.append("")
    lines.append("## Candidate Details")
    for name in ["mutmut", "cosmic-ray", "pytest-gremlins"]:
        cand = data["candidates"][name]
        lines.append(f"### {name}")
        lines.append(f"- H1: {cand.get('H1_detail')}")
        lines.append(f"- H2: {cand.get('H2_detail')}")
        lines.append(f"- H3: {cand.get('H3_detail')}")
        lines.append(
            f"- H4: {cand.get('H4_detail')} (full={cand.get('demo_full_survivors')}, "
            f"weakened={cand.get('demo_weakened_survivors')})"
        )
        if cand.get("M3_detail"):
            lines.append(f"- M3: {cand.get('M3_detail')}")
        if cand.get("no_tests") is not None:
            lines.append(f"- Mutants in code no selected test runs (not in M3): {cand['no_tests']}")
        m4 = cand.get("M4") or {}
        lines.append(f"- M4: {m4.get('native_windows')} exit={m4.get('exit_code')} note={m4.get('note')}")
        lines.append("")
    lines.append("## Decision")
    decision = data["decision"]
    lines.append(f"- Winner: `{decision.get('winner')}`")
    lines.append(f"- Rule outcome: {decision.get('decision_detail', {}).get('reason')}")
    threshold = decision.get("unit_threshold", {})
    lines.append(
        f"- Unit threshold: action={threshold.get('action')} score={threshold.get('score')} "
        f"({threshold.get('detail')})"
    )
    lines.append("")
    lines.append("## Consequences")
    if winner:
        lines.append(f"- `{winner}` selected as mutation-testing tool for medoRa unit tier.")
        if threshold.get("action") == "set":
            lines.append(f"- Unit tier minimum mutation score set to {threshold.get('score')}%.")
    else:
        lines.append(
            "- No mutation-testing tool selected for enforced CI/unit thresholds in this round "
            "because no candidate passed H1-H5 on the fixed target under the pinned harness."
        )
    lines.append("- `adr003` remains an opt-in dependency group; normal `uv sync` does not install it.")
    lines.append("")
    lines.extend(correction_section(data))
    lines.append("## Limits")
    lines.append(
        "- Single-machine, single-run benchmark on Windows host with Docker Desktop; "
        "timings reflect `python:3.12` container execution and host load."
    )
    lines.append(f"- Harness install/sync result: `install_ok={data.get('install_ok')}`.")
    lines.append(
        "- M4 native Windows attempts were performed on the host after container run; "
        "tools not installed natively reported as unavailable with recorded exit/detail "
        "(see per-candidate M4)."
    )
    lines.append(
        "- Results are from harness-written `bench/adr003/results/results.json`; no metrics "
        "were typed by hand."
    )
    lines.append("- Demo tests remain excluded from normal collection via `pytest.ini` `norecursedirs`.")
    lines.append("")
    ADR.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("updated", RESULTS)
    print("wrote", ADR)


if __name__ == "__main__":
    main()
