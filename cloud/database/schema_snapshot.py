"""Describe a database's complete structure as plain text lines, so that two databases can be compared.

Used to prove that undoing all migrations and applying them again gives exactly the same schema. PostgreSQL
keeps the description of its own tables in system tables (names starting with pg_). Each query below asks for
one kind of thing and returns one line of text per thing. "%%s" is a gap that PostgreSQL's format() fills in; the
percent sign is doubled because psycopg uses single ones for its own gaps.
"""

from __future__ import annotations

from cloud.database.connection import Connection

# Alembic's own bookkeeping table stays behind after a downgrade; it is not part of medoRa's schema.
IGNORED_TABLE = "alembic_version"

SNAPSHOT_QUERIES = {
    "relation": """
        SELECT format('%%s kind=%%s rls=%%s forced=%%s options=%%s access=%%s comment=%%s', relname, relkind,
                      relrowsecurity, relforcerowsecurity, reloptions, relacl, obj_description(oid, 'pg_class'))
        FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname NOT LIKE %(ignored)s || '%%'
    """,
    "column": """
        SELECT format('%%s.%%s position=%%s type=%%s required=%%s default=%%s identity=%%s comment=%%s', c.relname,
                      a.attname, a.attnum, format_type(a.atttypid, a.atttypmod), a.attnotnull,
                      pg_get_expr(d.adbin, d.adrelid), a.attidentity, col_description(c.oid, a.attnum))
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'v') AND a.attnum > 0
          AND NOT a.attisdropped AND c.relname <> %(ignored)s
    """,
    "constraint": """
        SELECT format('%%s.%%s %%s', conrelid::regclass, conname, pg_get_constraintdef(oid))
        FROM pg_constraint
        WHERE connamespace = 'public'::regnamespace AND conrelid::regclass::text <> %(ignored)s
    """,
    "index": """
        SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' AND tablename <> %(ignored)s
    """,
    "function": """
        SELECT format('%%s access=%%s', pg_get_functiondef(oid), proacl)
        FROM pg_proc WHERE pronamespace = 'public'::regnamespace
    """,
    "trigger": """
        SELECT pg_get_triggerdef(t.oid) FROM pg_trigger t
        JOIN pg_class c ON c.oid = t.tgrelid
        WHERE NOT t.tgisinternal AND c.relnamespace = 'public'::regnamespace
    """,
    "policy": """
        SELECT format('%%s.%%s command=%%s roles=%%s using=%%s check=%%s', tablename, policyname, cmd, roles, qual,
                      with_check)
        FROM pg_policies WHERE schemaname = 'public'
    """,
    "view": """
        SELECT format('%%s: %%s', viewname, definition) FROM pg_views WHERE schemaname = 'public'
    """,
}


def take_snapshot(connection: Connection) -> list[str]:
    """Return one line for every table, column, rule, index, function, trigger, policy and view.

    Args:
        connection: Connection as administrator to the database to describe.

    Returns:
        The lines in alphabetical order. Two databases have the same structure exactly if their lists are equal.
        A database without any medoRa tables gives an empty list.
    """
    lines: list[str] = []
    for kind, query in SNAPSHOT_QUERIES.items():
        for (description,) in connection.execute(query, {"ignored": IGNORED_TABLE}).fetchall():
            lines.append(f"{kind}: {description}")
    return sorted(lines)
