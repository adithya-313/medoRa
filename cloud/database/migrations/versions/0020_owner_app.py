"""What the owner app stores itself: goals, choices, notes about unusual things, birthdays, and requests to the counter.

    shop_goals        what the owner wants to reach in a month
    owner_settings    what the owner wants to see
    team_notes        "Ask Rahul" and Rahul's answer; only added to
    staff_birthdays   day and month, written by the person alone. The row is the consent: deleting it takes it back
    pharmacist_tasks  gets two kinds that come from the owner: sell_first and print_papers
    counters          know when their last backup was made

All other numbers of the owner app are calculated from bills and ledger when somebody asks. They are not stored, so they cannot differ.

Read next: cloud/owner/README.md.
"""

from __future__ import annotations

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

OWN_TENANT = "tenant_id = (SELECT current_tenant_id())"
SHOP_IN_SCOPE = "((SELECT sees_all_shops()) OR shop_id = (SELECT current_shop_id()))"
ME = "(SELECT current_person_id())"
DESKTOP, OWNER_APP = "desktop", "owner"
ACTIONS = [
    ("team.read", "See what was unusual at the counter, for the whole team, and ask about it"),
    ("self.read", "See the own work, answer the owner, and share the own birthday or not"),
    ("goal.manage", "Set goals, and choose what the owner app shows"),
    ("counter.ask", "Ask the counter to sell something first or to print papers"),
]
PERMISSIONS = [
    ("owner", "team.read", [DESKTOP, OWNER_APP]),
    ("owner", "self.read", [DESKTOP, OWNER_APP]),
    ("pharmacist", "self.read", [DESKTOP]),
    ("cashier", "self.read", [DESKTOP]),
    ("owner", "goal.manage", [DESKTOP, OWNER_APP]),
    ("owner", "counter.ask", [DESKTOP, OWNER_APP]),
]
# Table -> (what it is, columns with type and meaning, constraints), in the same form as in migration 0018.
TO_SHOP = "FOREIGN KEY (tenant_id, shop_id) REFERENCES shops (tenant_id, shop_id)"
TABLES: dict[str, tuple[str, list[tuple[str, str, str]], list[str]]] = {
    "owner_settings": (
        "What the owner wants to see. No row: everything is shown",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("shop_id", "uuid NOT NULL", ""),
            ("shows_health", "boolean NOT NULL DEFAULT true", "False: the Shop Health Score is hidden"),
            ("shows_goals", "boolean NOT NULL DEFAULT true", ""),
            ("changed_at", "timestamptz NOT NULL DEFAULT now()", ""),
        ],
        ["PRIMARY KEY (tenant_id, shop_id)", TO_SHOP],
    ),
    "shop_goals": (
        "What the owner wants to reach in a month",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("shop_id", "uuid NOT NULL", ""),
            ("month", "date NOT NULL CHECK (extract(day FROM month) = 1)", "The first day of the month"),
            (
                "kind",
                "text NOT NULL CHECK (kind IN ('sales', 'waste', 'complete_days'))",
                "sales and complete_days: at least. waste: at most",
            ),
            ("target", "bigint NOT NULL CHECK (target > 0)", "Paise; for complete_days: days"),
            ("actor", "text NOT NULL", ""),
            ("changed_at", "timestamptz NOT NULL DEFAULT now()", ""),
        ],
        [
            "PRIMARY KEY (tenant_id, shop_id, month, kind)",
            TO_SHOP,
            "CHECK (kind <> 'complete_days' OR target <= extract(day FROM (month + interval '1 month - 1 day')))",
        ],
    ),
    "team_notes": (
        "Questions of the owner about something unusual, and the answers. Never changed",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("note_id", "bigint GENERATED ALWAYS AS IDENTITY", ""),
            ("shop_id", "uuid NOT NULL", ""),
            ("alert_key", "text NOT NULL", "Which alert it is about, see cloud/owner/team.py"),
            ("about_person", "uuid", "Whom the alert is about. NULL: nobody, for example missing stock"),
            (
                "kind",
                "text NOT NULL CHECK (kind IN ('question', 'answer', 'fine'))",
                "fine: the owner has looked and it is all right",
            ),
            ("note", "text NOT NULL DEFAULT ''", "Empty only for fine"),
            ("author_id", "uuid NOT NULL", ""),
            ("author", "text NOT NULL", ""),
            ("created_at", "timestamptz NOT NULL DEFAULT now()", ""),
        ],
        [
            "PRIMARY KEY (tenant_id, note_id)",
            TO_SHOP,
            "CHECK (kind = 'fine' OR btrim(note) <> '')",
            "CHECK (kind <> 'answer' OR (about_person IS NOT NULL AND author_id = about_person))",
            "CHECK (kind <> 'question' OR about_person IS NOT NULL)",
        ],
    ),
    "staff_birthdays": (
        "Birthdays of people who agreed to share them. No year, because nobody needs the age",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("person_id", "uuid NOT NULL REFERENCES people", ""),
            ("birth_month", "smallint NOT NULL CHECK (birth_month BETWEEN 1 AND 12)", ""),
            ("birth_day", "smallint NOT NULL CHECK (birth_day BETWEEN 1 AND 31)", ""),
            ("agreed_at", "timestamptz NOT NULL DEFAULT now()", "When the person agreed"),
        ],
        [
            "PRIMARY KEY (tenant_id, person_id)",
            # 2028 has a 29th of February, so that this birthday can be entered. make_date refuses 31 June.
            "CHECK (make_date(2028, birth_month, birth_day) IS NOT NULL)",
        ],
    ),
}
INDEXES = [
    "CREATE INDEX team_notes_by_alert ON team_notes (tenant_id, shop_id, alert_key, note_id)",
    # The owner app asks for bills of a person and of a customer over some months.
    "CREATE INDEX bills_by_customer ON bills (tenant_id, shop_id, customer_id, billed_at) WHERE customer_id IS NOT NULL",
]


