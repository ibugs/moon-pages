#!/usr/bin/env python3
"""Export only the public MOON view from the existing dashboard implementation."""
import argparse
import asyncio
import datetime
import importlib
import json
from pathlib import Path
import sys

PERIODS = ("10y", "5y", "3y", "1y", "ytd", "since_launch")
PUBLIC_STRATEGIES = {
    "all-pro": {"title": "全天候2.0", "launch_date": "20261126"},
}
BEIJING = datetime.timezone(datetime.timedelta(hours=8))


def public_payload(payload, risk_metrics):
    selected = [s for s in payload["strategies"] if s["view"] in PUBLIC_STRATEGIES]
    if (len(selected) != len(PUBLIC_STRATEGIES)
            or {s["view"] for s in selected} != set(PUBLIC_STRATEGIES)):
        raise ValueError("Unexpected strategy list; keeping the previous snapshot")
    by_view = {s["view"]: s for s in selected}
    strategies = []
    for view, config in PUBLIC_STRATEGIES.items():
        strategy = by_view[view]
        curve = [
            {field: point[field] for field in ("date", "net_value", "drawdown")}
            for point in strategy["equity_curve"]
        ]
        if not curve and payload["period"] != "since_launch":
            raise ValueError(f"Missing performance curve for {view}; keeping the previous snapshot")
        strategies.append({
            "view": strategy["view"],
            "title": strategy["title"],
            "launch_date": config["launch_date"],
            "start_date": strategy["start_date"],
            "end_date": strategy["end_date"],
            "equity_curve": curve,
            "monthly_returns": [
                {field: row[field] for field in ("year", "month", "return_pct", "end_date")}
                for row in strategy["monthly_returns"]
            ],
            "annual_returns": [
                {field: row[field] for field in ("year", "return_pct", "end_date")}
                for row in strategy["annual_returns"]
            ],
            "recent_trades": [],
            "risk_metrics": {"sharpe": risk_metrics(strategy["equity_curve"])["sharpe"] if curve else None},
        })
    return {"period": payload["period"], "updated_at": payload["updated_at"],
            "strategies": strategies}


def build_period_payload(sources, period, moon, today):
    end = today.strftime("%Y%m%d")
    strategies = []
    for view, config in PUBLIC_STRATEGIES.items():
        source = sources[view]
        brief = source["all_weather"]
        full = brief.get("history_curve") or brief.get("equity_curve", [])
        if period == "since_launch":
            start = config["launch_date"]
        else:
            start = "20200101" if period == "10y" else max(moon.period_start(period, today), "20200101")
            full = [point for point in full if str(point["date"]) >= "20200101"]
        chart, monthly, annual = moon.performance_series(full, start, end)
        strategies.append(dict(
            view=view, title=config["title"], start_date=chart[0]["date"] if chart else None,
            end_date=chart[-1]["date"] if chart else None,
            equity_curve=chart, monthly_returns=monthly, annual_returns=annual))
    return dict(period=period, updated_at=sources[next(iter(PUBLIC_STRATEGIES))]["updated_at"],
                strategies=strategies)


async def build_snapshot(dashboard, moon):
    redis = await dashboard.get_redis()
    try:
        credential = await redis.get(dashboard.AUTH_TOKEN_KEY)
        if not credential:
            raise RuntimeError("Dashboard data source is unavailable")
        sources = {}
        for view in PUBLIC_STRATEGIES:
            try:
                source = await dashboard.get_all_dashboards(
                    token=credential, view=view,
                    period_years=dashboard.AllWeatherPeriodYears.RECENT_10)
            except Exception:
                raise RuntimeError(f"Public strategy data export failed: {view}") from None
            if source.get("error"):
                raise RuntimeError(f"Public strategy data export failed: {view}")
            if source.get("view") != view or "all_weather" not in source:
                raise ValueError(f"Unexpected public strategy source: {view}")
            sources[view] = source
        today = datetime.datetime.now(BEIJING).date()
        periods = {}
        for period in PERIODS:
            payload = build_period_payload(sources, period, moon, today)
            periods[period] = public_payload(payload, dashboard.build_all_weather_risk_metrics)
        return {"schema_version": 1,
                "generated_at": datetime.datetime.now(BEIJING).isoformat(timespec="seconds"),
                "periods": periods}
    finally:
        await redis.aclose()
        await dashboard.pool.disconnect()


def write_snapshot(snapshot, output_dir):
    content = json.dumps(snapshot, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / "moon.json"
    temporary = output_dir / "moon.json.tmp"
    temporary.write_text(content + "\n", encoding="utf-8")
    temporary.replace(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dashboard-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.dashboard_dir.resolve()))
    dashboard = importlib.import_module("dashboard_server")
    moon = importlib.import_module("moon_dashboard")
    snapshot = asyncio.run(build_snapshot(dashboard, moon))
    output = write_snapshot(snapshot, args.output_dir)
    print(f"Exported {len(PERIODS)} periods, {len(PUBLIC_STRATEGIES)} strategies; {output.stat().st_size} bytes")


if __name__ == "__main__":
    main()
