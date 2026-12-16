"""Read capacity in cost reports (DDB_SHOW_COST=true).

DynamoDB fills ReadCapacityUnits only in some response shapes. For a
read-only server all consumed capacity is read capacity, so
read_capacity_units must never report 0.0 when capacity was consumed.
"""

from __future__ import annotations

import pytest

from ddb_explorer_mcp import server as srv


@pytest.fixture
def show_cost(monkeypatch):
    monkeypatch.setattr(srv, "SHOW_COST", True)
    monkeypatch.setattr(srv, "_RCC_KWARGS", {"ReturnConsumedCapacity": "INDEXES"})


class TestReadUnits:
    def test_top_level_read_units_win(self):
        assert srv._read_units({"ReadCapacityUnits": 1.5, "CapacityUnits": 9.0}) == 1.5

    def test_table_breakdown_when_no_top_level_split(self):
        cc = {"CapacityUnits": 4.0, "Table": {"ReadCapacityUnits": 3.0}}
        assert srv._read_units(cc) == 3.0

    def test_aggregate_when_no_read_split(self):
        # The shape DynamoDB returns for ReturnConsumedCapacity=TOTAL.
        assert srv._read_units({"TableName": "t", "CapacityUnits": 2.5}) == 2.5

    def test_empty_block_is_zero(self):
        assert srv._read_units({}) == 0.0


class TestConsumedCapacity:
    def test_aggregate_only_block_reports_read_units(self, show_cost):
        out = srv._consumed_capacity({"ConsumedCapacity": {"TableName": "t", "CapacityUnits": 0.5}})
        assert out == {"table": "t", "capacity_units": 0.5, "read_capacity_units": 0.5}

    def test_none_when_show_cost_off(self, monkeypatch):
        monkeypatch.setattr(srv, "SHOW_COST", False)
        assert srv._consumed_capacity({"ConsumedCapacity": {"CapacityUnits": 1.0}}) is None


class TestToolsReportReadUnits:
    """End to end against moto: capacity consumed means read units above zero."""

    def test_get_item(self, ddb, orders_table, show_cost):
        out = ddb.get_item("orders", key={"pk": "USER#0", "sk": "ORDER#000"})
        cc = out["consumed_capacity"]
        assert cc["capacity_units"] > 0
        assert cc["read_capacity_units"] == cc["capacity_units"]

    def test_scan(self, ddb, orders_table, show_cost):
        out = ddb.scan("orders")
        cc = out["consumed_capacity"]
        assert cc["capacity_units"] > 0
        assert cc["read_capacity_units"] == cc["capacity_units"]

    def test_batch_get_item(self, ddb, orders_table, show_cost):
        keys = [{"pk": "USER#0", "sk": "ORDER#000"}, {"pk": "USER#1", "sk": "ORDER#001"}]
        out = ddb.batch_get_item("orders", keys=keys)
        cc = out["consumed_capacity"]
        assert cc["capacity_units"] > 0
        assert cc["read_capacity_units"] == cc["capacity_units"]
