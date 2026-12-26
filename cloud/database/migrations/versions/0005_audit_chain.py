"""The audit log: who did what, linked together so that later changes are noticed.

cloud/audit/chain.py explains the idea of the chain. This step creates:
- audit_log: the entries. They can be added and read, never changed.
- audit_chain_heads: number and fingerprint of each tenant's newest entry. Without it, deleting the newest
  entries would go unnoticed, because the remaining ones still fit together.
- append_audit_entry: the only way to add an entry.

Every tenant has its own chain (decided in docs/adr/ADR-005-audit-chain.md).
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

# Same rule as encode_field in cloud/audit/chain.py: length, colon, text.
CREATE_AUDIT_FIELD = """
CREATE FUNCTION audit_field(value text) RETURNS bytea
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
AS $$ SELECT convert_to(octet_length(value)::text || ':' || value, 'UTF8') $$
"""

# SECURITY DEFINER means: runs with the permissions of the function's owner, not of the caller. The app may call
# this function, but may not write to the two tables itself, so it cannot add a forged or unlinked entry.
# The tenant is not a parameter. It comes from the same setting that isolates tenants, so nobody can write into
# another tenant's history. A fixed search_path stops a caller from slipping in look-alike tables.
CREATE_APPEND_ENTRY = """
CREATE FUNCTION append_audit_entry(
    new_actor text, new_action text, new_entity_type text, new_entity_id text, new_details text,
    new_request_id text
) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
DECLARE
    tenant uuid := current_tenant_id();
    head audit_chain_heads%ROWTYPE;
    next_sequence bigint;
    moment timestamptz;
    new_hash bytea;
BEGIN
    IF tenant IS NULL THEN
        RAISE EXCEPTION 'no tenant is set, so there is no chain to add to' USING ERRCODE = 'insufficient_privilege';
    END IF;

    -- The first entry of a tenant starts from 32 zero bytes.
    INSERT INTO audit_chain_heads (tenant_id, sequence, entry_hash)
    VALUES (tenant, 0, decode(repeat('00', 32), 'hex'))
    ON CONFLICT (tenant_id) DO NOTHING;

    -- FOR UPDATE locks the end of the chain until this transaction finishes. Two tills that add an entry at the
    -- same moment take turns, so they can never both link to the same entry.
    SELECT * INTO head FROM audit_chain_heads WHERE tenant_id = tenant FOR UPDATE;
    next_sequence := head.sequence + 1;
    moment := clock_timestamp();

    -- The order of the fields must match compute_hash in cloud/audit/chain.py.
    new_hash := sha256(
        head.entry_hash
        || audit_field(tenant::text)
        || audit_field(next_sequence::text)
        || audit_field(to_char(moment AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'))
        || audit_field(new_actor)
        || audit_field(new_action)
        || audit_field(new_entity_type)
        || audit_field(new_entity_id)
        || audit_field(new_details)
        || audit_field(new_request_id)
    );
    INSERT INTO audit_log (tenant_id, sequence, occurred_at, actor, action, entity_type, entity_id, details,
                           request_id, previous_hash, entry_hash)
    VALUES (tenant, next_sequence, moment, new_actor, new_action, new_entity_type, new_entity_id, new_details,
            new_request_id, head.entry_hash, new_hash);
    UPDATE audit_chain_heads SET sequence = next_sequence, entry_hash = new_hash WHERE tenant_id = tenant;
    RETURN next_sequence;
END
$$
"""
APPEND_ENTRY_SIGNATURE = "append_audit_entry(text, text, text, text, text, text)"


def fingerprint(name: str, comment: str) -> sa.Column[object]:
    """A SHA-256 fingerprint, always exactly 32 bytes."""
    return sa.Column(name, sa.LargeBinary, nullable=False, comment=comment)


def text(name: str, comment: str) -> sa.Column[object]:
    """A text that must be present. A missing value (NULL) could not be part of the fingerprint."""
    return sa.Column(name, sa.Text, nullable=False, comment=comment)


def upgrade() -> None:
    """Create the tables, the function, the append-only protection and the tenant isolation."""
    op.create_table(
        "audit_log",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        sa.Column("sequence", sa.BigInteger, nullable=False, comment="1, 2, 3, ... per tenant, without gaps"),
        sa.Column(
            "occurred_at", sa.DateTime(timezone=True), nullable=False, comment="Set by the database, in UTC"
        ),
        text("actor", "Who did it"),
        text("action", "What was done, such as stock.sold"),
        text("entity_type", "Kind of thing it was done to, such as stock_movement"),
        text("entity_id", "ID of that thing"),
        text("details", "More information as JSON, kept as exact text because the fingerprint covers it"),
        text("request_id", "The request that caused it, to find its log lines; empty if there was none"),
        fingerprint("previous_hash", "Fingerprint of the entry before this one"),
        fingerprint("entry_hash", "Fingerprint of this entry, which includes previous_hash"),
        sa.PrimaryKeyConstraint("tenant_id", "sequence", name="audit_log_pkey"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="audit_log_tenant_fkey"),
        sa.CheckConstraint("sequence > 0", name="audit_log_sequence_positive"),
        sa.CheckConstraint("btrim(actor) <> ''", name="audit_log_actor_not_blank"),
        sa.CheckConstraint("btrim(action) <> ''", name="audit_log_action_not_blank"),
        sa.CheckConstraint("details IS JSON", name="audit_log_details_json"),
        sa.CheckConstraint(
            "octet_length(previous_hash) = 32 AND octet_length(entry_hash) = 32", name="audit_log_hash_length"
        ),
        comment="History of every important action. Entries are linked, so tampering is noticed",
    )
    # Answers "show me everything that happened to this thing" without reading the whole history.
    op.create_index("audit_log_by_entity", "audit_log", ["tenant_id", "entity_type", "entity_id", "sequence"])
    op.create_table(
        "audit_chain_heads",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        sa.Column("sequence", sa.BigInteger, nullable=False, comment="Number of the newest entry"),
        fingerprint("entry_hash", "Fingerprint of the newest entry"),
        sa.PrimaryKeyConstraint("tenant_id", name="audit_chain_heads_pkey"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="audit_chain_heads_tenant_fkey"),
        comment="The end of each tenant's audit chain, so that missing newest entries are noticed",
    )
    op.execute(CREATE_AUDIT_FIELD)
    op.execute(CREATE_APPEND_ENTRY)
    op.execute(
        "CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log "
        "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()"
    )
    for table in ("audit_log", "audit_chain_heads"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_own_tenant ON {table} "
            "USING (tenant_id = (SELECT current_tenant_id())) "
            "WITH CHECK (tenant_id = (SELECT current_tenant_id()))"
        )
        op.execute(f"GRANT SELECT ON {table} TO medora_app")
    # New functions may be called by everybody unless that is taken away.
    op.execute(f"REVOKE EXECUTE ON FUNCTION {APPEND_ENTRY_SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {APPEND_ENTRY_SIGNATURE} TO medora_app")


def downgrade() -> None:
    """Remove the function first, because it uses the tables."""
    op.execute(f"DROP FUNCTION {APPEND_ENTRY_SIGNATURE}")
    op.execute("DROP FUNCTION audit_field(text)")
    op.drop_table("audit_chain_heads")
    op.drop_table("audit_log")
