"""Tests for tariff replay, forward gas scenarios, break-even math, and chart generation."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from octopus_tracker.charts import generate_all_charts, plot_gas_monthly_costs
from octopus_tracker.models import (
    Account,
    ConsumptionInterval,
    ElectricityMeter,
    ElectricityMeterPoint,
    GasMeter,
    GasMeterPoint,
    Property,
    TariffAgreement,
    TariffRate,
    TariffSeries,
)
from octopus_tracker.reporting import write_json_summary, write_markdown_report
from octopus_tracker.simulator import (
    BreakEvenMetric,
    _build_gas_recommendation,
    analyze_gas,
    replay_stitched_agreements,
    replay_tariff,
    slice_trailing_window,
    summarize_electricity,
)


def _synthetic_fixture() -> tuple[
    Account,
    list[ConsumptionInterval],
    list[TariffSeries],
    list[ConsumptionInterval],
    list[TariffSeries],
]:
    start = datetime(2025, 12, 10, 0, 0, tzinfo=UTC)
    gas_intervals: list[ConsumptionInterval] = []
    elec_intervals: list[ConsumptionInterval] = []
    tracker_rates: list[TariffRate] = []

    for day in range(365):
        day_start = start + timedelta(days=day)
        day_end = day_start + timedelta(days=1)
        is_winter = day_start.month in {10, 11, 12, 1, 2, 3}
        gas_per_hh_m3 = 0.12 if is_winter else 0.02

        unit_p = 9.80 if day >= 335 else (6.50 if is_winter else 6.00)
        tracker_rates.append(
            TariffRate(
                value_exc_vat=unit_p / 1.05,
                value_inc_vat=unit_p,
                valid_from=day_start,
                valid_to=day_end,
            )
        )

        for hh in range(48):
            iv_start = day_start + timedelta(minutes=30 * hh)
            iv_end = iv_start + timedelta(minutes=30)
            gas_intervals.append(
                ConsumptionInterval(
                    consumption=gas_per_hh_m3,
                    interval_start=iv_start,
                    interval_end=iv_end,
                )
            )
            is_offpeak = (iv_start.hour == 23 and iv_start.minute >= 30) or (
                iv_start.hour < 5 or (iv_start.hour == 5 and iv_start.minute < 30)
            )
            elec_intervals.append(
                ConsumptionInterval(
                    consumption=1.0 if is_offpeak else 0.4,
                    interval_start=iv_start,
                    interval_end=iv_end,
                )
            )

    tracker = TariffSeries(
        tariff_code="G-1R-SILVER-25-09-02-J",
        product_code="SILVER-25-09-02",
        fuel="gas",
        display_name="Octopus Tracker",
        is_variable=True,
        is_tracker=True,
        term=12,
        exit_fee_inc_vat_pence=0.0,
        unit_rates=tracker_rates,
        standing_charges=[
            TariffRate(
                value_exc_vat=31.08,
                value_inc_vat=32.64,
                valid_from=start,
                valid_to=None,
            )
        ],
    )
    flexible = TariffSeries(
        tariff_code="G-1R-VAR-22-11-01-J",
        product_code="VAR-22-11-01",
        fuel="gas",
        display_name="Flexible Octopus",
        is_variable=True,
        is_tracker=False,
        unit_rates=[
            TariffRate(
                value_exc_vat=7.67,
                value_inc_vat=8.05,
                valid_from=start,
                valid_to=None,
            )
        ],
        standing_charges=[
            TariffRate(
                value_exc_vat=26.95,
                value_inc_vat=28.30,
                valid_from=start,
                valid_to=None,
            )
        ],
    )
    fixed_12m = TariffSeries(
        tariff_code="G-1R-OE-FIX-12M-26-12-10-J",
        product_code="OE-FIX-12M-26-12-10",
        fuel="gas",
        display_name="Octopus 12M Fixed",
        is_variable=False,
        is_tracker=False,
        term=12,
        exit_fee_inc_vat_pence=5000.0,
        unit_rates=[
            TariffRate(
                value_exc_vat=9.09,
                value_inc_vat=9.54,
                valid_from=start,
                valid_to=None,
            )
        ],
        standing_charges=[
            TariffRate(
                value_exc_vat=26.95,
                value_inc_vat=28.30,
                valid_from=start,
                valid_to=None,
            )
        ],
    )

    elec_flex = TariffSeries(
        tariff_code="E-1R-VAR-22-11-01-J",
        product_code="VAR-22-11-01",
        fuel="electricity",
        display_name="Flexible Octopus",
        is_variable=True,
        unit_rates=[
            TariffRate(
                value_exc_vat=25.6,
                value_inc_vat=26.88,
                valid_from=start,
                valid_to=None,
            )
        ],
        standing_charges=[
            TariffRate(
                value_exc_vat=48.62,
                value_inc_vat=51.05,
                valid_from=start,
                valid_to=None,
            )
        ],
    )
    elec_empty = TariffSeries(
        tariff_code="E-1R-IOG-SMB-FIX-OEV-12M-26-03-23-J",
        product_code="IOG-SMB-FIX-OEV-12M-26-03-23",
        fuel="electricity",
        display_name="IOG SMB",
        unit_rates=[],
        standing_charges=[],
    )

    account = Account(
        number="A-TEST0001",
        properties=[
            Property(
                id=1,
                moved_in_at=datetime(2022, 1, 1, tzinfo=UTC),
                gas_meter_points=[
                    GasMeterPoint(
                        mprn="111111",
                        consumption_standard=14000,
                        meters=[GasMeter(serial_number="G4K123")],
                        agreements=[
                            TariffAgreement(
                                tariff_code="G-1R-SILVER-25-09-02-J",
                                valid_from=start,
                                valid_to=datetime(2027, 2, 15, tzinfo=UTC),
                            )
                        ],
                    )
                ],
                electricity_meter_points=[
                    ElectricityMeterPoint(
                        mpan="222222",
                        consumption_standard=10000,
                        meters=[ElectricityMeter(serial_number="E6S123")],
                        agreements=[
                            TariffAgreement(
                                tariff_code="E-1R-IOG-SMB-FIX-OEV-12M-26-03-23-J",
                                valid_from=start,
                                valid_to=datetime(2027, 4, 6, tzinfo=UTC),
                            )
                        ],
                    )
                ],
            )
        ],
    )

    return (
        account,
        gas_intervals,
        [tracker, flexible, fixed_12m],
        elec_intervals,
        [elec_flex, elec_empty],
    )


def test_replay_tariff_exact_cost_and_edge_cases() -> None:
    assert slice_trailing_window([]) == []

    start = datetime(2026, 1, 1, tzinfo=UTC)
    intervals = [
        ConsumptionInterval(
            consumption=2.0,
            interval_start=start + timedelta(minutes=30 * i),
            interval_end=start + timedelta(minutes=30 * (i + 1)),
        )
        for i in range(48)
    ]
    tariff = TariffSeries(
        tariff_code="G-1R-OE-FIX-12M-26-12-10-J",
        product_code="OE-FIX-12M-26-12-10",
        fuel="gas",
        display_name="Fixed",
        unit_rates=[
            TariffRate(value_exc_vat=9.52, value_inc_vat=10.0, valid_from=start, valid_to=None)
        ],
        standing_charges=[
            TariffRate(value_exc_vat=28.57, value_inc_vat=30.0, valid_from=start, valid_to=None)
        ],
    )
    result = replay_tariff(intervals, tariff)
    assert result.total_kwh == pytest.approx(96.0)
    assert result.unit_cost_gbp == pytest.approx(9.60)
    assert result.standing_cost_gbp == pytest.approx(0.30)
    assert result.total_cost_gbp == pytest.approx(9.90)

    # Empty intervals raise ValueError
    with pytest.raises(ValueError, match="empty consumption"):
        replay_tariff([], tariff)
    with pytest.raises(ValueError, match="empty consumption"):
        replay_stitched_agreements([], [], {})

    # Missing rates are counted cleanly when fallback is disabled, and covered when enabled
    future_tariff = tariff.model_copy(
        update={
            "unit_rates": [
                TariffRate(
                    value_exc_vat=9.52,
                    value_inc_vat=10.0,
                    valid_from=start + timedelta(days=5),
                    valid_to=None,
                )
            ],
            "standing_charges": [],
        }
    )
    missing = replay_tariff(intervals, future_tariff, allow_fallback_edge_rate=False)
    assert missing.missing_rate_intervals == 48
    assert missing.standing_cost_gbp == 0.0

    fallback = replay_tariff(intervals, future_tariff, allow_fallback_edge_rate=True)
    assert fallback.missing_rate_intervals == 0
    assert fallback.unit_cost_gbp == pytest.approx(9.60)

    # Stitched agreements with missing tariff / missing rate window
    stitched_missing = replay_stitched_agreements(
        intervals,
        [TariffAgreement(tariff_code="UNKNOWN", valid_from=start, valid_to=None)],
        {"G-1R-OE-FIX-12M-26-12-10-J": future_tariff},
    )
    assert stitched_missing.missing_rate_intervals == 48

    stitched_rate_gap = replay_stitched_agreements(
        intervals,
        [
            TariffAgreement(
                tariff_code="G-1R-OE-FIX-12M-26-12-10-J",
                valid_from=start,
                valid_to=None,
            )
        ],
        {"G-1R-OE-FIX-12M-26-12-10-J": future_tariff},
    )
    assert stitched_rate_gap.missing_rate_intervals == 48


def test_analyze_gas_breakeven_reports_and_recommendations(tmp_path: Path) -> None:
    account, gas_ivs, gas_tariffs, elec_ivs, elec_tariffs = _synthetic_fixture()

    gas_report = analyze_gas(account, gas_ivs, gas_tariffs, window_days=365, cap_increase_pct=20.0)
    assert gas_report.detected_raw_unit == "m3"
    assert gas_report.recent_30d_tracker_avg_p == pytest.approx(9.80, abs=0.02)

    fixed_be = next(b for b in gas_report.breakevens if "12M Fixed" in b.benchmark_name)
    assert fixed_be.breakeven_tracker_unit_p < 9.54
    assert fixed_be.headroom_p < 0.0

    elec_report = summarize_electricity(account, elec_ivs, elec_tariffs, window_days=365)
    assert elec_report.offpeak_share_pct > 40.0
    assert "dynamic daytime" in elec_report.caveat.lower()

    charts = generate_all_charts(gas_report, gas_tariffs, elec_report, tmp_path / "reports")
    assert len(charts) == 4
    for path in charts:
        assert path.exists()
        assert path.stat().st_size > 1000

    md = write_markdown_report(gas_report, elec_report, charts, tmp_path / "reports" / "report.md")
    js = write_json_summary(gas_report, elec_report, tmp_path / "reports" / "summary.json")
    assert md.exists()
    assert "Monthly Historical Breakdown" in md.read_text(encoding="utf-8")
    assert js.exists()

    # Recommendation branches: no fixed, tight margin, and stay on tracker
    assert "No live Fixed" in _build_gas_recommendation(
        breakevens=[],
        recent_30d_p=8.0,
        latest_tracker_unit_p=8.0,
        current_agreement=None,
        cap_increase_pct=20.0,
    )
    tight_be = BreakEvenMetric(
        benchmark_name="Octopus 12M Fixed",
        benchmark_tariff_code="G-1R-OE-FIX-12M-26-12-10-J",
        benchmark_annual_cost_gbp=1500.0,
        tracker_standing_charge_p_day=32.64,
        breakeven_tracker_unit_p=9.2,
        recent_30d_tracker_unit_p=8.5,
        headroom_p=0.7,
    )
    assert "Tight margin" in _build_gas_recommendation(
        breakevens=[tight_be],
        recent_30d_p=8.5,
        latest_tracker_unit_p=8.4,
        current_agreement=None,
        cap_increase_pct=20.0,
    )
    wide_be = BreakEvenMetric(
        benchmark_name="Octopus 12M Fixed",
        benchmark_tariff_code="G-1R-OE-FIX-12M-26-12-10-J",
        benchmark_annual_cost_gbp=1700.0,
        tracker_standing_charge_p_day=32.64,
        breakeven_tracker_unit_p=10.5,
        recent_30d_tracker_unit_p=8.0,
        headroom_p=2.5,
    )
    assert "meaningful headroom" in _build_gas_recommendation(
        breakevens=[wide_be],
        recent_30d_p=8.0,
        latest_tracker_unit_p=7.9,
        current_agreement=None,
        cap_increase_pct=20.0,
    )


def test_analyze_errors_and_no_tracker_or_meter_cases(tmp_path: Path) -> None:
    account, gas_ivs, gas_tariffs, elec_ivs, elec_tariffs = _synthetic_fixture()

    empty_prop_account = Account(number="A-EMPTY", properties=[Property(id=1)])
    with pytest.raises(ValueError, match="No gas meter points"):
        analyze_gas(empty_prop_account, gas_ivs, gas_tariffs)
    with pytest.raises(ValueError, match="No gas consumption"):
        analyze_gas(account, [], gas_tariffs)
    with pytest.raises(ValueError, match="No import electricity meter points"):
        summarize_electricity(empty_prop_account, elec_ivs, elec_tariffs)
    with pytest.raises(ValueError, match="No electricity consumption"):
        summarize_electricity(account, [], elec_tariffs)

    # Analyze gas when no tracker or fixed tariff is cached (flexible-only)
    flex_only = [t for t in gas_tariffs if t.product_code.startswith("VAR-")]
    flex_report = analyze_gas(account, gas_ivs, flex_only, window_days=30)
    assert flex_report.latest_tracker_unit_p == 0.0
    assert flex_report.breakevens == []

    # Monthly chart raises if no historical replays exist
    empty_replay_report = replace(flex_report, historical_replays=[])
    with pytest.raises(ValueError, match="No historical replay"):
        plot_gas_monthly_costs(empty_replay_report, tmp_path / "fail.png")
