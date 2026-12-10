"""Rich terminal formatting and Markdown/JSON report serialization."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from octopus_tracker.simulator import ElectricitySummaryReport, GasAnalysisReport


def print_gas_report(console: Console, report: GasAnalysisReport) -> None:
    """Render the gas analysis tables and recommendation to the terminal."""
    coverage_pct = (
        (report.interval_count / report.expected_intervals) * 100.0
        if report.expected_intervals > 0
        else 0.0
    )
    unit_note = (
        f"{report.raw_total:,.1f} m³ -> {report.total_kwh:,.1f} kWh (CV={report.calorific_value})"
        if report.detected_raw_unit == "m3"
        else f"{report.total_kwh:,.1f} kWh (reported directly in kWh)"
    )

    ag_str = "None"
    if report.current_agreement is not None:
        exp = (
            str(report.current_agreement.valid_to.date())
            if report.current_agreement.valid_to
            else "Open"
        )
        ag_str = f"{report.current_agreement.tariff_code} (expires {exp})"

    console.print(
        Panel.fit(
            f"[bold]Window:[/bold] {report.period_start.date()} -> {report.period_end.date()} "
            f"({report.interval_count:,} half-hours, {coverage_pct:.1f}% coverage)\n"
            f"[bold]Gas Consumption:[/bold] {unit_note}\n"
            f"[bold]Active Agreement:[/bold] {ag_str}\n"
            f"[bold]Tracker Unit Rate:[/bold] Latest {report.latest_tracker_unit_p:.2f}p | "
            f"30d avg {report.recent_30d_tracker_avg_p:.2f}p | "
            f"90d avg {report.recent_90d_tracker_avg_p:.2f}p | "
            f"SC {report.latest_tracker_sc_p:.2f}p/day\n"
            f"[bold]Days Tracker > Flexible:[/bold] {report.days_tracker_exceeded_flexible}/"
            f"{report.total_compared_days} days",
            title="[bold cyan]Gas Usage & Current Tracker Snapshot[/bold cyan]",
        )
    )

    # Historical replay table
    hist_table = Table(title="1. Historical Gas Replay (Past 12 Months)")
    hist_table.add_column("Tariff")
    hist_table.add_column("Unit (£)", justify="right")
    hist_table.add_column("Standing (£)", justify="right")
    hist_table.add_column("Total (£)", justify="right", style="bold")
    hist_table.add_column("Weighted p/kWh", justify="right")
    hist_table.add_column("Unweighted p/kWh", justify="right")
    hist_table.add_column("Avg SC (p/d)", justify="right")

    for row in report.historical_replays:
        hist_table.add_row(
            row.label,
            f"£{row.unit_cost_gbp:,.2f}",
            f"£{row.standing_cost_gbp:,.2f}",
            f"£{row.total_cost_gbp:,.2f}",
            f"{row.weighted_unit_rate_p:.2f}p",
            f"{row.mean_unit_rate_p:.2f}p",
            f"{row.mean_standing_charge_p:.2f}p",
        )
    console.print(hist_table)

    # Forward scenarios table
    fwd_table = Table(
        title=(
            f"2. Forward 12-Month Gas Scenarios "
            f"(+{report.cap_increase_pct:.0f}% Jan Price Cap Baseline)"
        )
    )
    fwd_table.add_column("Scenario / Tariff")
    fwd_table.add_column("Assumed Unit", justify="right")
    fwd_table.add_column("SC (p/d)", justify="right")
    fwd_table.add_column("12m Total (£)", justify="right", style="bold")
    fwd_table.add_column("vs Best Fixed", justify="right")
    fwd_table.add_column("Exit Fee", justify="right")
    fwd_table.add_column("Notes")

    for row in report.forward_scenarios:
        delta = row.delta_vs_best_fixed_gbp
        delta_str = f"{delta:+,.0f}" if abs(delta) >= 0.5 else "Baseline"
        style = "green" if delta < -5 else ("red" if delta > 5 else "yellow")
        fwd_table.add_row(
            row.name,
            f"{row.assumed_weighted_unit_p:.2f}p",
            f"{row.standing_charge_p_day:.2f}p",
            f"£{row.total_cost_gbp:,.2f}",
            f"[{style}]£{delta_str}[/{style}]" if delta_str != "Baseline" else delta_str,
            f"£{row.exit_fee_gbp:.0f}",
            row.notes,
        )
    console.print(fwd_table)

    # Break-even table
    if report.breakevens:
        be_table = Table(title="3. Gas Tracker Break-Even Unit Rates (Next 12 Months)")
        be_table.add_column("Benchmark Tariff")
        be_table.add_column("Benchmark Annual", justify="right")
        be_table.add_column("Tracker Break-Even", justify="right", style="bold")
        be_table.add_column("Tracker 30d Avg", justify="right")
        be_table.add_column("Headroom (BE - 30d)", justify="right")

        for be in report.breakevens:
            hr_style = (
                "green" if be.headroom_p > 1.0 else ("yellow" if be.headroom_p > 0 else "red")
            )
            be_table.add_row(
                be.benchmark_name,
                f"£{be.benchmark_annual_cost_gbp:,.2f}",
                f"{be.breakeven_tracker_unit_p:.2f}p/kWh",
                f"{be.recent_30d_tracker_unit_p:.2f}p/kWh",
                f"[{hr_style}]{be.headroom_p:+.2f}p/kWh[/{hr_style}]",
            )
        console.print(be_table)

    console.print(
        Panel(
            report.recommendation_summary
            + "\n\n[dim]Contract notes: Leaving Octopus Tracker triggers a 9-month lockout "
            "before you can rejoin Tracker. Fixed tariffs lock in your unit rate and lower "
            "standing charge immediately, with an early exit fee if leaving early.[/dim]",
            title="[bold green]Gas Decision Summary[/bold green]",
        )
    )


def print_electricity_report(console: Console, report: ElectricitySummaryReport) -> None:
    """Render the electricity summary and static tariff comparison to the terminal."""
    ag_str = "None"
    if report.current_agreement is not None:
        exp = (
            str(report.current_agreement.valid_to.date())
            if report.current_agreement.valid_to
            else "Open"
        )
        ag_str = f"{report.current_agreement.tariff_code} (expires {exp})"

    console.print(
        Panel.fit(
            f"[bold]Window:[/bold] {report.period_start.date()} -> {report.period_end.date()}\n"
            f"[bold]Total Usage:[/bold] {report.total_kwh:,.1f} kWh\n"
            f"[bold]Static Off-Peak (23:30-05:30):[/bold] {report.offpeak_kwh:,.1f} kWh "
            f"({report.offpeak_share_pct:.1f}%)\n"
            f"[bold]Daytime (05:30-23:30):[/bold] {report.daytime_kwh:,.1f} kWh "
            f"({100.0 - report.offpeak_share_pct:.1f}%)\n"
            f"[bold]Active Agreement:[/bold] {ag_str}",
            title="[bold magenta]Electricity Overview (Intelligent Octopus Go)[/bold magenta]",
        )
    )

    if report.static_replays:
        table = Table(title="Electricity Historical Replay (Static Rates Only)")
        table.add_column("Tariff")
        table.add_column("Unit (£)", justify="right")
        table.add_column("Standing (£)", justify="right")
        table.add_column("Total (£)", justify="right", style="bold")
        table.add_column("Weighted p/kWh", justify="right")
        table.add_column("Missing Slots", justify="right")

        for row in report.static_replays:
            table.add_row(
                row.label,
                f"£{row.unit_cost_gbp:,.2f}",
                f"£{row.standing_cost_gbp:,.2f}",
                f"£{row.total_cost_gbp:,.2f}",
                f"{row.weighted_unit_rate_p:.2f}p",
                str(row.missing_rate_intervals),
            )
        console.print(table)

    console.print(f"[yellow]Note:[/yellow] {report.caveat}")


def write_markdown_report(
    gas_report: GasAnalysisReport,
    elec_report: ElectricitySummaryReport | None,
    chart_paths: list[Path],
    output_path: Path,
) -> Path:
    """Write a complete Markdown summary report under `data/reports/`."""
    lines: list[str] = [
        "# Octopus Energy Tariff Analysis Report",
        "",
        f"**Period:** {gas_report.period_start.date()} to {gas_report.period_end.date()}",
        "",
        "## Gas Decision Summary",
        "",
        gas_report.recommendation_summary,
        "",
        f"- **Gas Consumption:** {gas_report.total_kwh:,.1f} kWh "
        f"(raw {gas_report.raw_total:,.1f} {gas_report.detected_raw_unit}, "
        f"CV={gas_report.calorific_value})",
        f"- **Latest Tracker Unit Rate:** {gas_report.latest_tracker_unit_p:.2f} p/kWh "
        f"(30d avg: {gas_report.recent_30d_tracker_avg_p:.2f}p, "
        f"90d avg: {gas_report.recent_90d_tracker_avg_p:.2f}p)",
        f"- **Tracker Standing Charge:** {gas_report.latest_tracker_sc_p:.2f} p/day",
        f"- **Days Tracker > Flexible (past 12m):** "
        f"{gas_report.days_tracker_exceeded_flexible}/{gas_report.total_compared_days}",
        "",
        "## 1. Historical Gas Replay (Past 12 Months)",
        "",
        "| Tariff | Unit (£) | Standing (£) | Total (£) | Weighted p/kWh | Unweighted p/kWh |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in gas_report.historical_replays:
        lines.append(
            f"| {row.label} | £{row.unit_cost_gbp:,.2f} | £{row.standing_cost_gbp:,.2f} | "
            f"**£{row.total_cost_gbp:,.2f}** | {row.weighted_unit_rate_p:.2f}p | "
            f"{row.mean_unit_rate_p:.2f}p |"
        )

    actual_replay = next(
        (r for r in gas_report.historical_replays if r.label.startswith("Actual Paid")),
        None,
    )
    flex_replay = next(
        (r for r in gas_report.historical_replays if "VAR-" in r.tariff_code.upper()),
        None,
    )
    if actual_replay is not None and flex_replay is not None:
        flex_by_month = {m.month: m for m in flex_replay.monthly}
        lines.extend(
            [
                "",
                "### Monthly Historical Breakdown (Actual Tracker vs Flexible)",
                "",
                (
                    "| Month | kWh | Actual (£) | Flexible (£) | Diff (£) | "
                    "Actual p/kWh | Flexible p/kWh |"
                ),
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for m in actual_replay.monthly:
            fm = flex_by_month.get(m.month)
            if fm is None:
                continue
            diff = m.total_cost_gbp - fm.total_cost_gbp
            lines.append(
                f"| {m.month} | {m.kwh:,.0f} | £{m.total_cost_gbp:,.2f} | "
                f"£{fm.total_cost_gbp:,.2f} | £{diff:+,.2f} | "
                f"{m.weighted_unit_p:.2f}p | {fm.weighted_unit_p:.2f}p |"
            )

    lines.extend(
        [
            "",
            f"## 2. Forward 12-Month Gas Scenarios (+{gas_report.cap_increase_pct:.0f}% Jan Cap)",
            "",
            (
                "| Scenario / Tariff | Weighted Unit | SC (p/d) | 12m Total (£) | "
                "vs Best Fixed | Exit Fee | Notes |"
            ),
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for row in gas_report.forward_scenarios:
        delta = (
            f"£{row.delta_vs_best_fixed_gbp:+,.0f}"
            if abs(row.delta_vs_best_fixed_gbp) >= 0.5
            else "Baseline"
        )
        lines.append(
            f"| {row.name} | {row.assumed_weighted_unit_p:.2f}p | "
            f"{row.standing_charge_p_day:.2f}p | **£{row.total_cost_gbp:,.2f}** | "
            f"{delta} | £{row.exit_fee_gbp:.0f} | {row.notes} |"
        )

    lines.extend(
        [
            "",
            "## 3. Tracker Break-Even Rates",
            "",
            "| Benchmark | Annual Cost | Tracker Break-Even | Tracker 30d Avg | Headroom |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for be in gas_report.breakevens:
        lines.append(
            f"| {be.benchmark_name} | £{be.benchmark_annual_cost_gbp:,.2f} | "
            f"**{be.breakeven_tracker_unit_p:.2f}p/kWh** | "
            f"{be.recent_30d_tracker_unit_p:.2f}p/kWh | {be.headroom_p:+.2f}p/kWh |"
        )

    if elec_report is not None:
        lines.extend(
            [
                "",
                "## 4. Electricity Overview (Intelligent Octopus Go)",
                "",
                f"- **Total Usage:** {elec_report.total_kwh:,.1f} kWh",
                f"- **Static Off-Peak (23:30-05:30):** {elec_report.offpeak_kwh:,.1f} kWh "
                f"({elec_report.offpeak_share_pct:.1f}%)",
                f"- **Daytime (05:30-23:30):** {elec_report.daytime_kwh:,.1f} kWh "
                f"({100.0 - elec_report.offpeak_share_pct:.1f}%)",
                f"- **Caveat:** {elec_report.caveat}",
                "",
                "| Tariff (Static Replay) | Unit (£) | Standing (£) | Total (£) | Weighted p/kWh |",
                "| --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for row in elec_report.static_replays:
            lines.append(
                f"| {row.label} | £{row.unit_cost_gbp:,.2f} | £{row.standing_cost_gbp:,.2f} | "
                f"£{row.total_cost_gbp:,.2f} | {row.weighted_unit_rate_p:.2f}p |"
            )

    if chart_paths:
        lines.extend(["", "## Generated Charts", ""])
        for chart_path in chart_paths:
            lines.append(f"- `{chart_path}`")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_path


def write_json_summary(
    gas_report: GasAnalysisReport,
    elec_report: ElectricitySummaryReport | None,
    output_path: Path,
) -> Path:
    """Persist structured JSON analysis outputs under `data/reports/`."""
    payload = {
        "gas": asdict(gas_report),
        "electricity": asdict(elec_report) if elec_report is not None else None,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    return output_path
