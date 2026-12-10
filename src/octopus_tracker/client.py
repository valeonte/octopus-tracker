"""Octopus Energy REST API v1 client with pagination and retry handling."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import httpx

from octopus_tracker.config import OctopusConfig
from octopus_tracker.models import (
    Account,
    ConsumptionInterval,
    FuelType,
    ProductSummary,
    TariffRate,
)
from octopus_tracker.tariffs import filter_direct_debit_rates

MAX_RETRIES = 4
RETRY_BACKOFF_BASE = 1.0


def _iso_utc(dt: datetime) -> str:
    """Format a datetime as ISO-8601 UTC with Z suffix for Octopus API queries."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class OctopusClient:
    """HTTP client for querying the Octopus Energy REST API v1."""

    def __init__(
        self,
        config: OctopusConfig,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._config = config
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=httpx.Timeout(30.0),
            headers={"Accept": "application/json"},
        )

    def __enter__(self) -> OctopusClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        clean_path = path if path.startswith("/") else f"/{path}"
        return f"{self._config.base_url}{clean_path}"

    def _request_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        authenticated: bool = False,
    ) -> dict[str, Any]:
        url = self._url(path)
        auth = (self._config.api_key, "") if authenticated else None

        last_exc: Exception | None = None
        for attempt in range(MAX_RETRIES):
            try:
                response = self._client.get(url, params=params, auth=auth)
                if response.status_code in {429, 500, 502, 503, 504}:
                    retry_after = response.headers.get("Retry-After")
                    delay = (
                        float(retry_after)
                        if retry_after and retry_after.isdigit()
                        else RETRY_BACKOFF_BASE * (2**attempt)
                    )
                    if attempt < MAX_RETRIES - 1:
                        time.sleep(delay)
                        continue
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    msg = f"Expected JSON object from Octopus API, got {type(payload).__name__}"
                    raise ValueError(msg)
                return payload
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < MAX_RETRIES - 1:
                    time.sleep(RETRY_BACKOFF_BASE * (2**attempt))
                    continue
                raise

        if last_exc is not None:
            raise last_exc
        msg = f"Failed to fetch {url} after {MAX_RETRIES} attempts"
        raise RuntimeError(msg)

    def _get_paginated(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        authenticated: bool = False,
        max_pages: int = 200,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        next_url: str | None = path
        current_params = dict(params) if params else None

        for _ in range(max_pages):
            if next_url is None:
                break
            payload = self._request_json(
                next_url,
                params=current_params,
                authenticated=authenticated,
            )
            page_results = payload.get("results", [])
            if isinstance(page_results, list):
                results.extend(item for item in page_results if isinstance(item, dict))
            raw_next = payload.get("next")
            next_url = raw_next if isinstance(raw_next, str) and raw_next else None
            # Subsequent pages already encode query parameters in the `next` URL
            current_params = None

        return results

    def get_account(self) -> Account:
        """Fetch account details, properties, meters, and tariff agreements."""
        path = f"/v1/accounts/{self._config.account_number}/"
        payload = self._request_json(path, authenticated=True)
        return Account.model_validate(payload)

    def get_electricity_consumption(
        self,
        mpan: str,
        serial_number: str,
        period_from: datetime,
        period_to: datetime,
    ) -> list[ConsumptionInterval]:
        """Fetch half-hourly electricity consumption intervals."""
        path = f"/v1/electricity-meter-points/{mpan}/meters/{serial_number}/consumption/"
        rows = self._get_paginated(
            path,
            params={
                "period_from": _iso_utc(period_from),
                "period_to": _iso_utc(period_to),
                "page_size": 25000,
                "order_by": "period",
            },
            authenticated=True,
        )
        intervals = [ConsumptionInterval.model_validate(row) for row in rows]
        return sorted(intervals, key=lambda item: item.interval_start)

    def get_gas_consumption(
        self,
        mprn: str,
        serial_number: str,
        period_from: datetime,
        period_to: datetime,
    ) -> list[ConsumptionInterval]:
        """Fetch half-hourly gas consumption intervals."""
        path = f"/v1/gas-meter-points/{mprn}/meters/{serial_number}/consumption/"
        rows = self._get_paginated(
            path,
            params={
                "period_from": _iso_utc(period_from),
                "period_to": _iso_utc(period_to),
                "page_size": 25000,
                "order_by": "period",
            },
            authenticated=True,
        )
        intervals = [ConsumptionInterval.model_validate(row) for row in rows]
        return sorted(intervals, key=lambda item: item.interval_start)

    def list_products(
        self,
        *,
        available_at: datetime | None = None,
        is_business: bool = False,
        is_prepay: bool = False,
        is_tracker: bool | None = None,
    ) -> list[ProductSummary]:
        """List available Octopus Energy products."""
        params: dict[str, Any] = {
            "is_business": str(is_business).lower(),
            "is_prepay": str(is_prepay).lower(),
            "page_size": 100,
        }
        if available_at is not None:
            params["available_at"] = _iso_utc(available_at)
        if is_tracker is not None:
            params["is_tracker"] = str(is_tracker).lower()
        rows = self._get_paginated("/v1/products/", params=params, authenticated=False)
        return [ProductSummary.model_validate(row) for row in rows]

    def get_product_detail(self, product_code: str) -> dict[str, Any]:
        """Fetch full product metadata including regional tariff codes & exit fees."""
        return self._request_json(f"/v1/products/{product_code}/", authenticated=False)

    def get_tariff_rates(
        self,
        product_code: str,
        tariff_code: str,
        fuel: FuelType,
        period_from: datetime,
        period_to: datetime,
    ) -> tuple[list[TariffRate], list[TariffRate]]:
        """Fetch standard unit rates and standing charges for a regional tariff."""
        tariff_segment = "gas-tariffs" if fuel == "gas" else "electricity-tariffs"
        base = f"/v1/products/{product_code}/{tariff_segment}/{tariff_code}"
        params = {
            "period_from": _iso_utc(period_from),
            "period_to": _iso_utc(period_to),
            "page_size": 1500,
        }

        raw_units = self._get_paginated(
            f"{base}/standard-unit-rates/",
            params=params,
            authenticated=False,
        )
        raw_standing = self._get_paginated(
            f"{base}/standing-charges/",
            params=params,
            authenticated=False,
        )

        unit_rates = filter_direct_debit_rates(
            [TariffRate.model_validate(row) for row in raw_units]
        )
        standing_charges = filter_direct_debit_rates(
            [TariffRate.model_validate(row) for row in raw_standing]
        )
        return unit_rates, standing_charges
