"""Tests for tariff code parsing, rate filtering, regional metadata, and gas unit normalization."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from octopus_tracker.models import (
    ConsumptionInterval,
    ElectricityMeterPoint,
    GasMeterPoint,
    Property,
    TariffAgreement,
    TariffRate,
)
from octopus_tracker.tariffs import (
    detect_gas_unit,
    extract_regional_electricity_tariff_meta,
    extract_regional_gas_tariff_meta,
    filter_direct_debit_rates,
    infer_gsp_region,
    m3_to_kwh,
    normalize_gas_intervals_to_kwh,
    parse_tariff_code,
    rate_active_at,
    select_active_property,
)


def test_parse_tariff_code_gas_and_electricity() -> None:
    gas = parse_tariff_code("G-1R-SILVER-25-09-02-J")
    assert gas.fuel == "gas"
    assert gas.register == "1R"
    assert gas.product_code == "SILVER-25-09-02"
    assert gas.region == "J"

    elec = parse_tariff_code("E-1R-IOG-SMB-FIX-OEV-12M-26-03-23-C")
    assert elec.fuel == "electricity"
    assert elec.product_code == "IOG-SMB-FIX-OEV-12M-26-03-23"
    assert elec.region == "C"

    with pytest.raises(ValueError, match="Unrecognized"):
        parse_tariff_code("INVALID-CODE")


def test_select_active_property_and_infer_region() -> None:
    with pytest.raises(ValueError, match="no properties"):
        select_active_property([])

    old_prop = Property(
        id=1,
        moved_in_at=datetime(2020, 1, 1, tzinfo=UTC),
        moved_out_at=datetime(2022, 1, 1, tzinfo=UTC),
    )
    active_prop = Property(
        id=2,
        moved_in_at=datetime(2022, 1, 2, tzinfo=UTC),
        moved_out_at=None,
        gas_meter_points=[
            GasMeterPoint(
                mprn="111",
                agreements=[
                    TariffAgreement(
                        tariff_code="NOT-A-VALID-CODE",
                        valid_from=datetime(2026, 5, 1, tzinfo=UTC),
                    ),
                    TariffAgreement(
                        tariff_code="G-1R-SILVER-25-09-02-J",
                        valid_from=datetime(2026, 2, 1, tzinfo=UTC),
                    ),
                ],
            )
        ],
    )
    assert select_active_property([old_prop, active_prop]).id == 2
    assert select_active_property([old_prop]).id == 1
    assert infer_gsp_region(active_prop) == "J"

    elec_only_prop = Property(
        id=3,
        electricity_meter_points=[
            ElectricityMeterPoint(
                mpan="222",
                is_export=False,
                agreements=[
                    TariffAgreement(
                        tariff_code="E-1R-VAR-22-11-01-C",
                        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                ],
            )
        ],
    )
    assert infer_gsp_region(elec_only_prop) == "C"

    with pytest.raises(ValueError, match="Unable to infer GSP region"):
        infer_gsp_region(Property(id=4))


def test_filter_direct_debit_rates_all_branches() -> None:
    assert filter_direct_debit_rates([]) == []

    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    t1 = datetime(2026, 4, 1, tzinfo=UTC)
    t2 = datetime(2026, 7, 1, tzinfo=UTC)

    dd = TariffRate(
        value_exc_vat=5.5,
        value_inc_vat=5.775,
        valid_from=t0,
        valid_to=t1,
        payment_method="DIRECT_DEBIT",
    )
    non_dd = TariffRate(
        value_exc_vat=6.0,
        value_inc_vat=6.3,
        valid_from=t0,
        valid_to=t1,
        payment_method="NON_DIRECT_DEBIT",
    )
    unscoped_overlap = TariffRate(
        value_exc_vat=5.6,
        value_inc_vat=5.88,
        valid_from=t0,
        valid_to=t1,
        payment_method=None,
    )
    unscoped_other = TariffRate(
        value_exc_vat=6.2,
        value_inc_vat=6.51,
        valid_from=t1,
        valid_to=t2,
        payment_method=None,
    )

    # DD vs non-DD
    assert filter_direct_debit_rates([non_dd, dd]) == [dd]
    # Unscoped only (e.g. Tracker)
    assert filter_direct_debit_rates([unscoped_other, unscoped_overlap]) == [
        unscoped_overlap,
        unscoped_other,
    ]
    # Mixed DD + unscoped: DD wins on overlapping valid_from, unscoped kept for non-overlapping
    assert filter_direct_debit_rates([dd, unscoped_overlap, unscoped_other]) == [
        dd,
        unscoped_other,
    ]
    # Non-DD only fallback
    assert filter_direct_debit_rates([non_dd]) == [non_dd]


def test_m3_to_kwh_and_auto_detection() -> None:
    assert m3_to_kwh(1.0, calorific_value=39.5) == pytest.approx(11.220633, rel=1e-4)
    assert detect_gas_unit([]) == "m3"

    start = datetime(2026, 1, 1, tzinfo=UTC)
    zero_intervals = [
        ConsumptionInterval(
            consumption=0.0,
            interval_start=start,
            interval_end=start + timedelta(minutes=30),
        )
    ]
    assert detect_gas_unit(zero_intervals) == "m3"

    # 30 days of ~4 m3/day => ~120 m3 (~1,460 m3/yr) vs std 14,000 kWh => m3
    m3_intervals = [
        ConsumptionInterval(
            consumption=0.0833,
            interval_start=start + timedelta(minutes=30 * i),
            interval_end=start + timedelta(minutes=30 * (i + 1)),
        )
        for i in range(30 * 48)
    ]
    assert detect_gas_unit(m3_intervals, consumption_standard_kwh=14000) == "m3"
    # Without consumption_standard, falls back to annualized/max heuristic -> m3
    assert detect_gas_unit(m3_intervals) == "m3"

    converted, unit = normalize_gas_intervals_to_kwh(
        m3_intervals,
        unit_mode="auto",
        consumption_standard_kwh=14000,
    )
    assert unit == "m3"
    assert sum(i.consumption for i in converted) == pytest.approx(
        m3_to_kwh(sum(i.consumption for i in m3_intervals))
    )

    # Explicit kwh override skips conversion
    unchanged, forced_unit = normalize_gas_intervals_to_kwh(m3_intervals, unit_mode="kwh")
    assert forced_unit == "kwh"
    assert unchanged[0].consumption == pytest.approx(0.0833)

    # High-peak spike without consumption_standard, using SMETS2 serial prefix -> m3
    spiky_m3 = [
        ConsumptionInterval(
            consumption=7.0 if i == 0 else 0.15,
            interval_start=start + timedelta(minutes=30 * i),
            interval_end=start + timedelta(minutes=30 * (i + 1)),
        )
        for i in range(30 * 48)
    ]
    assert detect_gas_unit(spiky_m3, meter_serial="G4K12345") == "m3"
    assert detect_gas_unit(spiky_m3, meter_serial="L1000000") == "kwh"

    # 30 days of ~40 kWh/day => ~14,600 kWh/yr vs std 14,000 kWh => kwh
    kwh_intervals = [
        ConsumptionInterval(
            consumption=0.85,
            interval_start=start + timedelta(minutes=30 * i),
            interval_end=start + timedelta(minutes=30 * (i + 1)),
        )
        for i in range(30 * 48)
    ]
    assert detect_gas_unit(kwh_intervals, consumption_standard_kwh=14000) == "kwh"


def test_extract_regional_tariff_meta() -> None:
    detail = {
        "single_register_gas_tariffs": {
            "_J": {"direct_debit_monthly": {"code": "G-1R-FIX-J"}},
            "_A": {"varying": {"code": "G-1R-VAR-A"}},
            "_B": {"other_payment": {"code": "G-1R-OTH-B"}},
            "_C": "not-a-dict",
        },
        "single_register_electricity_tariffs": {
            "_J": {"direct_debit_monthly": {"code": "E-1R-FIX-J"}},
            "_B": {"custom_payment": {"code": "E-1R-OTH-B"}},
        },
    }
    assert extract_regional_gas_tariff_meta(detail, "J") == {"code": "G-1R-FIX-J"}
    assert extract_regional_gas_tariff_meta(detail, "A") == {"code": "G-1R-VAR-A"}
    assert extract_regional_gas_tariff_meta(detail, "B") == {"code": "G-1R-OTH-B"}
    assert extract_regional_gas_tariff_meta(detail, "C") is None
    assert extract_regional_gas_tariff_meta(detail, "P") is None

    assert extract_regional_electricity_tariff_meta(detail, "J") == {"code": "E-1R-FIX-J"}
    assert extract_regional_electricity_tariff_meta(detail, "B") == {"code": "E-1R-OTH-B"}
    assert extract_regional_electricity_tariff_meta(detail, "P") is None


def test_rate_active_at() -> None:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    t1 = datetime(2026, 2, 1, tzinfo=UTC)
    t2 = datetime(2026, 3, 1, tzinfo=UTC)
    rates = [
        TariffRate(value_exc_vat=5.0, value_inc_vat=5.25, valid_from=t0, valid_to=t1),
        TariffRate(value_exc_vat=6.0, value_inc_vat=6.30, valid_from=t1, valid_to=t2),
    ]
    assert rate_active_at(rates, datetime(2026, 1, 15, tzinfo=UTC)) == rates[0]
    assert rate_active_at(rates, datetime(2026, 2, 1, tzinfo=UTC)) == rates[1]
    assert rate_active_at(rates, datetime(2026, 6, 1, tzinfo=UTC)) is None
    assert rate_active_at(rates, datetime(2025, 12, 31, tzinfo=UTC)) is None
