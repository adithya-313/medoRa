"""Phase 3 showcase: prove, live, that only the right people get in, and only as far as they may.

    G0  a real Keycloak login          works from the login page to medoRa's data
    G1  every role x every endpoint    must answer exactly as the permission matrix says
    G2  attacks                        must all be refused, while the honest request next to them works
    G3  support access                 must need the owner's consent, end by itself on time, and be in the audit chain
    G4  a pharmacist who moves         keeps the profile, and neither shop learns about the other
    G5  the counter without internet   works with a signed pass and refuses edited, old and foreign ones

It starts an empty PostgreSQL server and hires people for every role through the real invitation steps. Needs Docker and
Node. Without Docker, MEDORA_TEST_POSTGRES_URL replaces the database (see tools/testing/postgres.py), but not Keycloak.
"""

from __future__ import annotations

import dataclasses
import tempfile
import time
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from cloud.database.migrate import upgrade
from cloud.identity.offline_pass import rotate_key
from showcase.phase0 import (
    NOT_RUN,
    PASS,
    CheckResult,
    Gate,
    Grid,
    GridCell,
    Report,
    Runner,
    SubprocessRunner,
    collect_facts,
)
from showcase.phase1 import CheckRecorder, RunnerFactory, add_ci_link
from showcase.phase2 import run_tests
from tests.support.permission_calls import CALLS, Call, make_call
from tests.support.permission_matrix import is_allowed
from tests.support.pharmacy_world import World, make_world
from tools.testing.device_key import DeviceKey
from tools.testing.identity import API_URL, AppClient, call_app
from tools.testing.postgres import create_app_login, empty_database, postgres_server

NODE_TIMEOUT_SECONDS = 120
OFFLINE_TESTS = "desktop/src/identity/offline_pass.test.ts"
# How much later than the promised second the first refusal may be noticed. The page asks four times a second.
EXPIRY_TOLERANCE_SECONDS = 2.0

# role, app, with the owner's consent. Each role in the app it is made for; the tests also try the other apps.
COLUMNS = [
    ("owner", "desktop", False),
    ("owner", "owner", False),
    ("pharmacist", "desktop", False),
    ("cashier", "desktop", False),
    ("auditor", "owner", False),
    ("government_viewer", "admin", False),
    ("sentinel_admin", "admin", False),
    ("sentinel_admin", "admin", True),
    ("sentinel_support", "admin", False),
    ("sentinel_support", "admin", True),
]


def check_real_login(runner: Runner) -> CheckResult:
    """Sign in through a real Keycloak."""
    record = CheckRecorder(
        "login",
        "Login with a real Keycloak",
        "An owner signs in with password and one-time code on Keycloak's own page and reaches medoRa's data.",
        "Keycloak is started with medoRa's configuration file. A program fills in the login pages like a person. The "
        "other checks on this page use a stand-in that signs the same kind of tokens, because it starts faster.",
    )
    run_tests(record, runner, ["tests/integration/test_keycloak_login.py"])
    return record.finish()


def grid_cell(world: World, client: AppClient, call: Call, may: bool) -> GridCell:
    """Make one call and compare the answer with the matrix."""
    status = make_call(world, client, call)
    if status != (call.expected if may else 403):
        return GridCell(f"{status} WRONG", "wrong")
    return GridCell(str(status), "allowed" if may else "denied")


def check_grid(world: World, runner: Runner) -> CheckResult:
    """Call every endpoint in every role and show each answer."""
    record = CheckRecorder(
        "grid",
        "The permission grid",
        "Every role gets exactly what the permission matrix allows, on every endpoint.",
        "Each cell is one real request made for this page. Green: allowed, and the endpoint did its work. Grey: refused "
        "with 403. 404 in green means the permission was there but the made-up ID was not. The expected answers come from "
        "a matrix written by hand (tests/support/permission_matrix.py), not from the database the API reads. The tests "
        "below repeat the grid in all three apps and then with raw SQL, without the API.",
    )
    clock = time.monotonic()
    clients: list[AppClient] = []
    for role, app, has_consent in COLUMNS:
        client = world.client(role, app)
        if has_consent:
            request_id = world.open_support_access(role, "owner", world.asha)
            client.extra_headers = {"X-Medora-Consent": request_id}
        clients.append(client)
    rows: list[tuple[str, list[GridCell]]] = []
    for call in CALLS:
        cells: list[GridCell] = []
        for (role, app, has_consent), client in zip(COLUMNS, clients, strict=True):
            may = call.action is None or is_allowed(role, call.action, app, has_consent)
            cells.append(grid_cell(world, client, call, may))
        rows.append((f"{call.method} {call.route} ({call.action or 'signed in'})", cells))
    headings = [
        # Spaces instead of underscores let the browser break long names, so all columns fit on the page.
        f"{role.replace('_', ' ')} ({app} app{', with consent' if has_consent else ''})"
        for role, app, has_consent in COLUMNS
    ]
    record.grid = Grid(headings, rows)
    every_cell = [cell for _, cells in rows for cell in cells]
    wrong = sum(cell.kind == "wrong" for cell in every_cell)
    record.seconds = time.monotonic() - clock
    if wrong:
        record.problems.append(f"{wrong} cells differ from the matrix")
    record.numbers["Cells"] = str(len(every_cell))
    record.numbers["Allowed"] = str(sum(cell.kind == "allowed" for cell in every_cell))
    record.numbers["Refused"] = str(sum(cell.kind == "denied" for cell in every_cell))
    record.numbers["Different from the matrix"] = str(wrong)
    run_tests(record, runner, ["tests/integration/test_permission_grid.py"])
    return record.finish()


