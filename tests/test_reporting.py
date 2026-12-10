"""Tests for Rich terminal reporting and Markdown/JSON output formatting."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from rich.console import Console

from octopus_tracker.models import TariffAgreement
from octopus_tracker.reporting import (
    print_electricity_report,
    print_gas_report,
    write_markdown_report,
)
from octopus_tracker.simulator import (
    BreakEvenMetric,
    ElectricityMonthlyUsage,
    ElectricitySummaryReport,
    ForwardScenarioRow,
    GasAnalysisReport,
    MonthlyCostRow,
    TariffReplayResult,
)


def _sample_reports() -> tuple[GasAnalysisReport, ElectricitySummaryReport]:
    t0 = datetime(2025, 12, 10, tzinfo=UTC)
    t1 = datetime(2026, 12, 10, tzinfo=UTC)

    replay = TariffReplayResult(
        label="Actual Paid (Your Agreements)",
        tariff_code="G-1R-SILVER-25-09-02-J",
        period_start=t0,
        period_end=t1,
        total_kwh=15000.0,
        unit_cost_gbp=1000.0,
        standing_cost_gbp=119.0,
        total_cost_gbp=1119.0,
        weighted_unit_rate_p=6.67,
        mean_unit_rate_p=6.80,
        mean_standing_charge_p=32.64,
        days_covered=365,
        missing_rate_intervals=0,
        monthly=[
            MonthlyCostRow(
                month="2026-01",
                kwh=3000.0,
                unit_cost_gbp=210.0,
                standing_cost_gbp=10.12,
                total_cost_gbp=220.12,
                weighted_unit_p=7.0,
                days_covered=31,
            )
        ],
    )
    gas_report = GasAnalysisReport(
        period_start=t0,
        period_end=t1,
        window_days=365,
        detected_raw_unit="kwh",
        calorific_value=39.5,
        raw_total=15000.0,
        total_kwh=15000.0,
        interval_count=17520,
        expected_intervals=17520,
        current_agreement=TariffAgreement(
            tariff_code="G-1R-SILVER-25-09-02-J",
            valid_from=t0,
            valid_to=None,
        ),
        recent_30d_tracker_avg_p=9.80,
        recent_90d_tracker_avg_p=9.50,
        latest_tracker_unit_p=8.88,
        latest_tracker_sc_p=32.64,
        days_tracker_exceeded_flexible=200,
        total_compared_days=365,
        historical_replays=[replay],
        forward_scenarios=[
            ForwardScenarioRow(
                name="Tracker Eases",
                category="tracker",
                tariff_code="G-1R-SILVER-25-09-02-J",
                assumed_weighted_unit_p=8.0,
                standing_charge_p_day=32.64,
                unit_cost_gbp=1200.0,
                standing_cost_gbp=119.14,
                total_cost_gbp=1319.14,
                exit_fee_gbp=0.0,
                delta_vs_best_fixed_gbp=-180.86,
                notes="Lower wholesale",
            ),
            ForwardScenarioRow(
                name="Octopus 12M Fixed",
                category="fixed",
                tariff_code="G-1R-OE-FIX-12M-26-12-10-J",
                assumed_weighted_unit_p=9.31,
                standing_charge_p_day=28.30,
                unit_cost_gbp=1396.70,
                standing_cost_gbp=103.30,
                total_cost_gbp=1500.0,
                exit_fee_gbp=50.0,
                delta_vs_best_fixed_gbp=0.0,
                notes="Locked 12m",
            ),
            ForwardScenarioRow(
                name="Tracker Spike",
                category="tracker",
                tariff_code="G-1R-SILVER-25-09-02-J",
                assumed_weighted_unit_p=11.0,
                standing_charge_p_day=32.64,
                unit_cost_gbp=1650.0,
                standing_cost_gbp=119.14,
                total_cost_gbp=1769.14,
                exit_fee_gbp=0.0,
                delta_vs_best_fixed_gbp=269.14,
                notes="Winter spike",
            ),
        ],
        breakevens=[
            BreakEvenMetric(
                benchmark_name="Octopus 12M Fixed",
                benchmark_tariff_code="G-1R-OE-FIX-12M-26-12-10-J",
                benchmark_annual_cost_gbp=1500.0,
                tracker_standing_charge_p_day=32.64,
                breakeven_tracker_unit_p=9.21,
                recent_30d_tracker_unit_p=9.80,
                headroom_p=-0.59,
            ),
            BreakEvenMetric(
                benchmark_name="Flexible High",
                benchmark_tariff_code="G-1R-VAR-22-11-01-J",
                benchmark_annual_cost_gbp=1700.0,
                tracker_standing_charge_p_day=32.64,
                breakeven_tracker_unit_p=10.54,
                recent_30d_tracker_unit_p=9.80,
                headroom_p=0.74,
            ),
            BreakEvenMetric(
                benchmark_name="Flexible Very High",
                benchmark_tariff_code="G-1R-VAR-22-11-01-J",
                benchmark_annual_cost_gbp=1900.0,
                tracker_standing_charge_p_day=32.64,
                breakeven_tracker_unit_p=11.87,
                recent_30d_tracker_unit_p=9.80,
                headroom_p=2.07,
            ),
        ],
        cap_increase_pct=20.0,
        recommendation_summary="Lock in a Fixed gas tariff.",
    )

    elec_report = ElectricitySummaryReport(
        period_start=t0,
        period_end=t1,
        total_kwh=10000.0,
        offpeak_kwh=4500.0,
        daytime_kwh=5500.0,
        offpeak_share_pct=45.0,
        current_agreement=TariffAgreement(
            tariff_code="E-1R-IOG-SMB-FIX-OEV-12M-26-03-23-J",
            valid_from=t0,
            valid_to=datetime(2027, 4, 6, tzinfo=UTC),
        ),
        monthly_usage=[
            ElectricityMonthlyUsage(
                month="2026-01",
                total_kwh=1200.0,
                offpeak_kwh=600.0,
                daytime_kwh=600.0,
                offpeak_share_pct=50.0,
            )
        ],
        static_replays=[replay],
        caveat="Dynamic IOG slots not in REST API.",
    )
    return gas_report, elec_report


def test_print_reports_to_console_and_markdown_without_elec(tmp_path: Path) -> None:
    gas_report, elec_report = _sample_reports()
    console = Console(record=True, width=120)

    print_gas_report(console, gas_report)
    print_electricity_report(console, elec_report)
    output = console.export_text()

    assert "Gas Usage & Current Tracker Snapshot" in output
    assert "reported directly in kWh" in output
    assert "Octopus 12M Fixed" in output
    assert "Electricity Overview" in output

    md_path = write_markdown_report(gas_report, None, [], tmp_path / "gas_only.md")
    text = md_path.read_text(encoding="utf-8")
    assert "Gas Decision Summary" in text
    assert "Electricity Overview" not in text
    assert "Generated Charts" not in text
