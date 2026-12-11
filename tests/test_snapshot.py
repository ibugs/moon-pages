import copy
import datetime
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

spec = importlib.util.spec_from_file_location(
    "export_snapshot", Path(__file__).parents[1] / "scripts/export_snapshot.py")
export = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export)


def source_payload():
    strategy = {
        "title": "示例", "start_date": "20260101", "end_date": "20261126",
        "equity_curve": [
            {"date": "20260101", "net_value": 1.0, "drawdown": 0.0},
            {"date": "20261126", "net_value": 0.75, "drawdown": -0.25},
        ],
        "monthly_returns": [{"year": 2026, "month": 11, "return_pct": -25.0,
                             "end_date": "20261126"}],
        "annual_returns": [{"year": 2026, "return_pct": -25.0, "end_date": "20261126"}],
        "recent_trades": [{"ts": "2026-11-26T09:00:00+08:00", "symbol": "TEST.demo",
                           "direction": "BUY", "offset": "CLOSE", "trade_price": 10.5,
                           "traded": 2, "close_pnl": -3.5, "order_id": "DEMO_INTERNAL_ID"}],
    }
    return {"period": "ytd", "updated_at": "2026-11-26 09:00:00",
            "access": {"credential": "DEMO_PRIVATE_VALUE"},
            "strategies": [dict(copy.deepcopy(strategy), view=view)
                           for view in ("all-pro", "all", "mas", "mas-if", "dzi", "atlas")]}


class SnapshotTests(unittest.TestCase):
    def test_public_export_excludes_internal_fields(self):
        payload = source_payload()
        for strategy in payload["strategies"]:
            strategy["account_id"] = "DEMO_PRIVATE_VALUE"
            strategy["equity_curve"][0]["private"] = "DEMO_PRIVATE_VALUE"
            strategy["monthly_returns"][0]["private"] = "DEMO_PRIVATE_VALUE"
        result = export.public_payload(payload, lambda curve: {"sharpe": 1.25,
                                                              "private": "DEMO_PRIVATE_VALUE"})
        serialized = json.dumps(result)
        self.assertNotIn("DEMO_PRIVATE_VALUE", serialized)
        self.assertNotIn("DEMO_INTERNAL_ID", serialized)
        self.assertNotIn("account_id", serialized)
        self.assertEqual(result["strategies"][0]["recent_trades"], [])

    def test_preserves_performance_values(self):
        payload = source_payload()
        result = export.public_payload(payload, lambda curve: {"sharpe": 1.25})
        for public in result["strategies"]:
            original = next(s for s in payload["strategies"] if s["view"] == public["view"])
            self.assertEqual(original["equity_curve"], public["equity_curve"])
            self.assertEqual(original["monthly_returns"], public["monthly_returns"])
            self.assertEqual(original["annual_returns"], public["annual_returns"])
            self.assertEqual(public["risk_metrics"]["sharpe"], 1.25)

    def test_rejects_incomplete_source(self):
        payload = source_payload()
        payload["strategies"][0]["equity_curve"] = []
        with self.assertRaises(ValueError):
            export.public_payload(payload, lambda curve: {"sharpe": None})

    def test_atlas_and_its_trades_are_excluded_without_mutating_source(self):
        payload = source_payload()
        untouched = copy.deepcopy(payload)
        result = export.public_payload(payload, lambda curve: {"sharpe": 1.25})
        self.assertEqual([s["view"] for s in result["strategies"]], ["all-pro"])
        self.assertEqual(result["strategies"][0]["recent_trades"], [])
        self.assertNotIn("TEST.demo", json.dumps(result))
        self.assertEqual(payload, untouched)

    def test_hidden_strategies_are_excluded_and_launch_dates_are_public(self):
        payload = source_payload()
        for view in ("all", "mas", "dzi", "atlas", "future-strategy"):
            hidden = dict(copy.deepcopy(payload["strategies"][0]), view=view)
            payload["strategies"].insert(1, hidden)
        result = export.public_payload(payload, lambda curve: {"sharpe": 1.25})
        self.assertEqual([s["view"] for s in result["strategies"]], ["all-pro"])
        self.assertEqual([s["launch_date"] for s in result["strategies"]],
                         ["20261126"])
        for view in ("all", "mas", "dzi", "atlas", "future-strategy"):
            self.assertNotIn(json.dumps(view), json.dumps(result))

    def test_rejects_source_without_all_weather_2(self):
        payload = source_payload()
        payload["strategies"] = [s for s in payload["strategies"] if s["view"] != "all-pro"]
        with self.assertRaises(ValueError):
            export.public_payload(payload, lambda curve: {"sharpe": None})

    def test_rejects_duplicate_public_strategy(self):
        payload = source_payload()
        payload["strategies"].append(copy.deepcopy(payload["strategies"][0]))
        with self.assertRaises(ValueError):
            export.public_payload(payload, lambda curve: {"sharpe": 1.25})

    def test_launch_period_can_wait_for_first_available_record(self):
        payload = source_payload()
        payload["period"] = "since_launch"
        payload["strategies"][0].update(
            equity_curve=[], monthly_returns=[], annual_returns=[], start_date=None, end_date=None)
        result = export.public_payload(payload, lambda curve: {"sharpe": 1.25})
        self.assertEqual(result["strategies"][0]["equity_curve"], [])
        self.assertIsNone(result["strategies"][0]["risk_metrics"]["sharpe"])

    def test_invalid_numeric_export_keeps_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            destination = export.write_snapshot({"valid": True}, output_dir)
            previous = destination.read_bytes()
            with self.assertRaises(ValueError):
                export.write_snapshot({"net_value": float("nan")}, output_dir)
            self.assertEqual(destination.read_bytes(), previous)


class SnapshotIsolationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        curve = source_payload()["strategies"][0]["equity_curve"]
        self.source = {
            "view": "all-pro", "updated_at": "SOURCE_UPDATED_AT",
            "all_weather": {"equity_curve": curve},
        }
        self.redis = SimpleNamespace(
            get=AsyncMock(return_value="YOUR_TEST_CREDENTIAL"), aclose=AsyncMock())

        async def fetch(*, token, view, period_years):
            if view != "all-pro":
                raise AssertionError("Requested a non-public strategy: " + view)
            return copy.deepcopy(self.source)

        self.dashboard = SimpleNamespace(
            get_redis=AsyncMock(return_value=self.redis), AUTH_TOKEN_KEY="TEST_AUTH_KEY",
            get_all_dashboards=AsyncMock(side_effect=fetch),
            AllWeatherPeriodYears=SimpleNamespace(RECENT_10=10),
            build_all_weather_risk_metrics=Mock(return_value={"sharpe": 1.25}),
            pool=SimpleNamespace(disconnect=AsyncMock()),
        )
        self.moon = SimpleNamespace(
            build_moon_payload=Mock(side_effect=AssertionError("Shared aggregator called")),
            period_start=Mock(return_value="20250101"),
            performance_series=Mock(return_value=(curve, [], [])),
        )

    async def test_export_only_reads_public_source_without_shared_aggregator(self):
        result = await export.build_snapshot(self.dashboard, self.moon)
        self.assertEqual(list(result["periods"]), list(export.PERIODS))
        self.assertEqual(self.dashboard.get_all_dashboards.await_count, 1)
        self.assertEqual(self.dashboard.get_all_dashboards.call_args.kwargs["view"], "all-pro")
        self.moon.build_moon_payload.assert_not_called()
        for period in result["periods"].values():
            self.assertEqual(period["updated_at"], "SOURCE_UPDATED_AT")
            self.assertEqual([s["view"] for s in period["strategies"]], ["all-pro"])
        self.redis.aclose.assert_awaited_once()
        self.dashboard.pool.disconnect.assert_awaited_once()

    async def test_rejects_wrong_source_identity(self):
        self.source["view"] = "mas"
        with self.assertRaisesRegex(ValueError, "all-pro"):
            await export.build_snapshot(self.dashboard, self.moon)
        self.redis.aclose.assert_awaited_once()
        self.dashboard.pool.disconnect.assert_awaited_once()

    async def test_fetch_exception_identifies_strategy_and_closes_resources(self):
        self.dashboard.get_all_dashboards.side_effect = RuntimeError("TEST_SOURCE_FAILURE")
        with self.assertRaisesRegex(RuntimeError, "all-pro"):
            await export.build_snapshot(self.dashboard, self.moon)
        self.redis.aclose.assert_awaited_once()
        self.dashboard.pool.disconnect.assert_awaited_once()

    async def test_empty_public_curve_keeps_previous_snapshot(self):
        self.moon.performance_series.return_value = ([], [], [])
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            destination = export.write_snapshot({"generated_at": "PREVIOUS_TIME"}, output_dir)
            previous = destination.read_bytes()
            with self.assertRaisesRegex(ValueError, "all-pro"):
                snapshot = await export.build_snapshot(self.dashboard, self.moon)
                export.write_snapshot(snapshot, output_dir)
            self.assertEqual(destination.read_bytes(), previous)

    def test_sources_and_public_rows_are_matched_by_name(self):
        second = copy.deepcopy(self.source)
        second["view"] = "second-public"
        second["all_weather"]["equity_curve"][-1]["net_value"] = 2.0
        sources = {"unpublished": {"error": "TEST_ERROR"},
                   "second-public": second, "all-pro": self.source}
        config = dict(export.PUBLIC_STRATEGIES, **{
            "second-public": {"title": "示例公开策略", "launch_date": "20261126"}})
        self.moon.performance_series.side_effect = lambda curve, start, end: (curve, [], [])
        with patch.object(export, "PUBLIC_STRATEGIES", config):
            payload = export.build_period_payload(
                sources, "ytd", self.moon, datetime.date(2026, 12, 11))
            payload["strategies"].reverse()
            result = export.public_payload(payload, self.dashboard.build_all_weather_risk_metrics)
        self.assertEqual([s["view"] for s in result["strategies"]],
                         ["all-pro", "second-public"])
        self.assertEqual([s["equity_curve"][-1]["net_value"] for s in result["strategies"]],
                         [0.75, 2.0])
        self.assertEqual(result["updated_at"], "SOURCE_UPDATED_AT")

    async def test_public_source_error_keeps_previous_snapshot(self):
        self.source["error"] = "TEST_SOURCE_ERROR"
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            destination = export.write_snapshot({"generated_at": "PREVIOUS_TIME"}, output_dir)
            previous = destination.read_bytes()
            with self.assertRaisesRegex(RuntimeError, "all-pro"):
                snapshot = await export.build_snapshot(self.dashboard, self.moon)
                export.write_snapshot(snapshot, output_dir)
            self.assertEqual(destination.read_bytes(), previous)
        self.redis.aclose.assert_awaited_once()
        self.dashboard.pool.disconnect.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