@dataclasses.dataclass(frozen=True)
class Attack:
    """One attempt to get in. `send` returns the API's answer; `is_refused` judges it."""

    name: str
    send: Callable[[], httpx.Response]
    is_refused: Callable[[httpx.Response], bool]


def was_unauthorised(answer: httpx.Response) -> bool:
    """401: the API does not even accept who is asking."""
    return answer.status_code == 401


def shows_nothing(answer: httpx.Response) -> bool:
    """403, 404, or an empty list: the caller is known but learns nothing."""
    return answer.status_code in (403, 404) or (answer.status_code == 200 and answer.json() == [])


def list_attacks(world: World) -> list[Attack]:
    """Prepare the attacks. The victim is the owner of the first pharmacy; /members is what the thief wants."""
    path, address = "/members", f"{API_URL}/members"
    victim, thief = world.client("owner", "owner"), DeviceKey()

    def credentials(token: str, proof: str) -> dict[str, str]:
        """Headers of a request with these credentials."""
        return {"Authorization": f"DPoP {token}", "DPoP": proof}

    def get(headers: dict[str, str]) -> httpx.Response:
        """Ask for the staff list."""
        return call_app(world.api, "GET", path, headers)

    recorded = victim.headers("GET", path)
    get(recorded)  # The honest request, which the attacker listens to.
    old = world.issuer.token("owner", "owner", victim.device, exp=int(time.time()) - 60)
    unknown_signer = type(world.issuer)()
    forged = unknown_signer.token("owner", "owner", victim.device)
    weak = world.client("owner", "owner", methods=("pwd",))
    other_owner = world.client("binu-owner", "owner")
    cashier = world.client("cashier", "desktop")
    owners_job = victim.call("GET", "/me").json()["jobs"][0]["membership_id"]
    cashier_as_owner = world.client("cashier", "desktop")
    cashier_as_owner.extra_headers = {"X-Medora-Membership": owners_job}
    shop, sister = world.asha.shop_id, world.asha.other_shop_id
    proof_for = victim.device.proof
    return [
        Attack("Replay: send a recorded request again", lambda: get(recorded), was_unauthorised),
        Attack(
            "Stolen token, used as an ordinary bearer token",
            lambda: get({"Authorization": f"Bearer {victim.token}"}),
            was_unauthorised,
        ),
        Attack(
            "Stolen token on the thief's own device",
            lambda: get(credentials(victim.token, thief.proof("GET", address, victim.token))),
            was_unauthorised,
        ),
        Attack(
            "Proof made for another address",
            lambda: get(credentials(victim.token, proof_for("GET", f"{API_URL}/me", victim.token))),
            was_unauthorised,
        ),
        Attack(
            "Expired token", lambda: get(credentials(old, proof_for("GET", address, old))), was_unauthorised
        ),
        Attack(
            "Token signed by somebody else",
            lambda: get(credentials(forged, proof_for("GET", address, forged))),
            was_unauthorised,
        ),
        Attack(
            "v1's way in: only a tenant ID in a header",
            lambda: get({"X-Tenant-ID": str(world.asha.tenant_id)}),
            was_unauthorised,
        ),
        Attack("Owner with only a password", lambda: weak.call("GET", path), was_unauthorised),
        Attack(
            "Foreign ID (IDOR): another pharmacy's owner opens this shop",
            lambda: other_owner.call("GET", f"/shops/{shop}"),
            shows_nothing,
        ),
        Attack(
            "Foreign ID (IDOR): another pharmacy's owner reads this stock",
            lambda: other_owner.call("GET", f"/shops/{shop}/stock"),
            shows_nothing,
        ),
        Attack(
            "Foreign ID (IDOR): a cashier opens the sister shop",
            lambda: cashier.call("GET", f"/shops/{sister}"),
            shows_nothing,
        ),
        Attack(
            "Broken access control: a cashier names the owner's job",
            lambda: cashier_as_owner.call("GET", f"/shops/{shop}"),
            shows_nothing,
        ),
        Attack(
            "Broken access control: a cashier asks for the staff list",
            lambda: cashier.call("GET", path),
            shows_nothing,
        ),
    ]


