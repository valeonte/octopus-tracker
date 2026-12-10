# AGENTS.md

## Project Overview

`octopus-tracker` is a Python CLI and simulation toolkit that:

1. Queries the **Octopus Energy REST API v1** for the user's account, meter points, historical half-hourly gas & electricity consumption (12+ months), and regional tariff rates.
2. Caches all API responses locally under the gitignored `data/` directory so offline analysis and simulations can run repeatedly without hitting the API.
3. Replays historical usage against past and current tariffs, and runs **forward 12-month scenario & break-even simulations** (with static matplotlib charts and Markdown/JSON reports under `data/reports/`) to determine the optimal tariff—especially evaluating **Gas Tracker vs Fixed/Flexible** ahead of price cap changes.

## Secrets & Security Rules (CRITICAL)

- **NEVER read, print, log, or commit `~/.config/secrets/export_env.sh`.**
- To run live API commands (`sync`), load credentials in the shell with:
  ```bash
  source ~/.config/secrets/export_env.sh
  ```
- Expected environment variables:
  - `OCTOPUS_API_KEY` (note: `config.py` also falls back to `OCTOPUS_AP_KEI` if present)
  - `OCTOPUS_BASE_URL` (defaults to `https://api.octopus.energy`; normalized so `/v1` is not duplicated)
  - `OCTOPUS_ACCOUNT_NUMBER`
- **NEVER commit anything inside `data/`** — it is gitignored because it contains personal account numbers, meter serials, address/postcode, and half-hourly home occupancy/usage data.

## Environment & Tooling

This repository uses **pixi** configured in `pyproject.toml` (`[tool.pixi.*]`).

Common commands:

```bash
pixi install                 # Create/update environment from pixi.lock
pixi run check               # Run lint, format-check, typecheck, and pytest
pixi run lint                # ruff check src tests
pixi run format              # ruff format src tests
pixi run format-check        # ruff format --check src tests
pixi run typecheck           # ty check src tests
pixi run test                # pytest
```

CLI usage (once secrets are sourced for `sync`; `status` and `analyze` work offline from `data/`):

```bash
source ~/.config/secrets/export_env.sh
pixi run sync --days 400
pixi run octopus-tracker status
pixi run analyze --window-days 365 --cap-increase 20
```

## Architecture

- `src/octopus_tracker/config.py`: Env var loading, URL normalization, secret-safe repr.
- `src/octopus_tracker/models.py`: Pydantic v2 models for Octopus REST API v1 payloads and cached series.
- `src/octopus_tracker/client.py`: `httpx` REST client with Basic Auth, pagination, and retry/backoff.
- `src/octopus_tracker/tariffs.py`: Tariff code parsing, GSP region inference, Direct Debit rate filtering, SMETS1/SMETS2 gas unit detection & m³ → kWh conversion.
- `src/octopus_tracker/cache.py`: Gitignored local JSON cache under `data/` with incremental deduplicated merging.
- `src/octopus_tracker/sync.py`: Orchestrates fetching account, consumption, active Octopus catalog (`OE-FIX-*`, `VAR-*`, `IOG-*`, etc.), and recent `SILVER-*` Tracker products.
- `src/octopus_tracker/simulator.py`: Historical replay (single tariff & stitched agreements), forward 12-month gas scenario modeling, break-even Tracker unit rate math, and electricity overview.
- `src/octopus_tracker/charts.py`: Headless `matplotlib` (`Agg`) PNG chart generation saved to `data/reports/`.
- `src/octopus_tracker/reporting.py`: Rich terminal tables + Markdown (`data/reports/analysis_report.md`) and JSON (`data/reports/analysis_summary.json`) reports.
- `src/octopus_tracker/cli.py`: Typer CLI entry point (`sync`, `status`, `analyze`).

## Domain & Octopus API Quirks to Remember

1. **Gas units (SMETS2 vs SMETS1):** SMETS2 gas meters report half-hourly consumption in **m³** via the Octopus REST API, while SMETS1 meters report in **kWh**. `tariffs.py` auto-detects m³ vs kWh (comparing annualized volume against `consumption_standard` and serial prefix) and converts via `m³ × 1.02264 × CV / 3.6` (default `CV = 39.5`, overrideable with `--calorific-value` and `--gas-unit`).
2. **Gas Tracker contract nuances:**
   - Different `SILVER-*` Tracker cohorts have different formulas **and** different standing charges (e.g., `SILVER-25-09-02` carries a higher standing charge than `SILVER-24-12-31` and Fixed/Flexible). Break-even comparisons MUST account for standing charge deltas, not just unit rates.
   - Leaving Tracker triggers Octopus's **9-month re-entry lockout** before you can rejoin Tracker.
   - Check the active agreement's `valid_to` expiry date before assuming indefinite continuation.
3. **Intelligent Octopus Go (IOG) electricity caveat:**
   - The standard REST API only exposes static off-peak windows (23:30–05:30), NOT dynamic daytime smart-charging dispatch slots that discount the whole house load.
   - Newer `IOG-SMB-*` tariffs use `four_rate_ev_electricity_tariffs` (smart meter billing) rather than `single_register_electricity_tariffs`.
   - Future v2 work can optionally add Octopus GraphQL (`completedDispatches` / billed statements) for exact IOG modeling.
4. **Payment-method rate splits:** Many tariffs return separate `DIRECT_DEBIT` and `NON_DIRECT_DEBIT` rate entries, while Tracker/Agile use `payment_method: null`. Always filter via `filter_direct_debit_rates`.

## CI

GitHub Actions (`.github/workflows/ci.yml`) runs `ruff check`, `ruff format --check`, `ty check`, and `pytest` (with branch coverage enforced at `>= 90%`) via `pixi`. Always ensure `pixi run check` passes before finishing work.
