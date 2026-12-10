"""Tests for sync_all orchestration and product candidate filtering."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx

from octopus_tracker.cache import LocalCache
from octopus_tracker.models import (
    Account,
    ConsumptionInterval,
    ElectricityMeter,
    ElectricityMeterPoint,
    GasMeter,
    GasMeterPoint,
    ProductSummary,
    Property,
    TariffAgreement,
    TariffRate,
)
from octopus_tracker.sync import _extract_exit_fee_pence, _is_relevant_candidate_product, sync_all


def test_candidate_product_filter_and_exit_fee() -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    assert _extract_exit_fee_pence(None) == 0.0
    assert _extract_exit_fee_pence({"exit_fees_inc_vat": 5000}) == 5000.0
    assert _extract_exit_fee_pence({"exit_fees_inc_vat": "none"}) == 0.0

    valid = ProductSummary(
        code="OE-FIX-12M-26-12-10",
        direction="IMPORT",
        brand="OCTOPUS_ENERGY",
    )
    assert _is_relevant_candidate_product(valid, now)

    assert not _is_relevant_candidate_product(
        valid.model_copy(update={"is_business": True}),
        now,
    )
    assert not _is_relevant_candidate_product(
        valid.model_copy(update={"direction": "EXPORT"}),
        now,
    )
    assert not _is_relevant_candidate_product(
        valid.model_copy(update={"brand": "COOP_ENERGY"}),
        now,
    )
    assert not _is_relevant_candidate_product(
        valid.model_copy(update={"available_to": now - timedelta(days=1)}),
        now,
    )
    assert not _is_relevant_candidate_product(
        valid.model_copy(update={"code": "ZERO-IMPORT-60M-25-01-01"}),
        now,
    )


def test_sync_all_end_to_end_with_warnings(tmp_path: Path) -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    start = now - timedelta(days=30)

    account = Account(
        number="A-SYNC001",
        properties=[
            Property(
                id=1,
                moved_in_at=datetime(2022, 1, 1, tzinfo=UTC),
                gas_meter_points=[
                    GasMeterPoint(
                        mprn="1001",
                        meters=[GasMeter(serial_number="G4K1")],
                        agreements=[
                            TariffAgreement(
                                tariff_code="G-1R-SILVER-25-09-02-J",
                                valid_from=start,
                                valid_to=now + timedelta(days=60),
                            ),
                            TariffAgreement(
                                tariff_code="MALFORMED-GAS-CODE",
                                valid_from=start,
                                valid_to=None,
                            ),
                        ],
                    )
                ],
                electricity_meter_points=[
                    ElectricityMeterPoint(
                        mpan="2001",
                        is_export=False,
                        meters=[ElectricityMeter(serial_number="E6S1")],
                        agreements=[
                            TariffAgreement(
                                tariff_code="E-1R-VAR-22-11-01-J",
                                valid_from=start,
                                valid_to=None,
                            ),
                            TariffAgreement(
                                tariff_code="MALFORMED-ELEC-CODE",
                                valid_from=start,
                                valid_to=None,
                            ),
                        ],
                    ),
                    ElectricityMeterPoint(mpan="2002", is_export=True),
                ],
            )
        ],
    )

    mock_client = MagicMock()
    mock_client.get_account.return_value = account
    mock_client.get_gas_consumption.return_value = [
        ConsumptionInterval(
            consumption=0.25,
            interval_start=start,
            interval_end=start + timedelta(minutes=30),
        )
    ]
    mock_client.get_electricity_consumption.return_value = [
        ConsumptionInterval(
            consumption=0.75,
            interval_start=start,
            interval_end=start + timedelta(minutes=30),
        )
    ]

    active_products = [
        ProductSummary(
            code="OE-FIX-12M-26-12-10",
            display_name="Octopus 12M Fixed",
            brand="OCTOPUS_ENERGY",
            term=12,
        ),
        ProductSummary(
            code="BROKEN-PROD-1",
            display_name="Broken Product",
            brand="OCTOPUS_ENERGY",
        ),
        ProductSummary(
            code="OUTGOING-VAR-24-10-26",
            display_name="Outgoing",
            direction="EXPORT",
            brand="OCTOPUS_ENERGY",
        ),
    ]
    tracker_products = [
        ProductSummary(
            code="SILVER-25-09-02",
            display_name="Octopus Tracker",
            brand="OCTOPUS_ENERGY",
            is_tracker=True,
            is_variable=True,
            term=12,
            available_from=datetime(2025, 9, 2, tzinfo=UTC),
        )
    ]

    def _list_products(**kwargs: Any) -> list[ProductSummary]:
        if kwargs.get("is_tracker") is True:
            return tracker_products
        return active_products

    mock_client.list_products.side_effect = _list_products

    details: dict[str, dict[str, Any]] = {
        "OE-FIX-12M-26-12-10": {
            "code": "OE-FIX-12M-26-12-10",
            "display_name": "Octopus 12M Fixed",
            "full_name": "Octopus 12M Fixed",
            "is_variable": False,
            "is_tracker": False,
            "term": 12,
            "single_register_gas_tariffs": {
                "_J": {
                    "direct_debit_monthly": {
                        "code": "G-1R-OE-FIX-12M-26-12-10-J",
                        "exit_fees_inc_vat": 5000,
                    }
                }
            },
            "single_register_electricity_tariffs": {
                "_J": {
                    "direct_debit_monthly": {
                        "code": "E-1R-OE-FIX-12M-26-12-10-J",
                        "exit_fees_inc_vat": 5000,
                    }
                }
            },
        },
        "SILVER-25-09-02": {
            "code": "SILVER-25-09-02",
            "display_name": "Octopus Tracker",
            "is_variable": True,
            "is_tracker": True,
            "term": 12,
            "single_register_gas_tariffs": {
                "_J": {"direct_debit_monthly": {"code": "G-1R-SILVER-25-09-02-J"}}
            },
        },
        "VAR-22-11-01": {
            "code": "VAR-22-11-01",
            "display_name": "Flexible Octopus",
            "is_variable": True,
            "is_tracker": False,
            "single_register_electricity_tariffs": {
                "_J": {"direct_debit_monthly": {"code": "E-1R-VAR-22-11-01-J"}}
            },
        },
    }

    def _get_detail(code: str) -> dict[str, Any]:
        if code == "BROKEN-PROD-1":
            raise httpx.HTTPError("detail failure")
        return details[code]

    mock_client.get_product_detail.side_effect = _get_detail

    def _get_rates(
        *,
        product_code: str,
        tariff_code: str,
        fuel: str,
        period_from: datetime,
        period_to: datetime,
    ) -> tuple[list[TariffRate], list[TariffRate]]:
        if tariff_code == "E-1R-OE-FIX-12M-26-12-10-J":
            raise httpx.HTTPError("rates failure")
        return (
            [TariffRate(value_exc_vat=8.0, value_inc_vat=8.4, valid_from=start, valid_to=None)],
            [TariffRate(value_exc_vat=27.0, value_inc_vat=28.3, valid_from=start, valid_to=None)],
        )

    mock_client.get_tariff_rates.side_effect = _get_rates

    cache = LocalCache(data_dir=tmp_path)
    report = sync_all(mock_client, cache, days=30, now=now)

    assert report.gsp_region == "J"
    assert report.gas_intervals == 1
    assert report.electricity_intervals == 1
    assert "G-1R-OE-FIX-12M-26-12-10-J" in report.gas_tariffs_cached
    assert "G-1R-SILVER-25-09-02-J" in report.gas_tariffs_cached
    assert "E-1R-VAR-22-11-01-J" in report.electricity_tariffs_cached
    # Malformed gas, malformed elec, broken detail, and failed elec rates -> 4 warnings
    assert len(report.warnings) == 4

    meta = cache.load_sync_meta()
    assert meta is not None
    assert meta.gsp_region == "J"
    saved_fix = cache.load_tariff("gas", "G-1R-OE-FIX-12M-26-12-10-J")
    assert saved_fix is not None
    assert saved_fix.exit_fee_inc_vat_pence == 5000.0