def check_attacks(world: World, runner: Runner) -> CheckResult:
    """Run every attack, and before and after them the honest request."""
    record = CheckRecorder(
        "attacks",
        "Attacks are refused",
        "Broken access control, foreign IDs, replayed, stolen, forged and expired tokens all fail.",
        "Each line is one real attack made for this page. The honest owner asks for the same data before and after, "
        "so a refusal cannot simply mean that nothing works. The tests below try many more variants, also as a race.",
    )
    clock = time.monotonic()
    honest = world.client("owner", "owner")
    rows: list[tuple[str, list[GridCell]]] = []

    def ask_honestly(name: str) -> None:
        """The control: the owner's own request must work."""
        status = honest.call("GET", "/members").status_code
        if status != 200:
            record.problems.append(f"{name}: the honest request got {status}")
        rows.append(
            (name, [GridCell(str(status), "allowed" if status == 200 else "wrong"), GridCell("works")])
        )

    ask_honestly("Honest owner, before the attacks")
    refused = 0
    attacks = list_attacks(world)
    for attack in attacks:
        answer = attack.send()
        is_refused = attack.is_refused(answer)
        refused += is_refused
        if not is_refused:
            record.problems.append(f"{attack.name}: got through with {answer.status_code}")
        detail = answer.json() if isinstance(answer.json(), dict) else {}
        reason = str(detail.get("detail", "empty list"))
        kind = "denied" if is_refused else "wrong"
        rows.append((attack.name, [GridCell(str(answer.status_code), kind), GridCell(reason)]))
    ask_honestly("Honest owner, after the attacks")
    record.grid = Grid(["status", "answer"], rows)
    record.numbers["Attacks refused"] = f"{refused} of {len(attacks)}"
    record.seconds = time.monotonic() - clock
    run_tests(record, runner, ["tests/integration/test_sign_in_attacks.py"])
    return record.finish()


def wait_for_the_end(staff: AppClient, path: str, expires_at: datetime) -> datetime | None:
    """Wait until shortly before the end, then use the access until it is refused.

    Every use is an entry in the pharmacy's audit log, so asking during the whole minute would bury the other entries.

    Returns:
        The moment of the first refusal, or None if it never came.
    """
    quiet_seconds = (expires_at - datetime.now(UTC)).total_seconds() - 2
    time.sleep(max(quiet_seconds, 0))
    while datetime.now(UTC) < expires_at + timedelta(seconds=10):
        if staff.call("GET", path).status_code == 403:
            return datetime.now(UTC)
        time.sleep(0.25)
    return None


