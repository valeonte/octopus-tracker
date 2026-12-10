"""Local JSON file cache under data/ for Octopus account, usage, and tariffs."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from octopus_tracker.models import (
    Account,
    ConsumptionInterval,
    FuelType,
    ProductSummary,
    SyncMetadata,
    TariffRate,
    TariffSeries,
)


def _safe_filename(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", value)


def _merge_intervals(
    existing: list[ConsumptionInterval],
    incoming: list[ConsumptionInterval],
) -> list[ConsumptionInterval]:
    by_start = {item.interval_start: item for item in existing}
    for item in incoming:
        by_start[item.interval_start] = item
    return sorted(by_start.values(), key=lambda item: item.interval_start)


def _merge_rates(
    existing: list[TariffRate],
    incoming: list[TariffRate],
) -> list[TariffRate]:
    by_key = {(r.valid_from, r.valid_to, r.payment_method): r for r in existing}
    for rate in incoming:
        by_key[(rate.valid_from, rate.valid_to, rate.payment_method)] = rate
    return sorted(by_key.values(), key=lambda r: r.valid_from)


class LocalCache:
    """Manages gitignored local JSON files storing synced Octopus API data."""

    def __init__(self, data_dir: Path = Path("data")) -> None:
        self.data_dir = data_dir
        self.consumption_dir = data_dir / "consumption"
        self.products_dir = data_dir / "products"
        self.tariffs_dir = data_dir / "tariffs"
        self.reports_dir = data_dir / "reports"

    def ensure_dirs(self) -> None:
        for directory in (
            self.data_dir,
            self.consumption_dir,
            self.products_dir,
            self.tariffs_dir,
            self.reports_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def _write_json(self, path: Path, payload: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")

    def _read_json(self, path: Path) -> Any:
        return json.loads(path.read_text(encoding="utf-8"))

    # --- Account ---

    @property
    def account_path(self) -> Path:
        return self.data_dir / "account.json"

    def save_account(self, account: Account) -> Path:
        self.ensure_dirs()
        self._write_json(self.account_path, account.model_dump(mode="json"))
        return self.account_path

    def load_account(self) -> Account:
        if not self.account_path.exists():
            msg = (
                f"No cached account found at {self.account_path}. Run `octopus-tracker sync` first."
            )
            raise FileNotFoundError(msg)
        return Account.model_validate(self._read_json(self.account_path))

    # --- Sync metadata ---

    @property
    def sync_meta_path(self) -> Path:
        return self.data_dir / "sync_meta.json"

    def save_sync_meta(self, meta: SyncMetadata) -> Path:
        self.ensure_dirs()
        self._write_json(self.sync_meta_path, meta.model_dump(mode="json"))
        return self.sync_meta_path

    def load_sync_meta(self) -> SyncMetadata | None:
        if not self.sync_meta_path.exists():
            return None
        return SyncMetadata.model_validate(self._read_json(self.sync_meta_path))

    # --- Consumption ---

    def consumption_path(self, fuel: FuelType, meter_point: str, serial: str) -> Path:
        filename = f"{fuel}_{_safe_filename(meter_point)}_{_safe_filename(serial)}.json"
        return self.consumption_dir / filename

    def save_consumption(
        self,
        fuel: FuelType,
        meter_point: str,
        serial: str,
        intervals: list[ConsumptionInterval],
        *,
        merge: bool = True,
    ) -> list[ConsumptionInterval]:
        self.ensure_dirs()
        path = self.consumption_path(fuel, meter_point, serial)
        combined = intervals
        if merge and path.exists():
            existing = self.load_consumption(fuel, meter_point, serial)
            combined = _merge_intervals(existing, intervals)
        self._write_json(path, [item.model_dump(mode="json") for item in combined])
        return combined

    def load_consumption(
        self,
        fuel: FuelType,
        meter_point: str,
        serial: str,
    ) -> list[ConsumptionInterval]:
        path = self.consumption_path(fuel, meter_point, serial)
        if not path.exists():
            return []
        raw = self._read_json(path)
        intervals = [ConsumptionInterval.model_validate(item) for item in raw]
        return sorted(intervals, key=lambda item: item.interval_start)

    # --- Products ---

    @property
    def product_catalog_path(self) -> Path:
        return self.products_dir / "catalog.json"

    def save_products(self, products: list[ProductSummary]) -> Path:
        self.ensure_dirs()
        self._write_json(
            self.product_catalog_path,
            [prod.model_dump(mode="json") for prod in products],
        )
        return self.product_catalog_path

    def load_products(self) -> list[ProductSummary]:
        if not self.product_catalog_path.exists():
            return []
        raw = self._read_json(self.product_catalog_path)
        return [ProductSummary.model_validate(item) for item in raw]

    def product_detail_path(self, product_code: str) -> Path:
        return self.products_dir / f"detail_{_safe_filename(product_code)}.json"

    def save_product_detail(self, product_code: str, detail: dict[str, Any]) -> Path:
        self.ensure_dirs()
        path = self.product_detail_path(product_code)
        self._write_json(path, detail)
        return path

    def load_product_detail(self, product_code: str) -> dict[str, Any] | None:
        path = self.product_detail_path(product_code)
        if not path.exists():
            return None
        payload = self._read_json(path)
        return payload if isinstance(payload, dict) else None

    # --- Tariffs ---

    def tariff_path(self, fuel: FuelType, tariff_code: str) -> Path:
        return self.tariffs_dir / f"{fuel}_{_safe_filename(tariff_code)}.json"

    def save_tariff(self, series: TariffSeries, *, merge: bool = True) -> TariffSeries:
        self.ensure_dirs()
        path = self.tariff_path(series.fuel, series.tariff_code)
        merged_series = series
        if merge and path.exists():
            existing = self.load_tariff(series.fuel, series.tariff_code)
            if existing is not None:
                merged_series = series.model_copy(
                    update={
                        "unit_rates": _merge_rates(existing.unit_rates, series.unit_rates),
                        "standing_charges": _merge_rates(
                            existing.standing_charges,
                            series.standing_charges,
                        ),
                    }
                )
        self._write_json(path, merged_series.model_dump(mode="json"))
        return merged_series

    def load_tariff(self, fuel: FuelType, tariff_code: str) -> TariffSeries | None:
        path = self.tariff_path(fuel, tariff_code)
        if not path.exists():
            return None
        return TariffSeries.model_validate(self._read_json(path))

    def list_tariffs(self, fuel: FuelType | None = None) -> list[TariffSeries]:
        if not self.tariffs_dir.exists():
            return []
        prefix = f"{fuel}_" if fuel else ""
        results: list[TariffSeries] = []
        for path in sorted(self.tariffs_dir.glob(f"{prefix}*.json")):
            results.append(TariffSeries.model_validate(self._read_json(path)))
        return results
