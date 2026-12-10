"""Historical tariff replay, forward 12-month gas scenarios, and break-even analysis."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from octopus_tracker.models import (
    Account,
    ConsumptionInterval,
    TariffAgreement,
    TariffRate,
    TariffSeries,
)
from octopus_tracker.tariffs import (
    DEFAULT_CALORIFIC_VALUE,
    GasUnitMode,
    normalize_gas_intervals_to_kwh,
    rate_active_at,
    select_active_property,
)

# Standard Intelligent Octopus Go static off-peak window (23:30 to 05:30 UTC approximation)
IOG_OFFPEAK_START_MIN = 23 * 60 + 30
IOG_OFFPEAK_END_MIN = 5 * 60 + 30


@dataclass(frozen=True)
class MonthlyCostRow:
    """Monthly breakdown for a single tariff replay."""

    month: str  # YYYY-MM
    kwh: float
    unit_cost_gbp: float
    standing_cost_gbp: float
    total_cost_gbp: float
    weighted_unit_p: float
    days_covered: int


@dataclass(frozen=True)
class TariffReplayResult:
    """Cost replay of a consumption series against a single tariff or stitched agreements."""

    label: str
    tariff_code: str
    period_start: datetime
    period_end: datetime
    total_kwh: float
    unit_cost_gbp: float
    standing_cost_gbp: float
    total_cost_gbp: float
    weighted_unit_rate_p: float
    mean_unit_rate_p: float
    mean_standing_charge_p: float
    days_covered: int
    missing_rate_intervals: int
    exit_fee_gbp: float = 0.0
    monthly: list[MonthlyCostRow] = field(default_factory=list)


@dataclass(frozen=True)
class ForwardScenarioRow:
    """Projected 12-month cost under a specific tariff or forward Tracker/Flexible scenario."""

    name: str
    category: Literal["fixed", "flexible", "tracker"]
    tariff_code: str
    assumed_weighted_unit_p: float
    standing_charge_p_day: float
    unit_cost_gbp: float
    standing_cost_gbp: float
    total_cost_gbp: float
    exit_fee_gbp: float
    delta_vs_best_fixed_gbp: float
    notes: str = ""


@dataclass(frozen=True)
class BreakEvenMetric:
    """Break-even Tracker unit rate required to match a benchmark tariff."""

    benchmark_name: str
    benchmark_tariff_code: str
    benchmark_annual_cost_gbp: float
    tracker_standing_charge_p_day: float
    breakeven_tracker_unit_p: float
    recent_30d_tracker_unit_p: float
    headroom_p: float  # breakeven - recent_30d (negative means Tracker already above breakeven)


@dataclass(frozen=True)
class GasAnalysisReport:
    """Complete gas historical replay and forward scenario analysis."""

    period_start: datetime
    period_end: datetime
    window_days: int
    detected_raw_unit: Literal["m3", "kwh"]
    calorific_value: float
    raw_total: float
    total_kwh: float
    interval_count: int
    expected_intervals: int
    current_agreement: TariffAgreement | None
    recent_30d_tracker_avg_p: float
    recent_90d_tracker_avg_p: float
    latest_tracker_unit_p: float
    latest_tracker_sc_p: float
    days_tracker_exceeded_flexible: int
    total_compared_days: int
    historical_replays: list[TariffReplayResult]
    forward_scenarios: list[ForwardScenarioRow]
    breakevens: list[BreakEvenMetric]
    cap_increase_pct: float
    recommendation_summary: str


@dataclass(frozen=True)
class ElectricityMonthlyUsage:
    """Monthly electricity split into static off-peak (23:30-05:30) and daytime."""

    month: str
    total_kwh: float
    offpeak_kwh: float
    daytime_kwh: float
    offpeak_share_pct: float


@dataclass(frozen=True)
class ElectricitySummaryReport:
    """High-level electricity usage summary and static-window tariff comparisons."""

    period_start: datetime
    period_end: datetime
    total_kwh: float
    offpeak_kwh: float
    daytime_kwh: float
    offpeak_share_pct: float
    current_agreement: TariffAgreement | None
    monthly_usage: list[ElectricityMonthlyUsage]
    static_replays: list[TariffReplayResult]
    caveat: str


def slice_trailing_window(
    intervals: list[ConsumptionInterval],
    window_days: int = 365,
) -> list[ConsumptionInterval]:
    """Return intervals within the trailing `window_days` ending at the latest interval."""
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda item: item.interval_start)
    end_dt = ordered[-1].interval_end
    start_dt = end_dt - timedelta(days=window_days)
    return [item for item in ordered if item.interval_start >= start_dt]


def _nearest_rate(rates: list[TariffRate], timestamp: datetime) -> TariffRate | None:
    """Look up active rate at timestamp, falling back to latest/earliest if fixed/open."""
    if not rates:
        return None
    active = rate_active_at(rates, timestamp)
    if active is not None:
        return active
    if timestamp >= rates[-1].valid_from:
        return rates[-1]
    return rates[0]


def replay_tariff(
    intervals: list[ConsumptionInterval],
    tariff: TariffSeries,
    *,
    label: str | None = None,
    allow_fallback_edge_rate: bool = False,
) -> TariffReplayResult:
    """Replay half-hourly kWh consumption against a single TariffSeries."""
    if not intervals:
        msg = "Cannot replay tariff on empty consumption intervals."
        raise ValueError(msg)

    ordered = sorted(intervals, key=lambda item: item.interval_start)
    unit_rates = sorted(tariff.unit_rates, key=lambda r: r.valid_from)
    standing_charges = sorted(tariff.standing_charges, key=lambda r: r.valid_from)

    month_kwh: dict[str, float] = defaultdict(float)
    month_unit_pence: dict[str, float] = defaultdict(float)
    month_days: dict[str, set[date]] = defaultdict(set)
    seen_days: set[date] = set()

    total_kwh = 0.0
    total_unit_pence = 0.0
    rate_samples: list[float] = []
    missing_intervals = 0

    for item in ordered:
        ts = item.interval_start
        day_key = ts.astimezone(UTC).date()
        month_key = day_key.strftime("%Y-%m")
        seen_days.add(day_key)
        month_days[month_key].add(day_key)

        rate = (
            _nearest_rate(unit_rates, ts)
            if allow_fallback_edge_rate
            else rate_active_at(unit_rates, ts)
        )
        if rate is None:
            missing_intervals += 1
            continue

        cost_pence = item.consumption * rate.value_inc_vat
        total_kwh += item.consumption
        total_unit_pence += cost_pence
        month_kwh[month_key] += item.consumption
        month_unit_pence[month_key] += cost_pence
        rate_samples.append(rate.value_inc_vat)

    # Calculate daily standing charges for each covered day
    month_sc_pence: dict[str, float] = defaultdict(float)
    sc_samples: list[float] = []
    for day_key in sorted(seen_days):
        noon = datetime(day_key.year, day_key.month, day_key.day, 12, 0, tzinfo=UTC)
        sc_rate = _nearest_rate(standing_charges, noon)
        if sc_rate is None:
            continue
        month_sc_pence[day_key.strftime("%Y-%m")] += sc_rate.value_inc_vat
        sc_samples.append(sc_rate.value_inc_vat)

    total_sc_pence = sum(month_sc_pence.values())
    total_cost_gbp = (total_unit_pence + total_sc_pence) / 100.0
    weighted_unit_p = (total_unit_pence / total_kwh) if total_kwh > 0 else 0.0
    mean_unit_p = (sum(rate_samples) / len(rate_samples)) if rate_samples else 0.0
    mean_sc_p = (sum(sc_samples) / len(sc_samples)) if sc_samples else 0.0

    monthly_rows: list[MonthlyCostRow] = []
    for month_key in sorted(month_days.keys()):
        m_kwh = month_kwh[month_key]
        m_unit_p = month_unit_pence[month_key]
        m_sc_p = month_sc_pence[month_key]
        monthly_rows.append(
            MonthlyCostRow(
                month=month_key,
                kwh=m_kwh,
                unit_cost_gbp=m_unit_p / 100.0,
                standing_cost_gbp=m_sc_p / 100.0,
                total_cost_gbp=(m_unit_p + m_sc_p) / 100.0,
                weighted_unit_p=(m_unit_p / m_kwh) if m_kwh > 0 else 0.0,
                days_covered=len(month_days[month_key]),
            )
        )

    return TariffReplayResult(
        label=label or f"{tariff.display_name} ({tariff.tariff_code})",
        tariff_code=tariff.tariff_code,
        period_start=ordered[0].interval_start,
        period_end=ordered[-1].interval_end,
        total_kwh=total_kwh,
        unit_cost_gbp=total_unit_pence / 100.0,
        standing_cost_gbp=total_sc_pence / 100.0,
        total_cost_gbp=total_cost_gbp,
        weighted_unit_rate_p=weighted_unit_p,
        mean_unit_rate_p=mean_unit_p,
        mean_standing_charge_p=mean_sc_p,
        days_covered=len(seen_days),
        missing_rate_intervals=missing_intervals,
        exit_fee_gbp=tariff.exit_fee_inc_vat_pence / 100.0,
        monthly=monthly_rows,
    )


def replay_stitched_agreements(
    intervals: list[ConsumptionInterval],
    agreements: list[TariffAgreement],
    tariffs_by_code: dict[str, TariffSeries],
    *,
    label: str = "Actual Historical Agreements",
) -> TariffReplayResult:
    """Replay consumption across the user's actual time-varying tariff agreements."""
    if not intervals:
        msg = "Cannot replay stitched agreements on empty consumption intervals."
        raise ValueError(msg)

    ordered = sorted(intervals, key=lambda item: item.interval_start)
    sorted_agreements = sorted(agreements, key=lambda ag: ag.valid_from)

    def _agreement_at(ts: datetime) -> TariffAgreement | None:
        for ag in reversed(sorted_agreements):
            if ag.valid_from <= ts and (ag.valid_to is None or ts < ag.valid_to):
                return ag
        return None

    month_kwh: dict[str, float] = defaultdict(float)
    month_unit_pence: dict[str, float] = defaultdict(float)
    month_days: dict[str, set[date]] = defaultdict(set)
    seen_days: set[date] = set()

    total_kwh = 0.0
    total_unit_pence = 0.0
    rate_samples: list[float] = []
    missing_intervals = 0
    used_codes: list[str] = []

    for item in ordered:
        ts = item.interval_start
        day_key = ts.astimezone(UTC).date()
        month_key = day_key.strftime("%Y-%m")
        seen_days.add(day_key)
        month_days[month_key].add(day_key)

        ag = _agreement_at(ts)
        if ag is None or ag.tariff_code not in tariffs_by_code:
            missing_intervals += 1
            continue
        if ag.tariff_code not in used_codes:
            used_codes.append(ag.tariff_code)

        tariff = tariffs_by_code[ag.tariff_code]
        rate = rate_active_at(tariff.unit_rates, ts)
        if rate is None:
            missing_intervals += 1
            continue

        cost_pence = item.consumption * rate.value_inc_vat
        total_kwh += item.consumption
        total_unit_pence += cost_pence
        month_kwh[month_key] += item.consumption
        month_unit_pence[month_key] += cost_pence
        rate_samples.append(rate.value_inc_vat)

    month_sc_pence: dict[str, float] = defaultdict(float)
    sc_samples: list[float] = []
    for day_key in sorted(seen_days):
        noon = datetime(day_key.year, day_key.month, day_key.day, 12, 0, tzinfo=UTC)
        ag = _agreement_at(noon)
        if ag is None or ag.tariff_code not in tariffs_by_code:
            continue
        tariff = tariffs_by_code[ag.tariff_code]
        sc_rate = _nearest_rate(tariff.standing_charges, noon)
        if sc_rate is None:
            continue
        month_sc_pence[day_key.strftime("%Y-%m")] += sc_rate.value_inc_vat
        sc_samples.append(sc_rate.value_inc_vat)

    total_sc_pence = sum(month_sc_pence.values())
    total_cost_gbp = (total_unit_pence + total_sc_pence) / 100.0
    weighted_unit_p = (total_unit_pence / total_kwh) if total_kwh > 0 else 0.0
    mean_unit_p = (sum(rate_samples) / len(rate_samples)) if rate_samples else 0.0
    mean_sc_p = (sum(sc_samples) / len(sc_samples)) if sc_samples else 0.0

    monthly_rows: list[MonthlyCostRow] = []
    for month_key in sorted(month_days.keys()):
        m_kwh = month_kwh[month_key]
        m_unit_p = month_unit_pence[month_key]
        m_sc_p = month_sc_pence[month_key]
        monthly_rows.append(
            MonthlyCostRow(
                month=month_key,
                kwh=m_kwh,
                unit_cost_gbp=m_unit_p / 100.0,
                standing_cost_gbp=m_sc_p / 100.0,
                total_cost_gbp=(m_unit_p + m_sc_p) / 100.0,
                weighted_unit_p=(m_unit_p / m_kwh) if m_kwh > 0 else 0.0,
                days_covered=len(month_days[month_key]),
            )
        )

    return TariffReplayResult(
        label=label,
        tariff_code=" + ".join(used_codes) if used_codes else "unknown",
        period_start=ordered[0].interval_start,
        period_end=ordered[-1].interval_end,
        total_kwh=total_kwh,
        unit_cost_gbp=total_unit_pence / 100.0,
        standing_cost_gbp=total_sc_pence / 100.0,
        total_cost_gbp=total_cost_gbp,
        weighted_unit_rate_p=weighted_unit_p,
        mean_unit_rate_p=mean_unit_p,
        mean_standing_charge_p=mean_sc_p,
        days_covered=len(seen_days),
        missing_rate_intervals=missing_intervals,
        monthly=monthly_rows,
    )


