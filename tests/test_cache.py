"""Tests for LocalCache persistence and incremental merging."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from octopus_tracker.cache import LocalCache
from octopus_tracker.models import (
    Account,
    ConsumptionInterval,
    ProductSummary,
    SyncMetadata,
    TariffRate,
    TariffSeries,
)


def test_cache_account_and_sync_meta(tmp_path: Path) -> None:
    cache = LocalCache(data_dir=tmp_path)

    with pytest.raises(FileNotFoundError, match="No cached account"):
        cache.load_account()
    assert cache.load_sync_meta() is None
    assert cache.list_tariffs() == []
    assert cache.load_products() == []
    assert cache.load_product_detail("MISSING") is None
    assert cache.load_tariff("gas", "MISSING") is None
    assert cache.load_consumption("gas", "123", "S1") == []

    account = Account(number="A-TEST0001", properties=[])
    cache.save_account(account)
    assert cache.load_account().number == "A-TEST0001"

    meta = SyncMetadata(
        synced_at=datetime(2026, 12, 10, tzinfo=UTC),
        period_from=datetime(2025, 11, 5, tzinfo=UTC),
        period_to=datetime(2026, 12, 10, tzinfo=UTC),
        gsp_region="J",
        cached_tariffs=["G-1R-VAR-22-11-01-J"],
    )
    cache.save_sync_meta(meta)
    loaded_meta = cache.load_sync_meta()
    assert loaded_meta is not None
    assert loaded_meta.gsp_region == "J"


def test_cache_products_and_details(tmp_path: Path) -> None:
    cache = LocalCache(data_dir=tmp_path)
    products = [
        ProductSummary(code="VAR-22-11-01", display_name="Flexible Octopus", is_variable=True)
    ]
    cache.save_products(products)
    loaded = cache.load_products()
    assert len(loaded) == 1
    assert loaded[0].code == "VAR-22-11-01"

    cache.save_product_detail("VAR-22-11-01", {"code": "VAR-22-11-01", "term": None})
    detail = cache.load_product_detail("VAR-22-11-01")
    assert detail == {"code": "VAR-22-11-01", "term": None}


def test_cache_merges_and_deduplicates_consumption(tmp_path: Path) -> None:
    cache = LocalCache(data_dir=tmp_path)
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    t1 = datetime(2026, 1, 1, 0, 30, tzinfo=UTC)
    t2 = datetime(2026, 1, 1, 1, 0, tzinfo=UTC)

    cache.save_consumption(
        "gas",
        "12345",
        "G4K1",
        [
            ConsumptionInterval(consumption=0.2, interval_start=t0, interval_end=t1),
            ConsumptionInterval(consumption=0.3, interval_start=t1, interval_end=t2),
        ],
    )
    merged = cache.save_consumption(
        "gas",
        "12345",
        "G4K1",
        [
            ConsumptionInterval(consumption=0.35, interval_start=t1, interval_end=t2),
        ],
        merge=True,
    )

    assert len(merged) == 2
    assert merged[0].consumption == 0.2
    assert merged[1].consumption == 0.35


def test_cache_merges_and_lists_tariffs(tmp_path: Path) -> None:
    cache = LocalCache(data_dir=tmp_path)
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    t1 = datetime(2026, 1, 2, tzinfo=UTC)
    t2 = datetime(2026, 1, 3, tzinfo=UTC)

    series1 = TariffSeries(
        tariff_code="G-1R-SILVER-25-09-02-J",
        product_code="SILVER-25-09-02",
        fuel="gas",
        is_tracker=True,
        unit_rates=[TariffRate(value_exc_vat=7.0, value_inc_vat=7.35, valid_from=t0, valid_to=t1)],
        standing_charges=[
            TariffRate(value_exc_vat=31.0, value_inc_vat=32.64, valid_from=t0, valid_to=None)
        ],
    )
    cache.save_tariff(series1)

    series2 = series1.model_copy(
        update={
            "unit_rates": [
                TariffRate(value_exc_vat=8.0, value_inc_vat=8.40, valid_from=t1, valid_to=t2)
            ]
        }
    )
    merged = cache.save_tariff(series2, merge=True)

    elec_series = TariffSeries(
        tariff_code="E-1R-VAR-22-11-01-J",
        product_code="VAR-22-11-01",
        fuel="electricity",
    )
    cache.save_tariff(elec_series)

    assert len(merged.unit_rates) == 2
    assert len(cache.list_tariffs(fuel="gas")) == 1
    assert len(cache.list_tariffs(fuel="electricity")) == 1
    assert len(cache.list_tariffs()) == 2
