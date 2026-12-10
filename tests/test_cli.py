"""Tests for the Typer CLI commands (sync, status, analyze)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from octopus_tracker.cache import LocalCache
from octopus_tracker.cli import app
from octopus_tracker.models import (
    Account,
    ConsumptionInterval,
    ElectricityMeter,
    ElectricityMeterPoint,
    GasMeter,
    GasMeterPoint,
    Property,
    SyncMetadata,
    TariffAgreement,
    TariffRate,
    TariffSeries,
)
from octopus_tracker.sync import SyncReport

runner = CliRunner()


def _seed_cache(data_dir: Path) -> None:
    cache = LocalCache(data_dir=data_dir)
    start = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
    end = start + timedelta(days=40)

    account = Account(
        number="A-CLI0001",
        properties=[
            Property(
                id=1,
                moved_in_at=datetime(2022, 1, 1, tzinfo=UTC),
                gas_meter_points=[
                    GasMeterPoint(
                        mprn="111",
                        consumption_standard=14000,
                        meters=[GasMeter(serial_number="G4K1")],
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
                        mpan="222",
                        is_export=False,
                        consumption_standard=10000,
                        meters=[ElectricityMeter(serial_number="E6S1")],
                        agreements=[
                            TariffAgreement(
                                tariff_code="E-1R-VAR-22-11-01-J",
                                valid_from=start,
                                valid_to=None,
                            )
                        ],
                    ),
                    ElectricityMeterPoint(mpan="223", is_export=True),
                ],
            )
        ],
    )
    cache.save_account(account)

    gas_ivs = [
        ConsumptionInterval(
            consumption=0.1,
            interval_start=start + timedelta(minutes=30 * i),
            interval_end=start + timedelta(minutes=30 * (i + 1)),
        )
        for i in range(40 * 48)
    ]
    elec_ivs = [
        ConsumptionInterval(
            consumption=0.5,
            interval_start=start + timedelta(minutes=30 * i),
            interval_end=start + timedelta(minutes=30 * (i + 1)),
        )
        for i in range(40 * 48)
    ]
    cache.save_consumption("gas", "111", "G4K1", gas_ivs)
    cache.save_consumption("electricity", "222", "E6S1", elec_ivs)

    cache.save_tariff(
        TariffSeries(
            tariff_code="G-1R-SILVER-25-09-02-J",
            product_code="SILVER-25-09-02",
            fuel="gas",
            display_name="Octopus Tracker",
            is_variable=True,
            is_tracker=True,
            unit_rates=[
                TariffRate(value_exc_vat=9.0, value_inc_vat=9.5, valid_from=start, valid_to=None)
            ],
            standing_charges=[
                TariffRate(
                    value_exc_vat=31.08,
                    value_inc_vat=32.64,
                    valid_from=start,
                    valid_to=None,
                )
            ],
        )
    )
    cache.save_tariff(
        TariffSeries(
            tariff_code="G-1R-VAR-22-11-01-J",
            product_code="VAR-22-11-01",
            fuel="gas",
            display_name="Flexible Octopus",
            is_variable=True,
            unit_rates=[
                TariffRate(value_exc_vat=7.67, value_inc_vat=8.05, valid_from=start, valid_to=None)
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
    )
    cache.save_tariff(
        TariffSeries(
            tariff_code="G-1R-OE-FIX-12M-26-12-10-J",
            product_code="OE-FIX-12M-26-12-10",
            fuel="gas",
            display_name="Octopus 12M Fixed",
            term=12,
            exit_fee_inc_vat_pence=5000.0,
            unit_rates=[
                TariffRate(value_exc_vat=9.09, value_inc_vat=9.54, valid_from=start, valid_to=None)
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
    )
    cache.save_tariff(
        TariffSeries(
            tariff_code="E-1R-VAR-22-11-01-J",
            product_code="VAR-22-11-01",
            fuel="electricity",
            display_name="Flexible Octopus",
            is_variable=True,
            unit_rates=[
                TariffRate(value_exc_vat=25.6, value_inc_vat=26.88, valid_from=start, valid_to=None)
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
    )
    cache.save_sync_meta(
        SyncMetadata(
            synced_at=end,
            period_from=start,
            period_to=end,
            gsp_region="J",
            cached_tariffs=["G-1R-SILVER-25-09-02-J", "G-1R-VAR-22-11-01-J"],
        )
    )


def test_status_empty_cache_exits_nonzero(tmp_path: Path) -> None:
    result = runner.invoke(app, ["status", "--data-dir", str(tmp_path)])
    assert result.exit_code == 1
    assert "No cached data yet" in result.stdout


def test_status_and_analyze_commands(tmp_path: Path) -> None:
    _seed_cache(tmp_path)

    status_res = runner.invoke(app, ["status", "--data-dir", str(tmp_path)])
    assert status_res.exit_code == 0
    assert "GSP Region J" in status_res.stdout
    assert "G-1R-SILVER-25-09-02-J" in status_res.stdout

    analyze_res = runner.invoke(
        app,
        ["analyze", "--window-days", "40", "--no-charts", "--data-dir", str(tmp_path)],
    )
    assert analyze_res.exit_code == 0
    assert "Saved Markdown report" in analyze_res.stdout
    assert (tmp_path / "reports" / "analysis_report.md").exists()
    assert (tmp_path / "reports" / "analysis_summary.json").exists()

    analyze_charts = runner.invoke(
        app,
        ["analyze", "--window-days", "40", "--charts", "--data-dir", str(tmp_path)],
    )
    assert analyze_charts.exit_code == 0
    assert (tmp_path / "reports" / "gas_rates_history.png").exists()


def test_sync_command_invokes_sync_all(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OCTOPUS_API_KEY", "sk_cli_test")
    monkeypatch.setenv("OCTOPUS_ACCOUNT_NUMBER", "A-CLI0001")

    def _fake_sync_all(client: object, cache: LocalCache, *, days: int = 400) -> SyncReport:
        now = datetime(2026, 12, 10, tzinfo=UTC)
        return SyncReport(
            gsp_region="J",
            period_from=now - timedelta(days=days),
            period_to=now,
            gas_intervals=100,
            electricity_intervals=200,
            gas_tariffs_cached=["G-1R-SILVER-25-09-02-J"],
            electricity_tariffs_cached=["E-1R-VAR-22-11-01-J"],
            warnings=["Minor warning"],
        )

    monkeypatch.setattr("octopus_tracker.cli.sync_all", _fake_sync_all)

    result = runner.invoke(app, ["sync", "--days", "60", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0
    assert "Sync complete" in result.stdout
    assert "Minor warning" in result.stdout
