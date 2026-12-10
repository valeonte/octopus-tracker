"""Static matplotlib chart generation for gas and electricity tariff reports."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt

from octopus_tracker.models import TariffSeries
from octopus_tracker.simulator import (
    ElectricitySummaryReport,
    GasAnalysisReport,
    TariffReplayResult,
)


def _daily_points(
    series: TariffSeries,
    start: datetime,
    end: datetime,
) -> tuple[list[float], list[float]]:
    dts: list[datetime] = []
    ys: list[float] = []
    for rate in sorted(series.unit_rates, key=lambda r: r.valid_from):
        ts = rate.valid_from.astimezone(UTC)
        rate_end = rate.valid_to.astimezone(UTC) if rate.valid_to is not None else None
        overlaps = ts <= end and (rate_end is None or rate_end > start)
        if overlaps:
            dts.append(max(ts, start))
            ys.append(rate.value_inc_vat)
    if dts and dts[-1] < end:
        dts.append(end)
        ys.append(ys[-1])
    xs = [float(mdates.date2num(dt)) for dt in dts]
    return xs, ys


def plot_gas_rates_history(
    report: GasAnalysisReport,
    gas_tariffs: list[TariffSeries],
    output_path: Path,
) -> Path:
    """Plot historical daily Gas Tracker rates vs Flexible and live Fixed benchmarks."""
    fig, ax = plt.subplots(figsize=(11, 5.2), dpi=140)

    start = report.period_start.astimezone(UTC)
    end = report.period_end.astimezone(UTC)

    tracker_colors = ["#1f77b4", "#7f7f7f", "#9467bd"]
    tracker_idx = 0
    for tariff in sorted(gas_tariffs, key=lambda t: t.tariff_code):
        if tariff.is_tracker and tariff.unit_rates:
            xs, ys = _daily_points(tariff, start, end)
            is_current = (
                report.current_agreement is not None
                and tariff.tariff_code == report.current_agreement.tariff_code
            )
            ax.plot(
                xs,
                ys,
                label=f"{tariff.product_code}" + (" (current)" if is_current else ""),
                color=tracker_colors[tracker_idx % len(tracker_colors)],
                linewidth=2.0 if is_current else 1.3,
                alpha=0.95 if is_current else 0.7,
            )
            tracker_idx += 1
        elif tariff.product_code.upper().startswith("VAR-") and tariff.unit_rates:
            xs, ys = _daily_points(tariff, start, end)
            ax.step(
                xs,
                ys,
                where="post",
                label=f"Flexible ({tariff.product_code})",
                color="#2ca02c",
                linewidth=2.2,
            )

    # Horizontal benchmark lines for live Fixed plans & projected Jan cap Flexible
    fixed_styles = [("#d62728", "--"), ("#ff7f0e", "-.")]
    f_idx = 0
    for scenario in report.forward_scenarios:
        if scenario.category == "fixed":
            color, style = fixed_styles[f_idx % len(fixed_styles)]
            ax.axhline(
                scenario.assumed_weighted_unit_p,
                color=color,
                linestyle=style,
                linewidth=1.6,
                label=f"{scenario.name}: {scenario.assumed_weighted_unit_p:.2f}p",
            )
            f_idx += 1

    # Projected +cap_increase_pct Flexible rate line
    flex_tariff = next(
        (t for t in gas_tariffs if t.product_code.upper().startswith("VAR-") and t.unit_rates),
        None,
    )
    if flex_tariff is not None:
        proj_flex = flex_tariff.unit_rates[-1].value_inc_vat * (
            1.0 + report.cap_increase_pct / 100.0
        )
        ax.axhline(
            proj_flex,
            color="#8c564b",
            linestyle=":",
            linewidth=1.8,
            label=f"Projected Jan Flexible (+{report.cap_increase_pct:.0f}%): {proj_flex:.2f}p",
        )

    ax.set_title("Historical Gas Unit Rates (inc. VAT) vs Live Fixed & Projected Jan Cap")
    ax.set_ylabel("Unit Rate (p/kWh inc. VAT)")
    ax.set_xlabel("Date")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
    ax.xaxis.set_major_locator(mdates.MonthLocator(interval=2))
    ax.grid(True, linestyle="--", alpha=0.35)
    ax.legend(loc="upper left", fontsize=8.5, framealpha=0.92)
    fig.autofmt_xdate()
    fig.tight_layout()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path)
    plt.close(fig)
    return output_path


def plot_gas_monthly_costs(
    report: GasAnalysisReport,
    output_path: Path,
) -> Path:
    """Plot monthly gas spend (Actual Tracker vs Flexible) and monthly usage / savings."""
    actual: TariffReplayResult | None = next(
        (r for r in report.historical_replays if r.label.startswith("Actual Paid")),
        report.historical_replays[0] if report.historical_replays else None,
    )
    flexible: TariffReplayResult | None = next(
        (r for r in report.historical_replays if "VAR-" in r.tariff_code.upper()),
        None,
    )

    if actual is None:
        msg = "No historical replay available for monthly gas chart."
        raise ValueError(msg)

    months = [row.month for row in actual.monthly]
    actual_costs = [row.total_cost_gbp for row in actual.monthly]
    kwhs = [row.kwh for row in actual.monthly]
    flex_by_month = {row.month: row.total_cost_gbp for row in flexible.monthly} if flexible else {}
    flex_costs = [flex_by_month.get(m, 0.0) for m in months]
    savings = [f - a for a, f in zip(actual_costs, flex_costs, strict=True)]

    fig, (ax1, ax2) = plt.subplots(
        2,
        1,
        figsize=(11, 7.2),
        dpi=140,
        sharex=True,
        gridspec_kw={"height_ratios": [1.3, 1.0]},
    )

    x = list(range(len(months)))
    width = 0.38

    ax1.bar(
        [i - width / 2 for i in x],
        actual_costs,
        width=width,
        label="Actual (Tracker)",
        color="#1f77b4",
    )
    if flexible is not None:
        ax1.bar(
            [i + width / 2 for i in x],
            flex_costs,
            width=width,
            label="Flexible Octopus",
            color="#2ca02c",
            alpha=0.85,
        )
    ax1.set_title("Monthly Historical Gas Cost & Seasonal Consumption Profile")
    ax1.set_ylabel("Monthly Cost (£ inc. VAT)")
    ax1.grid(True, axis="y", linestyle="--", alpha=0.35)
    ax1.legend(loc="upper right", fontsize=9)

    # Bottom panel: monthly kWh + savings vs Flexible
    ax2_bars = ax2.bar(x, kwhs, color="#aec7e8", alpha=0.7, label="Gas Usage (kWh)")
    ax2.set_ylabel("Gas Usage (kWh)", color="#1f77b4")
    ax2.grid(True, axis="y", linestyle="--", alpha=0.35)

    if flexible is not None:
        ax2_twin = ax2.twinx()
        colors = ["#2ca02c" if s >= 0 else "#d62728" for s in savings]
        ax2_twin.plot(x, savings, color="#333333", linewidth=1.2, alpha=0.6)
        ax2_twin.scatter(x, savings, c=colors, s=55, zorder=5, label="Tracker Savings vs Flex (£)")
        ax2_twin.axhline(0.0, color="#555555", linestyle="--", linewidth=1.0)
        ax2_twin.set_ylabel("Monthly Savings vs Flexible (£)", color="#333333")
        handles1, labels1 = ax2.get_legend_handles_labels()
        handles2, labels2 = ax2_twin.get_legend_handles_labels()
        ax2.legend(handles1 + handles2, labels1 + labels2, loc="upper right", fontsize=8.5)
    else:
        ax2.legend(handles=[ax2_bars], loc="upper right", fontsize=8.5)

    ax2.set_xticks(x)
    ax2.set_xticklabels(months, rotation=45, ha="right")
    ax2.set_xlabel("Month")
    fig.tight_layout()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path)
    plt.close(fig)
    return output_path


def plot_gas_forward_scenarios(
    report: GasAnalysisReport,
    output_path: Path,
) -> Path:
    """Plot 12-month forward cost scenarios alongside Tracker break-even sensitivity curve."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.5), dpi=140)

    # Left panel: horizontal bar chart of scenarios
    scenarios = report.forward_scenarios
    labels = [s.name for s in scenarios]
    totals = [s.total_cost_gbp for s in scenarios]
    color_map = {"fixed": "#d62728", "flexible": "#2ca02c", "tracker": "#1f77b4"}
    colors = [color_map.get(s.category, "#7f7f7f") for s in scenarios]

    y_pos = list(range(len(scenarios)))
    bars = ax1.barh(y_pos, totals, color=colors, alpha=0.88)
    ax1.set_yticks(y_pos)
    ax1.set_yticklabels(labels, fontsize=8.5)
    ax1.invert_yaxis()
    ax1.set_xlabel("Projected 12-Month Gas Cost (£ inc. VAT)")
    ax1.set_title("Forward 12-Month Cost by Tariff / Scenario")
    ax1.grid(True, axis="x", linestyle="--", alpha=0.35)

    max_val = max(totals) if totals else 1000.0
    ax1.set_xlim(0, max_val * 1.18)
    for bar, total in zip(bars, totals, strict=True):
        ax1.text(
            total + max_val * 0.015,
            bar.get_y() + bar.get_height() / 2,
            f"£{total:,.0f}",
            va="center",
            fontsize=8.5,
            fontweight="bold",
        )

    # Right panel: break-even curve (Annual Cost vs Avg Tracker Unit Rate)
    annual_kwh = report.total_kwh * (365.0 / max(report.window_days, 1))
    if report.historical_replays:
        days_cov = max(report.historical_replays[0].days_covered, 1)
        annual_kwh = report.total_kwh * (365.0 / days_cov)

    sc_annual_gbp = 365.0 * report.latest_tracker_sc_p / 100.0
    unit_grid = [5.5 + i * 0.25 for i in range(31)]  # 5.5p to 13.0p
    tracker_line = [sc_annual_gbp + annual_kwh * u / 100.0 for u in unit_grid]

    ax2.plot(
        unit_grid,
        tracker_line,
        color="#1f77b4",
        linewidth=2.4,
        label=f"Gas Tracker (SC {report.latest_tracker_sc_p:.2f}p/day)",
    )

    bench_styles = [("#d62728", "--"), ("#ff7f0e", "-."), ("#2ca02c", ":"), ("#9467bd", ":")]
    for idx, be in enumerate(report.breakevens[:4]):
        color, style = bench_styles[idx % len(bench_styles)]
        short_label = (
            be.benchmark_name.replace("Octopus ", "")
            .replace("Flexible ", "Flex ")
            .split(" (OE-")[0]
            .strip()
        )
        ax2.axhline(
            be.benchmark_annual_cost_gbp,
            color=color,
            linestyle=style,
            linewidth=1.7,
            label=(
                f"{short_label} (£{be.benchmark_annual_cost_gbp:,.0f}, "
                f"BE {be.breakeven_tracker_unit_p:.2f}p)"
            ),
        )
        ax2.scatter(
            [be.breakeven_tracker_unit_p],
            [be.benchmark_annual_cost_gbp],
            color=color,
            s=45,
            zorder=5,
        )

    if report.recent_30d_tracker_avg_p > 0:
        ax2.axvline(
            report.recent_30d_tracker_avg_p,
            color="#555555",
            linestyle="--",
            linewidth=1.3,
            label=f"Tracker 30d avg ({report.recent_30d_tracker_avg_p:.2f}p)",
        )
    if report.latest_tracker_unit_p > 0:
        ax2.axvline(
            report.latest_tracker_unit_p,
            color="#111111",
            linestyle="-",
            linewidth=1.2,
            alpha=0.7,
            label=f"Tracker latest ({report.latest_tracker_unit_p:.2f}p)",
        )

    ax2.set_title("Tracker Break-Even Sensitivity (Next 12 Months)")
    ax2.set_xlabel("Usage-Weighted Average Tracker Unit Rate (p/kWh)")
    ax2.set_ylabel("Projected Annual Gas Cost (£ inc. VAT)")
    ax2.grid(True, linestyle="--", alpha=0.35)
    ax2.legend(loc="upper left", fontsize=7.8, framealpha=0.92)

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path)
    plt.close(fig)
    return output_path


