"""Command-line interface for octopus-tracker."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from octopus_tracker.cache import LocalCache
from octopus_tracker.charts import generate_all_charts
from octopus_tracker.client import OctopusClient
from octopus_tracker.config import OctopusConfig
from octopus_tracker.models import ConsumptionInterval
from octopus_tracker.reporting import (
    print_electricity_report,
    print_gas_report,
    write_json_summary,
    write_markdown_report,
)
from octopus_tracker.simulator import analyze_gas, summarize_electricity
from octopus_tracker.sync import sync_all
from octopus_tracker.tariffs import (
    DEFAULT_CALORIFIC_VALUE,
    GasUnitMode,
    select_active_property,
)

app = typer.Typer(
    name="octopus-tracker",
    help="Sync Octopus Energy usage/tariffs and simulate optimal gas & electricity plans.",
    no_args_is_help=True,
)
console = Console()


def _load_merged_gas_consumption(cache: LocalCache) -> list[ConsumptionInterval]:
    account = cache.load_account()
    prop = select_active_property(account.properties)
    by_start: dict[object, ConsumptionInterval] = {}
    for gas_mp in prop.gas_meter_points:
        for meter in gas_mp.meters:
            for item in cache.load_consumption("gas", gas_mp.mprn, meter.serial_number):
                by_start[item.interval_start] = item
    return sorted(by_start.values(), key=lambda item: item.interval_start)


def _load_merged_electricity_consumption(cache: LocalCache) -> list[ConsumptionInterval]:
    account = cache.load_account()
    prop = select_active_property(account.properties)
    by_start: dict[object, ConsumptionInterval] = {}
    for elec_mp in prop.electricity_meter_points:
        if elec_mp.is_export:
            continue
        for meter in elec_mp.meters:
            for item in cache.load_consumption("electricity", elec_mp.mpan, meter.serial_number):
                by_start[item.interval_start] = item
    return sorted(by_start.values(), key=lambda item: item.interval_start)


@app.command()
def sync(
    days: Annotated[
        int,
        typer.Option("--days", min=30, max=1500, help="Number of historical days to fetch."),
    ] = 400,
    data_dir: Annotated[
        Path,
        typer.Option("--data-dir", help="Local gitignored directory for cached API data."),
    ] = Path("data"),
) -> None:
    """Fetch Octopus account, historical usage, and regional tariffs into local cache."""
    config = OctopusConfig.from_env(data_dir=data_dir)
    cache = LocalCache(data_dir=config.data_dir)

    with (
        console.status("[bold cyan]Syncing Octopus Energy account, usage, and tariffs..."),
        OctopusClient(config) as client,
    ):
        report = sync_all(client, cache, days=days)

    console.print(
        f"[green]Sync complete[/green] (region [bold]{report.gsp_region}[/bold], "
        f"{report.period_from.date()} -> {report.period_to.date()})"
    )
    console.print(f"  Gas intervals cached:         {report.gas_intervals:,}")
    console.print(f"  Electricity intervals cached: {report.electricity_intervals:,}")
    console.print(f"  Gas tariffs cached:           {len(report.gas_tariffs_cached)}")
    console.print(f"  Electricity tariffs cached:   {len(report.electricity_tariffs_cached)}")

    if report.warnings:
        console.print(f"[yellow]Warnings ({len(report.warnings)}):[/yellow]")
        for warning in report.warnings[:10]:
            console.print(f"  - {warning}")


@app.command()
def status(
    data_dir: Annotated[
        Path,
        typer.Option("--data-dir", help="Local directory for cached API data."),
    ] = Path("data"),
) -> None:
    """Display summary of locally cached Octopus account, agreements, and tariffs."""
    cache = LocalCache(data_dir=data_dir)
    meta = cache.load_sync_meta()
    if meta is None:
        console.print("[yellow]No cached data yet. Run `octopus-tracker sync` first.[/yellow]")
        raise typer.Exit(code=1)

    account = cache.load_account()
    prop = select_active_property(account.properties)

    console.print(f"[bold]Last synced:[/bold] {meta.synced_at.isoformat()}")
    console.print(
        f"[bold]Window:[/bold]      {meta.period_from.date()} -> {meta.period_to.date()} "
        f"(GSP Region {meta.gsp_region})"
    )

    ag_table = Table(title="Property Tariff Agreements")
    ag_table.add_column("Fuel")
    ag_table.add_column("Tariff Code")
    ag_table.add_column("Valid From")
    ag_table.add_column("Valid To")

    for gas_mp in prop.gas_meter_points:
        for ag in sorted(gas_mp.agreements, key=lambda x: x.valid_from, reverse=True):
            ag_table.add_row(
                "Gas",
                ag.tariff_code,
                str(ag.valid_from.date()),
                str(ag.valid_to.date()) if ag.valid_to else "Active",
            )
    for elec_mp in prop.electricity_meter_points:
        if elec_mp.is_export:
            continue
        for ag in sorted(elec_mp.agreements, key=lambda x: x.valid_from, reverse=True):
            ag_table.add_row(
                "Electricity",
                ag.tariff_code,
                str(ag.valid_from.date()),
                str(ag.valid_to.date()) if ag.valid_to else "Active",
            )
    console.print(ag_table)

    tariffs_table = Table(title="Cached Gas Tariffs")
    tariffs_table.add_column("Tariff Code")
    tariffs_table.add_column("Name")
    tariffs_table.add_column("Latest Unit (p/kWh)", justify="right")
    tariffs_table.add_column("Latest SC (p/day)", justify="right")
    tariffs_table.add_column("Exit Fee (£)", justify="right")
    tariffs_table.add_column("Rate Points", justify="right")

    for series in cache.list_tariffs(fuel="gas"):
        latest_unit = f"{series.unit_rates[-1].value_inc_vat:.2f}" if series.unit_rates else "-"
        latest_sc = (
            f"{series.standing_charges[-1].value_inc_vat:.2f}" if series.standing_charges else "-"
        )
        exit_gbp = f"£{series.exit_fee_inc_vat_pence / 100.0:.0f}"
        tariffs_table.add_row(
            series.tariff_code,
            series.display_name,
            latest_unit,
            latest_sc,
            exit_gbp,
            str(len(series.unit_rates)),
        )
    console.print(tariffs_table)


@app.command()
def analyze(
    window_days: Annotated[
        int,
        typer.Option("--window-days", min=30, max=1500, help="Trailing analysis window in days."),
    ] = 365,
    cap_increase: Annotated[
        float,
        typer.Option(
            "--cap-increase",
            min=0.0,
            max=100.0,
            help="Expected January price cap percentage increase.",
        ),
    ] = 20.0,
    gas_unit: Annotated[
        GasUnitMode,
        typer.Option("--gas-unit", help="Raw gas consumption unit (auto, m3, or kwh)."),
    ] = "auto",
    calorific_value: Annotated[
        float,
        typer.Option(
            "--calorific-value",
            min=37.0,
            max=42.0,
            help="Gas calorific value (MJ/m^3) for SMETS2 m^3 -> kWh conversion.",
        ),
    ] = DEFAULT_CALORIFIC_VALUE,
    charts: Annotated[
        bool,
        typer.Option("--charts/--no-charts", help="Generate static PNG charts in data/reports/."),
    ] = True,
    data_dir: Annotated[
        Path,
        typer.Option("--data-dir", help="Local directory for cached API data."),
    ] = Path("data"),
) -> None:
    """Run historical tariff replay, forward gas scenarios, break-even analysis, and charts."""
    cache = LocalCache(data_dir=data_dir)
    account = cache.load_account()

    gas_intervals = _load_merged_gas_consumption(cache)
    gas_tariffs = cache.list_tariffs(fuel="gas")
    gas_report = analyze_gas(
        account,
        gas_intervals,
        gas_tariffs,
        window_days=window_days,
        gas_unit_mode=gas_unit,
        calorific_value=calorific_value,
        cap_increase_pct=cap_increase,
    )
    print_gas_report(console, gas_report)

    elec_intervals = _load_merged_electricity_consumption(cache)
    elec_tariffs = cache.list_tariffs(fuel="electricity")
    elec_report = (
        summarize_electricity(
            account,
            elec_intervals,
            elec_tariffs,
            window_days=window_days,
        )
        if elec_intervals
        else None
    )
    if elec_report is not None:
        console.print()
        print_electricity_report(console, elec_report)

    chart_paths: list[Path] = []
    if charts:
        chart_paths = generate_all_charts(gas_report, gas_tariffs, elec_report, cache.reports_dir)

    md_path = write_markdown_report(
        gas_report,
        elec_report,
        chart_paths,
        cache.reports_dir / "analysis_report.md",
    )
    json_path = write_json_summary(
        gas_report,
        elec_report,
        cache.reports_dir / "analysis_summary.json",
    )

    console.print()
    console.print(f"[green]Saved Markdown report:[/green] {md_path}")
    console.print(f"[green]Saved JSON summary:[/green]    {json_path}")
    for path in chart_paths:
        console.print(f"[green]Saved chart:[/green]           {path}")