def _average_recent_rate(rates: list[TariffRate], ref_end: datetime, days: int) -> float:
    cutoff = ref_end - timedelta(days=days)
    recent = [r.value_inc_vat for r in rates if r.valid_from >= cutoff and r.valid_from <= ref_end]
    if not recent and rates:
        return rates[-1].value_inc_vat
    return sum(recent) / len(recent) if recent else 0.0


def _count_tracker_days_above_flexible(
    tracker: TariffSeries,
    flexible: TariffSeries,
    period_start: datetime,
    period_end: datetime,
) -> tuple[int, int]:
    """Count days in [period_start, period_end] where Tracker unit rate exceeded Flexible."""
    exceeded = 0
    compared = 0
    day = period_start.astimezone(UTC).date()
    end_day = period_end.astimezone(UTC).date()
    while day <= end_day:
        noon = datetime(day.year, day.month, day.day, 12, 0, tzinfo=UTC)
        t_rate = rate_active_at(tracker.unit_rates, noon)
        f_rate = rate_active_at(flexible.unit_rates, noon)
        if t_rate is not None and f_rate is not None:
            compared += 1
            if t_rate.value_inc_vat > f_rate.value_inc_vat:
                exceeded += 1
        day += timedelta(days=1)
    return exceeded, compared


def _active_agreement(agreements: list[TariffAgreement], ref: datetime) -> TariffAgreement | None:
    for ag in sorted(agreements, key=lambda a: a.valid_from, reverse=True):
        if ag.valid_from <= ref and (ag.valid_to is None or ref < ag.valid_to):
            return ag
    return agreements[-1] if agreements else None