def may(action: str) -> str:
    """SQL that is true if the acting role may do this (see step 0009)."""
    return f"(SELECT current_role_may('{action}'))"


REPORTS = f"{may('report.read')} AND {SHOP_IN_SCOPE}"
PLANS = f"{may('goal.manage')} AND {SHOP_IN_SCOPE}"
RULES = [
    ("owner_settings", "SELECT", REPORTS),
    ("owner_settings", "INSERT", PLANS),
    ("owner_settings", "UPDATE", PLANS),
    ("shop_goals", "SELECT", REPORTS),
    ("shop_goals", "INSERT", PLANS),
    ("shop_goals", "UPDATE", PLANS),
    ("shop_goals", "DELETE", PLANS),
    # Staff see only what is about themselves.
    (
        "team_notes",
        "SELECT",
        f"({may('team.read')} OR ({may('self.read')} AND about_person = {ME})) AND {SHOP_IN_SCOPE}",
    ),
    (
        "team_notes",
        "INSERT",
        f"author_id = {ME} AND {SHOP_IN_SCOPE} AND CASE WHEN kind = 'answer' THEN {may('self.read')} ELSE {may('team.read')} END",
    ),
    ("staff_birthdays", "SELECT", f"{may('team.read')} OR ({may('self.read')} AND person_id = {ME})"),
    # Nobody can agree for somebody else, not even the owner.
    ("staff_birthdays", "INSERT", f"{may('self.read')} AND person_id = {ME}"),
    ("staff_birthdays", "UPDATE", f"{may('self.read')} AND person_id = {ME}"),
    ("staff_birthdays", "DELETE", f"{may('self.read')} AND person_id = {ME}"),
]
GRANTS = [
    ("SELECT, INSERT, UPDATE (shows_health, shows_goals, changed_at)", "owner_settings"),
    ("SELECT, INSERT, UPDATE (target, actor, changed_at), DELETE", "shop_goals"),
    (
        "SELECT, INSERT (tenant_id, shop_id, alert_key, about_person, kind, note, author_id, author)",
        "team_notes",
    ),
    ("SELECT, INSERT, UPDATE (birth_month, birth_day, agreed_at), DELETE", "staff_birthdays"),
    ("UPDATE (last_backup_at)", "counters"),
]
OLD_KINDS = [
    "oversold", "recalled_sold", "banned_sold", "prescription_missing", "prescription_reused", "approved_off_duty", "parked",
]  # fmt: skip
OWNER_KINDS = ["sell_first", "print_papers"]


def listed(words: list[str]) -> str:
    """["a", "b"] -> "'a', 'b'"."""
    return ", ".join(f"'{word}'" for word in words)


