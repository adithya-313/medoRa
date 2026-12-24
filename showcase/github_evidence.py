"""Read public facts about the medoRa repository from GitHub's REST API.

The showcase uses this for things that only exist on GitHub: the rules protecting the main branch, and the
pull request that proved those rules work. The repository is public, so no password or token is needed. If the
GITHUB_TOKEN environment variable is set (it is in CI), it is sent to get a higher request limit.
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

REPOSITORY_API = "https://api.github.com/repos/adithya-313/medoRa"
REPOSITORY_PAGE = "https://github.com/adithya-313/medoRa"
REQUEST_TIMEOUT_SECONDS = 30


def fetch(path: str) -> Any:
    """Return the decoded JSON answer for one path under the repository, such as "pulls/16".

    Raises:
        OSError: If GitHub cannot be reached or answers with an error (urllib's errors are kinds of OSError).
        ValueError: If the answer is not JSON.
    """
    request = urllib.request.Request(f"{REPOSITORY_API}/{path}")
    request.add_header("Accept", "application/vnd.github+json")
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        return json.loads(response.read())


def required_checks(ruleset: dict[str, Any]) -> list[str]:
    """List the CI checks that must be green before a merge, from one ruleset's API answer.

    Returns an empty list if the ruleset is switched off or does not protect the default branch, because its
    checks then block nothing.
    """
    if ruleset["enforcement"] != "active":
        return []
    if "~DEFAULT_BRANCH" not in ruleset["conditions"]["ref_name"]["include"]:
        return []
    names: list[str] = []
    for rule in ruleset["rules"]:
        if rule["type"] == "required_status_checks":
            for check in rule["parameters"]["required_status_checks"]:
                names.append(check["context"])
    return names


def find_merge_block_problems(
    ruleset: dict[str, Any], pull_request: dict[str, Any], check_runs: list[dict[str, Any]]
) -> list[str]:
    """Check that a red unit test really kept a pull request out of main.

    Args:
        ruleset: API answer for the ruleset protecting main.
        pull_request: API answer for the proof pull request.
        check_runs: The CI checks that ran on that pull request's last commit.

    Returns:
        One sentence per thing that does not hold. Empty means the block is proven.
    """
    problems: list[str] = []
    if "unit" not in required_checks(ruleset):
        problems.append("the ruleset on main does not require the unit check")
    if pull_request["merged"]:
        problems.append("the proof pull request was merged")
    unit_conclusions = {run["conclusion"] for run in check_runs if run["name"] == "unit"}
    if unit_conclusions != {"failure"}:
        problems.append(
            f"the unit check on the proof pull request ended as {sorted(map(str, unit_conclusions))}"
        )
    return problems
