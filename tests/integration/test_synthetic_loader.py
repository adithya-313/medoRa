"""The synthetic stores fit into the real database and arrive completely."""

from __future__ import annotations

import psycopg
import pytest

from cloud.audit.log import verify_tenant_chain
from cloud.database.connection import tenant_transaction
from cloud.database.migrate import upgrade
from data.synthetic.generator import SyntheticConfig, generate
from data.synthetic.loader import load
from tools.testing.postgres import fetch_value

pytestmark = pytest.mark.integration


def test_a_generated_store_can_be_loaded(empty_database_url: str) -> None:
    """Two months pass every rule of the schema; counts match, devices have serials, the audit chain is intact."""
    upgrade(empty_database_url)
    dataset = generate(SyntheticConfig(days=60))
    with psycopg.connect(empty_database_url, autocommit=True) as admin:
        audit_entries = load(admin, dataset)
        assert fetch_value(admin, "SELECT count(*) FROM stock_movements") == len(dataset.movements)
        assert fetch_value(admin, "SELECT count(*) FROM batches") == len(dataset.batches)
        devices = "SELECT sum(quantity) FROM stock_movements JOIN product_devices USING (product_id) "
        received = fetch_value(admin, devices + "WHERE movement_type = 'received'")
        assert fetch_value(admin, "SELECT count(*) FROM device_units") == received > 0
        assert fetch_value(admin, "SELECT count(*) FROM audit_log") == audit_entries > 0
        for tenant_id in {shop.tenant_id for shop in dataset.shops}:
            with tenant_transaction(admin, tenant_id, frozen_view=True):
                assert verify_tenant_chain(admin, tenant_id).is_intact