def set_task_kinds(kinds: list[str]) -> None:
    """Say which kinds of tasks exist."""
    op.execute("ALTER TABLE pharmacist_tasks DROP CONSTRAINT pharmacist_tasks_kind_known")
    op.execute(
        f"ALTER TABLE pharmacist_tasks ADD CONSTRAINT pharmacist_tasks_kind_known CHECK (kind IN ({listed(kinds)}))"
    )


def set_who_adds_tasks(condition: str) -> None:
    """Say who may write a task."""
    op.execute("DROP POLICY pharmacist_tasks_role_may_insert ON pharmacist_tasks")
    op.execute(
        "CREATE POLICY pharmacist_tasks_role_may_insert ON pharmacist_tasks AS RESTRICTIVE FOR INSERT TO medora_app "
        f"WITH CHECK ({condition} AND {SHOP_IN_SCOPE})"
    )


def create_table(name: str) -> None:
    """Create one table of TABLES with its explanations, visible only to its own pharmacy."""
    comment, columns, constraints = TABLES[name]
    parts = [f"{column} {kind}" for column, kind, _ in columns] + constraints
    op.execute(f"CREATE TABLE {name} ({', '.join(parts)})")
    op.execute(f"COMMENT ON TABLE {name} IS '{comment}'")
    for column, _, meaning in columns:
        if meaning:
            op.execute(f"COMMENT ON COLUMN {name}.{column} IS '{meaning}'")
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY {name}_own_tenant ON {name} USING ({OWN_TENANT}) WITH CHECK ({OWN_TENANT})")


def upgrade() -> None:
    """Create tables and permissions, and extend tasks and counters."""
    for name in TABLES:
        create_table(name)
    for statement in INDEXES:
        op.execute(statement)
    op.execute("ALTER TABLE counters ADD COLUMN last_backup_at timestamptz")
    op.execute("COMMENT ON COLUMN counters.last_backup_at IS 'When the counter last wrote a complete backup'")
    for action, description in ACTIONS:
        op.execute(f"INSERT INTO actions (action, description) VALUES ('{action}', '{description}')")
    for role, action, apps in PERMISSIONS:
        op.execute(
            "INSERT INTO role_permissions (role, action, apps, works_offline, needs_consent) "
            f"VALUES ('{role}', '{action}', ARRAY[{listed(apps)}], false, false)"
        )
    for table, command, condition in RULES:
        clauses = {
            "SELECT": f"USING ({condition})",
            "INSERT": f"WITH CHECK ({condition})",
            "UPDATE": f"USING ({condition}) WITH CHECK ({condition})",
            "DELETE": f"USING ({condition})",
        }
        op.execute(
            f"CREATE POLICY {table}_role_may_{command.lower()} ON {table} AS RESTRICTIVE FOR {command} "
            f"TO medora_app {clauses[command]}"
        )
    for rights, table in GRANTS:
        op.execute(f"GRANT {rights} ON {table} TO medora_app")
    op.execute(
        "CREATE TRIGGER team_notes_append_only BEFORE UPDATE OR DELETE ON team_notes FOR EACH ROW EXECUTE FUNCTION forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER team_notes_no_truncate BEFORE TRUNCATE ON team_notes FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()"
    )
    set_task_kinds(OLD_KINDS + OWNER_KINDS)
    set_who_adds_tasks(
        f"CASE WHEN kind IN ({listed(OWNER_KINDS)}) THEN {may('counter.ask')} ELSE {may('sync.use')} END"
    )


def downgrade() -> None:
    """Remove everything in the opposite order. Requests of the owner are deleted, because the older program does not know them."""
    op.execute(f"DELETE FROM pharmacist_tasks WHERE kind IN ({listed(OWNER_KINDS)})")
    set_who_adds_tasks(may("sync.use"))
    set_task_kinds(OLD_KINDS)
    op.execute("ALTER TABLE counters DROP COLUMN last_backup_at")
    op.execute("DROP INDEX bills_by_customer")
    for table in reversed(list(TABLES)):
        op.execute(f"DROP TABLE {table}")
    names = listed([action for action, _ in ACTIONS])
    op.execute(f"DELETE FROM role_permissions WHERE action IN ({names})")
    op.execute(f"DELETE FROM actions WHERE action IN ({names})")