def analyze_gas(
    account: Account,
    raw_gas_intervals: list[ConsumptionInterval],
    gas_tariffs: list[TariffSeries],
    *,
    window_days: int = 365,
    gas_unit_mode: GasUnitMode = "auto",
    calorific_value: float = DEFAULT_CALORIFIC_VALUE,
    cap_increase_pct: float = 20.0,
) -> GasAnalysisReport:
    """Run full historical gas replay and forward 12-month scenario & break-even analysis."""
    prop = select_active_property(account.properties)
    if not prop.gas_meter_points:
        msg = "No gas meter points found on active property."
        raise ValueError(msg)

    gas_mp = prop.gas_meter_points[0]
    serial = gas_mp.meters[-1].serial_number if gas_mp.meters else None

    windowed_raw = slice_trailing_window(raw_gas_intervals, window_days=window_days)
    if not windowed_raw:
        msg = "No gas consumption intervals available in cache."
        raise ValueError(msg)

    raw_total = sum(item.consumption for item in windowed_raw)
    kwh_intervals, detected_unit = normalize_gas_intervals_to_kwh(
        windowed_raw,
        unit_mode=gas_unit_mode,
        calorific_value=calorific_value,
        consumption_standard_kwh=gas_mp.consumption_standard,
        meter_serial=serial,
    )

    period_start = kwh_intervals[0].interval_start
    period_end = kwh_intervals[-1].interval_end
    total_kwh = sum(item.consumption for item in kwh_intervals)

    tariffs_by_code = {t.tariff_code: t for t in gas_tariffs}
    current_ag = _active_agreement(gas_mp.agreements, period_end)

    # Identify key benchmark gas tariffs
    current_tracker = (
        tariffs_by_code.get(current_ag.tariff_code)
        if current_ag and current_ag.tariff_code in tariffs_by_code
        else None
    )
    if current_tracker is None:
        trackers = [t for t in gas_tariffs if t.is_tracker]
        current_tracker = trackers[-1] if trackers else None

    flexible = next(
        (t for t in gas_tariffs if t.product_code.upper().startswith("VAR-")),
        None,
    )
    fixed_tariffs = sorted(
        [t for t in gas_tariffs if not t.is_variable and not t.is_tracker],
        key=lambda t: t.unit_rates[-1].value_inc_vat if t.unit_rates else 999.0,
    )

    # --- 1. Historical replays ---
    replays: list[TariffReplayResult] = []
    if gas_mp.agreements:
        replays.append(
            replay_stitched_agreements(
                kwh_intervals,
                gas_mp.agreements,
                tariffs_by_code,
                label="Actual Paid (Your Agreements)",
            )
        )

    for tariff in sorted(gas_tariffs, key=lambda t: t.tariff_code):
        # Historical replay makes sense for tariffs with historical rates covering the window
        if tariff.is_tracker or tariff.is_variable:
            replays.append(
                replay_tariff(
                    kwh_intervals,
                    tariff,
                    label=f"{tariff.display_name} ({tariff.product_code})",
                    allow_fallback_edge_rate=False,
                )
            )

    # Tracker stats
    if current_tracker is not None and current_tracker.unit_rates:
        recent_30d_p = _average_recent_rate(current_tracker.unit_rates, period_end, 30)
        recent_90d_p = _average_recent_rate(current_tracker.unit_rates, period_end, 90)
        latest_tracker_unit_p = current_tracker.unit_rates[-1].value_inc_vat
        latest_tracker_sc_p = (
            current_tracker.standing_charges[-1].value_inc_vat
            if current_tracker.standing_charges
            else 0.0
        )
    else:
        recent_30d_p = 0.0
        recent_90d_p = 0.0
        latest_tracker_unit_p = 0.0
        latest_tracker_sc_p = 0.0

    days_exceeded = 0
    compared_days = 0
    if current_tracker is not None and flexible is not None:
        days_exceeded, compared_days = _count_tracker_days_above_flexible(
            current_tracker,
            flexible,
            period_start,
            period_end,
        )

    # --- 2. Forward 12-month simulation ---
    # Project the trailing 365-day seasonal kWh profile forward 1 year
    # Normalize to exact 365.0 days if window differs slightly
    covered_days = max(
        len({item.interval_start.astimezone(UTC).date() for item in kwh_intervals}),
        1,
    )
    annual_scale = 365.0 / covered_days
    annual_kwh = total_kwh * annual_scale

    # Winter (Oct-Mar) vs Summer (Apr-Sep) kWh split for asymmetric winter-spike modeling
    winter_kwh = (
        sum(
            item.consumption
            for item in kwh_intervals
            if item.interval_start.month in {10, 11, 12, 1, 2, 3}
        )
        * annual_scale
    )
    summer_kwh = annual_kwh - winter_kwh

    # Compute fraction of annual kWh consumed in the remaining days of December (before Jan 1 cap)
    # vs Jan 1 -> next Dec (post-cap period)
    today_date = period_end.astimezone(UTC).date()
    days_until_jan = (date(today_date.year + 1, 1, 1) - today_date).days
    if 0 < days_until_jan <= 45:
        pre_jan_kwh = (
            sum(
                item.consumption
                for item in kwh_intervals
                if item.interval_start.month == 12 and item.interval_start.day >= today_date.day
            )
            * annual_scale
        )
    else:
        pre_jan_kwh = 0.0
    post_jan_kwh = max(annual_kwh - pre_jan_kwh, 0.0)

    raw_scenarios: list[ForwardScenarioRow] = []

    # A) Live Fixed tariffs
    for fixed in fixed_tariffs:
        if not fixed.unit_rates or not fixed.standing_charges:
            continue
        unit_p = fixed.unit_rates[-1].value_inc_vat
        sc_p = fixed.standing_charges[-1].value_inc_vat
        unit_gbp = (annual_kwh * unit_p) / 100.0
        sc_gbp = (365.0 * sc_p) / 100.0
        term_str = f"{fixed.term}m" if fixed.term else "fixed"
        raw_scenarios.append(
            ForwardScenarioRow(
                name=f"{fixed.display_name} ({fixed.product_code})",
                category="fixed",
                tariff_code=fixed.tariff_code,
                assumed_weighted_unit_p=unit_p,
                standing_charge_p_day=sc_p,
                unit_cost_gbp=unit_gbp,
                standing_cost_gbp=sc_gbp,
                total_cost_gbp=unit_gbp + sc_gbp,
                exit_fee_gbp=fixed.exit_fee_inc_vat_pence / 100.0,
                delta_vs_best_fixed_gbp=0.0,
                notes=(
                    f"Locked {term_str} rate today; "
                    f"£{fixed.exit_fee_inc_vat_pence / 100.0:.0f} exit fee"
                ),
            )
        )

    # B) Flexible Octopus under Jan price cap increase (+cap_increase_pct and +cap_increase_pct+5)
    if flexible is not None and flexible.unit_rates and flexible.standing_charges:
        flex_now_p = flexible.unit_rates[-1].value_inc_vat
        flex_sc_p = flexible.standing_charges[-1].value_inc_vat
        for inc_pct in (cap_increase_pct, cap_increase_pct + 5.0):
            post_p = flex_now_p * (1.0 + inc_pct / 100.0)
            unit_gbp = (pre_jan_kwh * flex_now_p + post_jan_kwh * post_p) / 100.0
            sc_gbp = (365.0 * flex_sc_p) / 100.0
            eff_p = (unit_gbp * 100.0 / annual_kwh) if annual_kwh > 0 else post_p
            raw_scenarios.append(
                ForwardScenarioRow(
                    name=f"Flexible Octopus (+{inc_pct:.0f}% Jan cap -> {post_p:.2f}p)",
                    category="flexible",
                    tariff_code=flexible.tariff_code,
                    assumed_weighted_unit_p=eff_p,
                    standing_charge_p_day=flex_sc_p,
                    unit_cost_gbp=unit_gbp,
                    standing_cost_gbp=sc_gbp,
                    total_cost_gbp=unit_gbp + sc_gbp,
                    exit_fee_gbp=0.0,
                    delta_vs_best_fixed_gbp=0.0,
                    notes=f"Now {flex_now_p:.2f}p; {post_p:.2f}p from Jan 1; £0 exit fee",
                )
            )

    # C) Gas Tracker forward scenarios
    if current_tracker is not None:
        trk_sc_p = latest_tracker_sc_p
        sc_gbp = (365.0 * trk_sc_p) / 100.0

        # Trailing 12-month usage-weighted average on current Tracker formula
        current_trk_replay = next(
            (r for r in replays if r.tariff_code == current_tracker.tariff_code),
            None,
        )
        trailing_trk_weighted_p = (
            current_trk_replay.weighted_unit_rate_p if current_trk_replay else recent_30d_p
        )

        # Scenario definitions anchored to recent 30d & trailing 12m
        tracker_cases: list[tuple[str, float, str]] = [
            (
                "Tracker: Wholesale eases (-15% vs recent 30d)",
                recent_30d_p * 0.85,
                f"Weighted avg {recent_30d_p * 0.85:.2f}p/kWh",
            ),
            (
                f"Tracker: Repeats past 12m curve (+{cap_increase_pct:.0f}% shift)",
                trailing_trk_weighted_p * (1.0 + cap_increase_pct / 100.0),
                (
                    f"Past 12m weighted {trailing_trk_weighted_p:.2f}p x "
                    f"{1 + cap_increase_pct / 100:.2f}"
                ),
            ),
            (
                "Tracker: Flat at recent 30d average (0%)",
                recent_30d_p,
                f"Holds recent 30d avg ({recent_30d_p:.2f}p/kWh) all year",
            ),
            (
                "Tracker: Moderate rise (+10% vs recent 30d)",
                recent_30d_p * 1.10,
                f"Avg {recent_30d_p * 1.10:.2f}p/kWh",
            ),
            (
                f"Tracker: Follows Jan cap (+{cap_increase_pct:.0f}% vs recent 30d)",
                (
                    pre_jan_kwh * recent_30d_p
                    + post_jan_kwh * recent_30d_p * (1.0 + cap_increase_pct / 100.0)
                )
                / annual_kwh
                if annual_kwh > 0
                else recent_30d_p * (1.0 + cap_increase_pct / 100.0),
                f"Jumps to {recent_30d_p * (1 + cap_increase_pct / 100):.2f}p from Jan 1",
            ),
            (
                "Tracker: Winter spike (+25% Oct-Mar, 0% Apr-Sep)",
                (winter_kwh * (recent_30d_p * 1.25) + summer_kwh * recent_30d_p) / annual_kwh
                if annual_kwh > 0
                else recent_30d_p * 1.20,
                f"Winter {recent_30d_p * 1.25:.2f}p ({winter_kwh / annual_kwh * 100:.0f}% of kWh)",
            ),
        ]

        for name, weighted_p, notes in tracker_cases:
            unit_gbp = (annual_kwh * weighted_p) / 100.0
            raw_scenarios.append(
                ForwardScenarioRow(
                    name=name,
                    category="tracker",
                    tariff_code=current_tracker.tariff_code,
                    assumed_weighted_unit_p=weighted_p,
                    standing_charge_p_day=trk_sc_p,
                    unit_cost_gbp=unit_gbp,
                    standing_cost_gbp=sc_gbp,
                    total_cost_gbp=unit_gbp + sc_gbp,
                    exit_fee_gbp=0.0,
                    delta_vs_best_fixed_gbp=0.0,
                    notes=notes,
                )
            )

    fixed_costs = [row.total_cost_gbp for row in raw_scenarios if row.category == "fixed"]
    best_fixed_cost = min(fixed_costs) if fixed_costs else 0.0

    forward_scenarios = [
        replace(row, delta_vs_best_fixed_gbp=row.total_cost_gbp - best_fixed_cost)
        for row in sorted(raw_scenarios, key=lambda r: r.total_cost_gbp)
    ]

    # --- 3. Break-even analysis ---
    breakevens: list[BreakEvenMetric] = []
    if current_tracker is not None and annual_kwh > 0:
        trk_annual_sc_p = 365.0 * latest_tracker_sc_p
        for row in forward_scenarios:
            if row.category in {"fixed", "flexible"}:
                be_unit_p = (row.total_cost_gbp * 100.0 - trk_annual_sc_p) / annual_kwh
                breakevens.append(
                    BreakEvenMetric(
                        benchmark_name=row.name,
                        benchmark_tariff_code=row.tariff_code,
                        benchmark_annual_cost_gbp=row.total_cost_gbp,
                        tracker_standing_charge_p_day=latest_tracker_sc_p,
                        breakeven_tracker_unit_p=be_unit_p,
                        recent_30d_tracker_unit_p=recent_30d_p,
                        headroom_p=be_unit_p - recent_30d_p,
                    )
                )

    # --- 4. Synthesize clear recommendation ---
    recommendation = _build_gas_recommendation(
        breakevens=breakevens,
        recent_30d_p=recent_30d_p,
        latest_tracker_unit_p=latest_tracker_unit_p,
        current_agreement=current_ag,
        cap_increase_pct=cap_increase_pct,
    )

    return GasAnalysisReport(
        period_start=period_start,
        period_end=period_end,
        window_days=window_days,
        detected_raw_unit=detected_unit,
        calorific_value=calorific_value,
        raw_total=raw_total,
        total_kwh=total_kwh,
        interval_count=len(kwh_intervals),
        expected_intervals=window_days * 48,
        current_agreement=current_ag,
        recent_30d_tracker_avg_p=recent_30d_p,
        recent_90d_tracker_avg_p=recent_90d_p,
        latest_tracker_unit_p=latest_tracker_unit_p,
        latest_tracker_sc_p=latest_tracker_sc_p,
        days_tracker_exceeded_flexible=days_exceeded,
        total_compared_days=compared_days,
        historical_replays=replays,
        forward_scenarios=forward_scenarios,
        breakevens=breakevens,
        cap_increase_pct=cap_increase_pct,
        recommendation_summary=recommendation,
    )


