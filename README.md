# octopus-tracker

A Python CLI and tariff simulation toolkit for **Octopus Energy** customers (UK). It pulls your account details, historical half-hourly gas & electricity consumption, and regional tariff rates via the Octopus Energy REST API v1, caches everything locally under a gitignored `data/` folder, and runs historical replays plus forward 12-month scenario and break-even simulations with static charts.

## Features

- **Local Offline Cache (`data/`):** Fetches and incrementally merges 12+ months of half-hourly gas and electricity usage, account agreements, and regional tariffs into local JSON files so you can iterate on simulations offline.
- **SMETS1 / SMETS2 Gas Normalization:** Automatically detects whether your gas meter reports in **m³** (SMETS2) or **kWh** (SMETS1) and converts volume to energy using standard UK volume correction (`1.02264`) and configurable calorific value (`--calorific-value`, default `39.5`).
- **Historical Tariff Replay:** Replays your exact half-hourly consumption against your stitched historical agreements, different Gas Tracker cohorts (`SILVER-*`), and Flexible Octopus (`VAR-*`), with full monthly breakdowns.
- **Forward 12-Month Scenarios & Break-Even Analysis:** Projects your actual seasonal heating profile forward 12 months to compare live Fixed deals (`OE-FIX-12M-*`, `OE-FIX-18M-*`), Flexible under configurable price cap increases, and Gas Tracker scenarios—computing exact usage-weighted break-even unit rates accounting for standing charge differences.
- **Electricity / Intelligent Octopus Go Summary:** Summarizes annual consumption, static off-peak (`23:30–05:30`) vs daytime share, and static tariff comparisons (clearly noting the REST API caveat for dynamic daytime IOG smart-charging slots).
- **Rich Reports & Charts:** Outputs terminal tables, a Markdown report (`data/reports/analysis_report.md`), a JSON summary (`data/reports/analysis_summary.json`), and headless `matplotlib` PNG charts under `data/reports/`.

## Prerequisites

- [pixi](https://pixi.sh) installed on your machine
- An Octopus Energy API key and account number from your [Octopus Developer Dashboard](https://octopus.energy/dashboard/developer/)

## Setup

```bash
pixi install
```

Export your Octopus credentials in your shell (never commit secrets):

```bash
export OCTOPUS_API_KEY="sk_live_..."
export OCTOPUS_ACCOUNT_NUMBER="A-XXXXXXXX"
export OCTOPUS_BASE_URL="https://api.octopus.energy"  # optional default
```

## Usage

### 1. Sync historical usage and regional tariffs

```bash
pixi run sync --days 400
```

This caches your account, half-hourly consumption, active domestic Octopus products, and recent Tracker (`SILVER-*`) tariffs in `data/` (gitignored).

### 2. Inspect cached account, agreements, and tariffs

```bash
pixi run octopus-tracker status
```

### 3. Run tariff analysis, forward scenarios, and charts (offline)

```bash
pixi run analyze --window-days 365 --cap-increase 20
```

Useful options:
- `--window-days 365` — Trailing historical window to replay and project forward
- `--cap-increase 20` — Expected price cap increase (%) for forward Flexible/Tracker scenarios
- `--gas-unit auto|m3|kwh` — Override gas unit auto-detection
- `--calorific-value 39.5` — Calibrate against the calorific value shown on your gas bill
- `--no-charts` — Skip PNG generation

Generated artifacts are written to `data/reports/`:
- `analysis_report.md`
- `analysis_summary.json`
- `gas_rates_history.png`
- `gas_monthly_costs.png`
- `gas_forward_scenarios.png`
- `electricity_usage_profile.png`

## Development & CI

This repository uses **pixi**, **ruff**, **ty**, and **pytest** (with `>= 90%` branch coverage enforced) and includes a GitHub Actions workflow in `.github/workflows/ci.yml`.

```bash
pixi run check         # Run lint, format-check, typecheck, and pytest
pixi run lint          # ruff check src tests
pixi run format        # ruff format src tests
pixi run typecheck     # ty check src tests
pixi run test          # pytest with branch coverage
```

## Privacy & Security

- All synced account metadata, meter serials, half-hourly usage data, and generated reports live under `data/`, which is gitignored.
- API credentials are loaded strictly from environment variables and masked in object representations.