def check_consent(world: World, runner: Runner) -> CheckResult:
    """Follow one support access of one minute from the request to its automatic end, in real time."""
    record = CheckRecorder(
        "consent",
        "Support access: from request to automatic end",
        "Staff see nothing without the owner's consent; with it, the access ends by itself on time and every step is in "
        "the pharmacy's audit chain.",
        "One access of one minute is followed with the real clock. Nobody ends it: this page only keeps asking until the "
        "API refuses. Then the owner reads the audit log and has its chain checked.",
    )
    clock = time.monotonic()
    shop = f"/shops/{world.asha.shop_id}"
    staff, owner = world.client("sentinel_support", "admin"), world.client("owner", "owner")
    timeline: list[tuple[str, list[GridCell]]] = []

    def note(text: str, answer: httpx.Response, expected: int) -> None:
        """Add one step to the table and record a problem if the status is unexpected."""
        is_right = answer.status_code == expected
        if not is_right:
            record.problems.append(f"{text}: {answer.status_code}, expected {expected}")
        kind = ("allowed" if expected < 400 else "denied") if is_right else "wrong"
        moment = datetime.now(UTC).strftime("%H:%M:%S.%f")[:-3]
        timeline.append((text, [GridCell(moment), GridCell(str(answer.status_code), kind)]))

    note("Staff open the shop without asking", staff.call("GET", shop), 403)
    body = {
        "tenant_id": str(world.asha.tenant_id),
        "shop_id": str(world.asha.shop_id),
        "reason": "showcase",
        "minutes": 1,
    }
    asked = staff.call("POST", "/support/access-requests", json=body)
    note("Staff ask for one minute", asked, 201)
    request_id = str(asked.json()["request_id"])
    staff.extra_headers = {"X-Medora-Consent": request_id}
    note("Staff try before the owner has decided", staff.call("GET", shop), 403)
    decided = owner.call("POST", f"/access-requests/{request_id}/decision", json={"approve": True})
    note("The owner approves in the owner app", decided, 200)
    # The API answers in the database's time zone; the page shows everything in UTC.
    expires_at = datetime.fromisoformat(decided.json()["expires_at"]).astimezone(UTC)
    note("Staff open the shop", staff.call("GET", shop), 200)
    note(
        "Staff open the sister shop, which was not part of it",
        staff.call("GET", f"/shops/{world.asha.other_shop_id}"),
        404,
    )

    ended_at = wait_for_the_end(staff, shop, expires_at)
    note("One minute later, without anybody doing anything", staff.call("GET", shop), 403)
    if ended_at is None:
        record.problems.append("the access did not end")
    else:
        delay = (ended_at - expires_at).total_seconds()
        record.numbers["Promised end"] = expires_at.strftime("%H:%M:%S.%f")[:-3] + " UTC"
        record.numbers["First refusal"] = ended_at.strftime("%H:%M:%S.%f")[:-3] + " UTC"
        # A tiny negative value would mean that the access ended too early.
        if not 0 <= delay <= EXPIRY_TOLERANCE_SECONDS:
            record.problems.append(f"the access ended {delay:.2f} s after the promised time")
    record.grid = Grid(["time (UTC)", "status"], timeline)

    params: dict[str, Any] = {"entity_type": "access_request", "entity_id": request_id, "limit": 200}
    entries = owner.call("GET", "/audit-log", params=params).json()
    actions = [entry["action"] for entry in reversed(entries)]
    record.output_parts.append("The pharmacy's audit log about this access:")
    for action in dict.fromkeys(actions):
        record.output_parts.append(f"  {action:24} {actions.count(action)} x")
    milestones = [action for action in actions if action != "support.opened"]
    if milestones != ["support.requested", "support.approved", "support.access_expired"]:
        record.problems.append(f"unexpected audit entries: {milestones}")
    if "support.opened" not in actions:
        record.problems.append("using the access left no trace")
    if owner.call("GET", "/audit-log/verification").json()["is_intact"] is not True:
        record.problems.append("the audit chain is damaged")
    record.numbers["Audit entries about this access"] = str(len(actions))
    record.seconds = time.monotonic() - clock
    run_tests(record, runner, ["tests/integration/test_support_access.py"])
    return record.finish()


def check_portability(world: World, runner: Runner) -> CheckResult:
    """Move a pharmacist from the first pharmacy to the second one and look from both sides."""
    record = CheckRecorder(
        "portability",
        "A pharmacist moves to another shop",
        "The profile belongs to the person: it survives the move, and neither shop learns anything about the other.",
        "A pharmacist is hired, leaves, and is hired by the second pharmacy. After every step, both owners list their "
        "staff. The tests also search everything the owners can read for the other shop's IDs.",
    )
    clock = time.monotonic()
    number = f"KL-MOVE-{uuid.uuid4().hex[:6]}"
    first, second = world.client("owner", "owner"), world.client("binu-owner", "owner")
    rows: list[tuple[str, list[GridCell]]] = []

    def look(step: str, seen_by_first: bool, seen_by_second: bool) -> None:
        """Compare what both owners see with what they should see."""
        cells: list[GridCell] = []
        for owner, expected in ((first, seen_by_first), (second, seen_by_second)):
            is_seen = number in owner.call("GET", "/members").text
            if is_seen != expected:
                record.problems.append(f"{step}: wrong view")
            kind = "wrong" if is_seen != expected else ("allowed" if is_seen else "denied")
            cells.append(GridCell("sees the profile" if is_seen else "sees nothing", kind))
        profile = beena.call("GET", "/me").json()["pharmacist_profile"]
        if profile is None or profile["council_number"] != number:
            record.problems.append(f"{step}: the person's own profile changed")
        rows.append((step, [*cells, GridCell(str(profile and profile["council_number"]))]))

    beena = world.client("showcase-beena", "desktop")
    beena.call("PUT", "/me/pharmacist-profile", json={"council_number": number})
    look("Before any job", False, False)
    job = world.hire("showcase-beena", "pharmacist", world.asha, world.asha.shop_id)
    look("Works in the first pharmacy", True, False)
    first.call("DELETE", f"/members/{job}")
    look("Has left the first pharmacy", False, False)
    world.hire("showcase-beena", "pharmacist", world.binu, world.binu.shop_id)
    look("Works in the second pharmacy", False, True)
    record.grid = Grid(["first pharmacy's owner", "second pharmacy's owner", "own profile"], rows)
    record.seconds = time.monotonic() - clock
    run_tests(record, runner, ["tests/integration/test_people_and_duty.py"])
    return record.finish()