def plot_electricity_usage_profile(
    report: ElectricitySummaryReport,
    output_path: Path,
) -> Path:
    """Plot monthly electricity consumption split by static off-peak vs daytime."""
    months = [row.month for row in report.monthly_usage]
    offpeak = [row.offpeak_kwh for row in report.monthly_usage]
    daytime = [row.daytime_kwh for row in report.monthly_usage]
    x = list(range(len(months)))

    fig, ax = plt.subplots(figsize=(10.5, 4.8), dpi=140)
    ax.bar(x, offpeak, label="Static Off-Peak (23:30-05:30)", color="#2ca02c", alpha=0.88)
    ax.bar(
        x,
        daytime,
        bottom=offpeak,
        label="Daytime (05:30-23:30, includes dynamic IOG EV slots)",
        color="#1f77b4",
        alpha=0.82,
    )

    ax.set_title(
        f"Monthly Electricity Usage ({report.total_kwh:,.0f} kWh/yr; "
        f"{report.offpeak_share_pct:.1f}% in static 23:30-05:30 window)"
    )
    ax.set_ylabel("Consumption (kWh)")
    ax.set_xlabel("Month")
    ax.set_xticks(x)
    ax.set_xticklabels(months, rotation=45, ha="right")
    ax.grid(True, axis="y", linestyle="--", alpha=0.35)
    ax.legend(loc="upper right", fontsize=8.8)
    fig.tight_layout()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path)
    plt.close(fig)
    return output_path


def generate_all_charts(
    gas_report: GasAnalysisReport,
    gas_tariffs: list[TariffSeries],
    elec_report: ElectricitySummaryReport | None,
    reports_dir: Path,
) -> list[Path]:
    """Generate all static PNG charts under `reports_dir` and return their paths."""
    reports_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = [
        plot_gas_rates_history(gas_report, gas_tariffs, reports_dir / "gas_rates_history.png"),
        plot_gas_monthly_costs(gas_report, reports_dir / "gas_monthly_costs.png"),
        plot_gas_forward_scenarios(gas_report, reports_dir / "gas_forward_scenarios.png"),
    ]
    if elec_report is not None:
        paths.append(
            plot_electricity_usage_profile(
                elec_report,
                reports_dir / "electricity_usage_profile.png",
            )
        )
    return paths
