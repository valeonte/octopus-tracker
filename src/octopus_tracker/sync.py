"""Synchronization service pulling Octopus account, usage, and tariffs into LocalCache."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from octopus_tracker.cache import LocalCache
from octopus_tracker.client import OctopusClient
from octopus_tracker.models import (
    Account,
    FuelType,
    ProductSummary,
    SyncMetadata,
    TariffSeries,
)
from octopus_tracker.tariffs import (
    extract_regional_electricity_tariff_meta,
    extract_regional_gas_tariff_meta,
    infer_gsp_region,
    parse_tariff_code,
    select_active_property,
)


@dataclass
class SyncReport:
    """Summary of what a sync run downloaded and cached."""

    gsp_region: str
    period_from: datetime
    period_to: datetime
    gas_intervals: int = 0
    electricity_intervals: int = 0
    gas_tariffs_cached: list[str] = field(default_factory=list)
    electricity_tariffs_cached: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _is_relevant_candidate_product(product: ProductSummary, now: datetime) -> bool:
    """Select active domestic Octopus Energy import products worth caching."""
    if product.is_business or product.is_prepay:
        return False
    if product.direction and product.direction.upper() != "IMPORT":
        return False
    if product.brand and product.brand.upper() != "OCTOPUS_ENERGY":
        return False
    if product.available_to is not None and product.available_to < now:
        return False

    code_upper = product.code.upper()
    excluded_prefixes = ("OUTGOING-", "ZERO-", "POWER-PACK-")
    return not code_upper.startswith(excluded_prefixes)


def _extract_exit_fee_pence(meta: dict[str, Any] | None) -> float:
    if not meta:
        return 0.0
    raw = meta.get("exit_fees_inc_vat")
    if isinstance(raw, (int, float)):
        return float(raw)
    return 0.0


def _cache_tariff_from_code(
    client: OctopusClient,
    cache: LocalCache,
    *,
    product_code: str,
    tariff_code: str,
    fuel: FuelType,
    period_from: datetime,
    period_to: datetime,
    region: str,
    product_summary: ProductSummary | None = None,
) -> TariffSeries:
    """Download product detail + rates for a regional tariff and persist in cache."""
    detail = cache.load_product_detail(product_code)
    if detail is None:
        detail = client.get_product_detail(product_code)
        cache.save_product_detail(product_code, detail)

    regional_meta = (
        extract_regional_gas_tariff_meta(detail, region)
        if fuel == "gas"
        else extract_regional_electricity_tariff_meta(detail, region)
    )

    unit_rates, standing_charges = client.get_tariff_rates(
        product_code=product_code,
        tariff_code=tariff_code,
        fuel=fuel,
        period_from=period_from,
        period_to=period_to,
    )

    series = TariffSeries(
        tariff_code=tariff_code,
        product_code=product_code,
        fuel=fuel,
        display_name=str(
            detail.get("display_name")
            or (product_summary.display_name if product_summary else product_code)
        ),
        full_name=str(
            detail.get("full_name")
            or (product_summary.full_name if product_summary else product_code)
        ),
        is_variable=bool(
            detail.get(
                "is_variable",
                product_summary.is_variable if product_summary else False,
            )
        ),
        is_tracker=bool(
            detail.get(
                "is_tracker",
                product_summary.is_tracker if product_summary else False,
            )
        ),
        term=detail.get("term")
        if isinstance(detail.get("term"), int)
        else (product_summary.term if product_summary else None),
        exit_fee_inc_vat_pence=_extract_exit_fee_pence(regional_meta),
        unit_rates=unit_rates,
        standing_charges=standing_charges,
    )
    return cache.save_tariff(series, merge=True)


def sync_all(
    client: OctopusClient,
    cache: LocalCache,
    *,
    days: int = 400,
    now: datetime | None = None,
) -> SyncReport:
    """Sync account, historical gas/electricity consumption, and relevant tariffs."""
    now_utc = (now or datetime.now(UTC)).astimezone(UTC)
    period_to = now_utc
    period_from = now_utc - timedelta(days=days)
    # Include tomorrow for Tracker / Agile published next-day rates
    rates_period_to = now_utc + timedelta(days=2)

    account: Account = client.get_account()
    cache.save_account(account)

    prop = select_active_property(account.properties)
    region = infer_gsp_region(prop)
    report = SyncReport(gsp_region=region, period_from=period_from, period_to=period_to)

    gas_mprn: str | None = None
    gas_serial: str | None = None
    elec_mpan: str | None = None
    elec_serial: str | None = None

    # 1. Sync Gas consumption
    for gas_mp in prop.gas_meter_points:
        gas_mprn = gas_mp.mprn
        for meter in gas_mp.meters:
            gas_serial = meter.serial_number
            intervals = client.get_gas_consumption(
                gas_mp.mprn,
                meter.serial_number,
                period_from,
                period_to,
            )
            saved = cache.save_consumption("gas", gas_mp.mprn, meter.serial_number, intervals)
            report.gas_intervals += len(saved)

    # 2. Sync Import Electricity consumption
    import_elec_mps = [mp for mp in prop.electricity_meter_points if not mp.is_export]
    for elec_mp in import_elec_mps:
        elec_mpan = elec_mp.mpan
        for meter in elec_mp.meters:
            elec_serial = meter.serial_number
            intervals = client.get_electricity_consumption(
                elec_mp.mpan,
                meter.serial_number,
                period_from,
                period_to,
            )
            saved = cache.save_consumption(
                "electricity",
                elec_mp.mpan,
                meter.serial_number,
                intervals,
            )
            report.electricity_intervals += len(saved)

    # 3. Fetch active product catalog + recent Tracker (SILVER) products
    active_products = client.list_products(available_at=now_utc, is_business=False, is_prepay=False)
    tracker_products = client.list_products(is_business=False, is_prepay=False, is_tracker=True)
    recent_trackers = sorted(
        [
            p
            for p in tracker_products
            if p.brand.upper() == "OCTOPUS_ENERGY"
            and p.code.upper().startswith("SILVER-")
            and (p.available_to is None or p.available_to >= period_from)
        ],
        key=lambda p: p.available_from.timestamp() if p.available_from else 0.0,
        reverse=True,
    )[:4]

    catalog_by_code = {prod.code: prod for prod in active_products}
    for tracker in recent_trackers:
        catalog_by_code.setdefault(tracker.code, tracker)

    cache.save_products(sorted(catalog_by_code.values(), key=lambda p: p.code))
    products_by_code = catalog_by_code

    # Collect (fuel, product_code, tariff_code) targets:
    # A) All agreements on user's meters that overlap the sync period (plus current agreements)
    targets: dict[tuple[FuelType, str], str] = {}

    for gas_mp in prop.gas_meter_points:
        for ag in gas_mp.agreements:
            if ag.valid_to is None or ag.valid_to >= period_from:
                try:
                    parsed = parse_tariff_code(ag.tariff_code)
                    targets[("gas", ag.tariff_code)] = parsed.product_code
                except ValueError as exc:
                    report.warnings.append(str(exc))

    for elec_mp in import_elec_mps:
        for ag in elec_mp.agreements:
            if ag.valid_to is None or ag.valid_to >= period_from:
                try:
                    parsed = parse_tariff_code(ag.tariff_code)
                    targets[("electricity", ag.tariff_code)] = parsed.product_code
                except ValueError as exc:
                    report.warnings.append(str(exc))

    # B) Currently available relevant domestic products + latest Tracker versions
    candidate_products = [
        prod for prod in active_products if _is_relevant_candidate_product(prod, now_utc)
    ]
    seen_codes = {prod.code for prod in candidate_products}
    for tracker in recent_trackers:
        if tracker.code not in seen_codes:
            candidate_products.append(tracker)
            seen_codes.add(tracker.code)

    for prod in candidate_products:
        try:
            detail = client.get_product_detail(prod.code)
            cache.save_product_detail(prod.code, detail)
        except httpx.HTTPError as exc:
            report.warnings.append(f"Failed to fetch detail for {prod.code}: {exc}")
            continue

        gas_meta = extract_regional_gas_tariff_meta(detail, region)
        if gas_meta and isinstance(gas_meta.get("code"), str):
            targets[("gas", gas_meta["code"])] = prod.code

        elec_meta = extract_regional_electricity_tariff_meta(detail, region)
        if elec_meta and isinstance(elec_meta.get("code"), str):
            targets[("electricity", elec_meta["code"])] = prod.code

    # 4. Download & cache rate series for every target tariff
    cached_codes: list[str] = []
    for (fuel, tariff_code), product_code in sorted(targets.items()):
        try:
            _cache_tariff_from_code(
                client,
                cache,
                product_code=product_code,
                tariff_code=tariff_code,
                fuel=fuel,
                period_from=period_from,
                period_to=rates_period_to,
                region=region,
                product_summary=products_by_code.get(product_code),
            )
            cached_codes.append(tariff_code)
            if fuel == "gas":
                report.gas_tariffs_cached.append(tariff_code)
            else:
                report.electricity_tariffs_cached.append(tariff_code)
        except httpx.HTTPError as exc:
            report.warnings.append(f"Failed to fetch rates for {tariff_code}: {exc}")

    # 5. Save sync metadata
    cache.save_sync_meta(
        SyncMetadata(
            synced_at=now_utc,
            period_from=period_from,
            period_to=period_to,
            gsp_region=region,
            gas_mprn=gas_mprn,
            gas_serial=gas_serial,
            electricity_mpan=elec_mpan,
            electricity_serial=elec_serial,
            cached_tariffs=sorted(cached_codes),
        )
    )
    return report
