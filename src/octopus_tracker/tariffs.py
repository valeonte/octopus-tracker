"""Tariff code parsing, payment-method filtering, and gas unit conversion helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from octopus_tracker.models import ConsumptionInterval, FuelType, Property, TariffRate

# Standard UK gas volume-to-energy conversion constants
# kWh = m3 * VOLUME_CORRECTION_FACTOR * calorific_value / 3.6
VOLUME_CORRECTION_FACTOR = 1.02264
DEFAULT_CALORIFIC_VALUE = 39.5
KWH_DIVISOR = 3.6

TARIFF_CODE_RE = re.compile(
    r"^(?P<fuel>[EG])-(?P<register>\dR|2R|1R)-(?P<product>.+)-(?P<region>[A-P])$"
)

GasUnitMode = Literal["auto", "m3", "kwh"]


@dataclass(frozen=True)
class ParsedTariffCode:
    """Decomposed Octopus Energy regional tariff code."""

    fuel: FuelType
    register: str
    product_code: str
    region: str


def parse_tariff_code(tariff_code: str) -> ParsedTariffCode:
    """Parse a standard Octopus tariff code like G-1R-SILVER-24-10-01-C."""
    match = TARIFF_CODE_RE.match(tariff_code.strip())
    if not match:
        msg = f"Unrecognized Octopus tariff code format: {tariff_code!r}"
        raise ValueError(msg)

    fuel_char = match.group("fuel")
    fuel: FuelType = "gas" if fuel_char == "G" else "electricity"
    return ParsedTariffCode(
        fuel=fuel,
        register=match.group("register"),
        product_code=match.group("product"),
        region=match.group("region"),
    )


def select_active_property(properties: list[Property]) -> Property:
    """Select the currently active property (or most recent moved-in property)."""
    if not properties:
        msg = "Account has no properties."
        raise ValueError(msg)

    active = [prop for prop in properties if prop.moved_out_at is None]
    candidates = active or properties
    candidates_sorted = sorted(
        candidates,
        key=lambda p: p.moved_in_at.timestamp() if p.moved_in_at else 0.0,
        reverse=True,
    )
    return candidates_sorted[0]


def infer_gsp_region(prop: Property) -> str:
    """Infer the UK Grid Supply Point (GSP) region letter (A-P) from meter agreements."""
    agreements = [
        *[ag for mp in prop.gas_meter_points for ag in mp.agreements],
        *[ag for mp in prop.electricity_meter_points if not mp.is_export for ag in mp.agreements],
    ]
    agreements_sorted = sorted(agreements, key=lambda ag: ag.valid_from, reverse=True)
    for agreement in agreements_sorted:
        try:
            return parse_tariff_code(agreement.tariff_code).region
        except ValueError:
            continue
    msg = "Unable to infer GSP region from property agreements."
    raise ValueError(msg)


def filter_direct_debit_rates(rates: list[TariffRate]) -> list[TariffRate]:
    """Filter rates to DIRECT_DEBIT when payment methods are specified.

    Octopus API returns payment_method=None for tariffs without payment-method splits
    (such as Tracker and Agile), and DIRECT_DEBIT / NON_DIRECT_DEBIT for Variable/Fixed.
    """
    if not rates:
        return []

    direct_debit = [r for r in rates if r.payment_method == "DIRECT_DEBIT"]
    unscoped = [r for r in rates if r.payment_method is None]

    # Prefer DIRECT_DEBIT when present; include unscoped rates for periods without a DD split
    if direct_debit and not unscoped:
        selected = direct_debit
    elif unscoped and not direct_debit:
        selected = unscoped
    elif direct_debit and unscoped:
        dd_starts = {r.valid_from for r in direct_debit}
        selected = [*direct_debit, *(r for r in unscoped if r.valid_from not in dd_starts)]
    else:
        selected = rates

    return sorted(selected, key=lambda r: r.valid_from)


def m3_to_kwh(m3: float, calorific_value: float = DEFAULT_CALORIFIC_VALUE) -> float:
    """Convert gas volume in cubic metres (m^3) to energy in kWh."""
    return m3 * VOLUME_CORRECTION_FACTOR * calorific_value / KWH_DIVISOR


def detect_gas_unit(
    intervals: list[ConsumptionInterval],
    consumption_standard_kwh: int | None = None,
    meter_serial: str | None = None,
) -> Literal["m3", "kwh"]:
    """Infer whether raw Octopus gas consumption intervals are reported in m^3 or kWh.

    SMETS2 gas meters report in m^3 via the Octopus REST API, whereas SMETS1 meters
    report directly in kWh.
    """
    if not intervals:
        return "m3"

    raw_total = sum(item.consumption for item in intervals)
    if raw_total <= 0:
        return "m3"

    span_days = max(
        (intervals[-1].interval_end - intervals[0].interval_start).total_seconds() / 86400.0,
        1.0,
    )
    annualized_raw = raw_total * (365.0 / span_days)

    # Strongest signal: compare annualized raw total to Octopus's estimated annual kWh
    if consumption_standard_kwh and consumption_standard_kwh > 1000:
        ratio = annualized_raw / consumption_standard_kwh
        # Typical kWh/m^3 factor is ~11.2, so m^3 readings have ratio ~0.04 to 0.25
        if ratio < 0.30:
            return "m3"
        return "kwh"

    # Secondary heuristic: typical UK home uses 500-3000 m^3/yr vs 6000-30000 kWh/yr
    max_half_hour = max(item.consumption for item in intervals)
    if annualized_raw < 3500 and max_half_hour < 6.0:
        return "m3"

    # Fallback check on serial prefix (SMETS2 gas meters frequently start with E6 / G4)
    if meter_serial and meter_serial.upper().startswith(("E6", "G4")) and annualized_raw < 4500:
        return "m3"

    return "kwh"


def normalize_gas_intervals_to_kwh(
    intervals: list[ConsumptionInterval],
    unit_mode: GasUnitMode = "auto",
    calorific_value: float = DEFAULT_CALORIFIC_VALUE,
    consumption_standard_kwh: int | None = None,
    meter_serial: str | None = None,
) -> tuple[list[ConsumptionInterval], Literal["m3", "kwh"]]:
    """Return gas consumption intervals normalized to kWh alongside the detected raw unit."""
    detected: Literal["m3", "kwh"] = (
        detect_gas_unit(
            intervals,
            consumption_standard_kwh=consumption_standard_kwh,
            meter_serial=meter_serial,
        )
        if unit_mode == "auto"
        else unit_mode
    )

    if detected == "kwh":
        return list(intervals), "kwh"

    converted = [
        ConsumptionInterval(
            consumption=m3_to_kwh(item.consumption, calorific_value=calorific_value),
            interval_start=item.interval_start,
            interval_end=item.interval_end,
        )
        for item in intervals
    ]
    return converted, "m3"


def extract_regional_gas_tariff_meta(
    product_detail: dict[str, Any],
    region: str,
) -> dict[str, Any] | None:
    """Extract regional single-register gas tariff metadata from a product detail payload."""
    tariffs = product_detail.get("single_register_gas_tariffs", {})
    region_key = f"_{region}"
    region_block = tariffs.get(region_key)
    if not isinstance(region_block, dict):
        return None

    selected = region_block.get("direct_debit_monthly") or region_block.get("varying")
    if not isinstance(selected, dict):
        # Fall back to first available payment method entry
        for value in region_block.values():
            if isinstance(value, dict) and "code" in value:
                selected = value
                break

    return selected if isinstance(selected, dict) else None


def extract_regional_electricity_tariff_meta(
    product_detail: dict[str, Any],
    region: str,
) -> dict[str, Any] | None:
    """Extract regional single-register electricity tariff metadata from product detail."""
    tariffs = product_detail.get("single_register_electricity_tariffs", {})
    region_key = f"_{region}"
    region_block = tariffs.get(region_key)
    if not isinstance(region_block, dict):
        return None

    selected = region_block.get("direct_debit_monthly") or region_block.get("varying")
    if not isinstance(selected, dict):
        for value in region_block.values():
            if isinstance(value, dict) and "code" in value:
                selected = value
                break

    return selected if isinstance(selected, dict) else None


def rate_active_at(rates: list[TariffRate], timestamp: datetime) -> TariffRate | None:
    """Return the tariff rate whose [valid_from, valid_to) window contains timestamp."""
    # Rates should be sorted ascending by valid_from; binary search for speed on large datasets
    lo = 0
    hi = len(rates) - 1
    candidate_idx = -1

    while lo <= hi:
        mid = (lo + hi) // 2
        if rates[mid].valid_from <= timestamp:
            candidate_idx = mid
            lo = mid + 1
        else:
            hi = mid - 1

    # Walk backwards briefly in case of overlapping windows
    idx = candidate_idx
    while idx >= 0:
        rate = rates[idx]
        if rate.valid_from <= timestamp and (rate.valid_to is None or timestamp < rate.valid_to):
            return rate
        if rate.valid_to is not None and rate.valid_to < timestamp:
            break
        idx -= 1

    return None