def check_offline(runner: Runner) -> CheckResult:
    """Check the offline pass in both languages."""
    record = CheckRecorder(
        "offline",
        "The counter without internet",
        "The desktop accepts the API's signed pass without asking a server, and refuses edited, expired and foreign "
        "ones, also after the clock was turned back.",
        "The TypeScript code of the desktop app checks a pass that the Python code of the API has signed. Then the API's "
        "own tests check what a pass contains and that it cannot be used as a login.",
    )
    done = record.run(runner, ["node", "--test", OFFLINE_TESTS], NODE_TIMEOUT_SECONDS)
    record.expect_exit(done, 0, "the desktop's tests")
    if "# pass 7" not in done.output and "pass 7" not in done.output:
        record.problems.append("not all seven desktop tests ran")
    run_tests(record, runner, ["tests/integration/test_offline_pass_api.py"])
    return record.finish()


# Which check decides each gate. G1 to G4 are the exit-gate sentences from the plan; G0 and G5 are tasks 1 and 7.
GATES = [
    ("G0", "login", "A real identity provider signs people in with two factors"),
    ("G1", "grid", "Every role x endpoint: allowed and denied match the matrix exactly"),
    ("G2", "attacks", "Broken access control, IDOR, token replay and expired tokens all fail"),
    ("G3", "consent", "No admin access without consent; with it, it ends on time and is in the audit chain"),
    ("G4", "portability", "A pharmacist's profile survives a move without leaking either shop's data"),
    ("G5", "offline", "The desktop works offline with a short-lived signed pass"),
]


def compute_phase3_gates(checks: list[CheckResult]) -> list[Gate]:
    """Turn the check results into gates. A check that did not run is NOT RUN, which is not a pass."""
    by_id = {check.check_id: check for check in checks}
    gates: list[Gate] = []
    for gate_id, check_id, claim in GATES:
        check = by_id.get(check_id)
        if check is None:
            gates.append(Gate(gate_id, claim, False, NOT_RUN, "the check did not run"))
            continue
        numbers = "; ".join(f"{name}: {value}" for name, value in check.numbers.items())
        detail = "; ".join(check.notes) or numbers
        gates.append(Gate(gate_id, claim, check.status == PASS, check.status, detail))
    return gates


@contextmanager
def demo_world() -> Generator[World, None, None]:
    """Two pharmacies in an empty database, with a key for offline passes. Everything is removed afterwards."""
    with (
        postgres_server() as server_url,
        empty_database(server_url) as admin_url,
        tempfile.TemporaryDirectory() as folder,
    ):
        upgrade(admin_url)
        rotate_key(Path(folder), datetime.now(UTC), timedelta(hours=12))
        yield make_world(admin_url, create_app_login(admin_url), Path(folder))


def run_phase3(repo_root: Path, make_runner: RunnerFactory = SubprocessRunner) -> Report:
    """Run every Phase 3 check live and return the report. It passes only if all gates pass.

    Side effects:
        Starts PostgreSQL and Keycloak in Docker and removes them at the end.
    """
    clock = time.monotonic()
    started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    runner = make_runner(repo_root)
    facts = collect_facts(runner, started)
    checks = [check_real_login(runner)]
    with demo_world() as world:
        for check in (check_grid, check_attacks, check_consent, check_portability):
            checks.append(check(world, runner))
    checks.append(check_offline(runner))
    add_ci_link(checks)
    gates = compute_phase3_gates(checks)
    passed = all(gate.passed for gate in gates)
    return Report(facts, checks, gates, passed, started, time.monotonic() - clock, phase=3)