def _build_gas_recommendation(
    *,
    breakevens: list[BreakEvenMetric],
    recent_30d_p: float,
    latest_tracker_unit_p: float,
    current_agreement: TariffAgreement | None,
    cap_increase_pct: float,
) -> str:
    fixed_bes = [
        b
        for b in breakevens
        if "Fixed" in b.benchmark_name or "FIX" in b.benchmark_tariff_code.upper()
    ]
    if not fixed_bes:
        return (
            "No live Fixed gas tariff was found in the cache to compare against Tracker. "
            "Re-run `octopus-tracker sync` to refresh available regional tariffs."
        )

    best_fixed = min(fixed_bes, key=lambda b: b.benchmark_annual_cost_gbp)
    expiry_note = ""
    if current_agreement and current_agreement.valid_to:
        expiry_note = (
            f" Note: your current Tracker agreement ({current_agreement.tariff_code}) "
            f"expires on {current_agreement.valid_to.date()}."
        )

    if best_fixed.headroom_p <= 0.3:
        return (
            f"Strong case to LOCK IN a Fixed gas tariff ({best_fixed.benchmark_name}, "
            f"£{best_fixed.benchmark_annual_cost_gbp:,.0f}/yr). Tracker's recent 30-day avg "
            f"({recent_30d_p:.2f}p, latest {latest_tracker_unit_p:.2f}p) is already at/above "
            f"the {best_fixed.breakeven_tracker_unit_p:.2f}p/kWh break-even (after Tracker's "
            f"higher standing charge), leaving virtually no buffer if wholesale stays elevated "
            f"into a +{cap_increase_pct:.0f}% Jan cap.{expiry_note}"
        )

    if best_fixed.headroom_p <= 1.2:
        return (
            f"Tight margin — consider switching to {best_fixed.benchmark_name} "
            f"(£{best_fixed.benchmark_annual_cost_gbp:,.0f}/yr) for downside protection. "
            f"Tracker needs to average below {best_fixed.breakeven_tracker_unit_p:.2f}p/kWh "
            f"(usage-weighted) over the next 12 months to beat Fixed, only "
            f"+{best_fixed.headroom_p:.2f}p above its recent 30-day average ({recent_30d_p:.2f}p; "
            f"latest {latest_tracker_unit_p:.2f}p). With a +{cap_increase_pct:.0f}% Jan cap "
            f"rise and peak winter heating ahead, risk/reward tilts toward fixing.{expiry_note}"
        )

    return (
        f"Staying on Gas Tracker still has meaningful headroom (+{best_fixed.headroom_p:.2f}p/kWh "
        f"below the {best_fixed.breakeven_tracker_unit_p:.2f}p/kWh break-even vs "
        f"{best_fixed.benchmark_name}), though monitor winter spikes closely.{expiry_note}"
    )


def _is_iog_static_offpeak(ts: datetime) -> bool:
    minute_of_day = ts.astimezone(UTC).hour * 60 + ts.astimezone(UTC).minute
    return minute_of_day >= IOG_OFFPEAK_START_MIN or minute_of_day < IOG_OFFPEAK_END_MIN


def summarize_electricity(
    account: Account,
    electricity_intervals: list[ConsumptionInterval],
    electricity_tariffs: list[TariffSeries],
    *,
    window_days: int = 365,
) -> ElectricitySummaryReport:
    """Summarize trailing electricity consumption and static-window tariff costs."""
    prop = select_active_property(account.properties)
    import_mps = [mp for mp in prop.electricity_meter_points if not mp.is_export]
    if not import_mps:
        msg = "No import electricity meter points found on active property."
        raise ValueError(msg)

    elec_mp = import_mps[0]
    windowed = slice_trailing_window(electricity_intervals, window_days=window_days)
    if not windowed:
        msg = "No electricity consumption intervals available in cache."
        raise ValueError(msg)

    period_start = windowed[0].interval_start
    period_end = windowed[-1].interval_end
    current_ag = _active_agreement(elec_mp.agreements, period_end)

    month_total: dict[str, float] = defaultdict(float)
    month_offpeak: dict[str, float] = defaultdict(float)

    for item in windowed:
        month_key = item.interval_start.astimezone(UTC).strftime("%Y-%m")
        month_total[month_key] += item.consumption
        if _is_iog_static_offpeak(item.interval_start):
            month_offpeak[month_key] += item.consumption

    total_kwh = sum(month_total.values())
    offpeak_kwh = sum(month_offpeak.values())
    daytime_kwh = total_kwh - offpeak_kwh
    offpeak_share_pct = (offpeak_kwh / total_kwh * 100.0) if total_kwh > 0 else 0.0

    monthly_usage = [
        ElectricityMonthlyUsage(
            month=m,
            total_kwh=month_total[m],
            offpeak_kwh=month_offpeak[m],
            daytime_kwh=month_total[m] - month_offpeak[m],
            offpeak_share_pct=(
                (month_offpeak[m] / month_total[m] * 100.0) if month_total[m] > 0 else 0.0
            ),
        )
        for m in sorted(month_total.keys())
    ]

    # Static replay on standard single-register tariffs that actually have unit rate series
    replays: list[TariffReplayResult] = []
    for tariff in sorted(electricity_tariffs, key=lambda t: t.tariff_code):
        if not tariff.unit_rates:
            continue
        code_upper = tariff.product_code.upper()
        # Keep key comparison tariffs clean and readable
        if code_upper.startswith(
            ("VAR-", "OE-FIX-", "AGILE-", "GO-VAR-", "INTELLI-VAR-", "INTELLI-FIX-")
        ):
            replays.append(
                replay_tariff(
                    windowed,
                    tariff,
                    label=f"{tariff.display_name} ({tariff.product_code})",
                    allow_fallback_edge_rate=not tariff.is_variable,
                )
            )
    replays.sort(key=lambda r: r.total_cost_gbp)

    caveat = (
        "Intelligent Octopus Go (IOG) dynamic daytime smart-charging slots are NOT exposed via "
        "the Octopus REST API. Actual IOG bills are lower than the static 23:30-05:30 off-peak "
        "simulation because extra daytime EV dispatch windows discount the entire house load. "
        "Your active IOG-SMB tariff also uses Octopus's 4-rate EV billing structure."
    )

    return ElectricitySummaryReport(
        period_start=period_start,
        period_end=period_end,
        total_kwh=total_kwh,
        offpeak_kwh=offpeak_kwh,
        daytime_kwh=daytime_kwh,
        offpeak_share_pct=offpeak_share_pct,
        current_agreement=current_ag,
        monthly_usage=monthly_usage,
        static_replays=replays,
        caveat=caveat,
    )
