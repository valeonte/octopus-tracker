"""Tests for OctopusClient HTTP pagination, retries, and API parsing."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from pytest_httpx import HTTPXMock

from octopus_tracker.client import OctopusClient, _iso_utc
from octopus_tracker.config import OctopusConfig


def _config() -> OctopusConfig:
    return OctopusConfig(
        api_key="sk_test_key",
        account_number="A-TEST0001",
        base_url="https://api.octopus.energy",
    )


def test_iso_utc_handles_naive_and_aware() -> None:
    assert _iso_utc(datetime(2026, 1, 1, 12, 30)) == "2026-01-01T12:30:00Z"
    assert _iso_utc(datetime(2026, 1, 1, 12, 30, tzinfo=UTC)) == "2026-01-01T12:30:00Z"


def test_get_account(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="https://api.octopus.energy/v1/accounts/A-TEST0001/",
        json={
            "number": "A-TEST0001",
            "properties": [
                {
                    "id": 1,
                    "moved_in_at": "2022-01-01T00:00:00Z",
                    "moved_out_at": None,
                    "address_line_1": "10 Downing St",
                    "postcode": "SW1A 2AA",
                    "electricity_meter_points": [],
                    "gas_meter_points": [
                        {
                            "mprn": "1234567890",
                            "consumption_standard": 12000,
                            "meters": [{"serial_number": "G4K00001"}],
                            "agreements": [
                                {
                                    "tariff_code": "G-1R-SILVER-25-09-02-J",
                                    "valid_from": "2026-02-15T00:00:00Z",
                                    "valid_to": "2027-02-15T00:00:00Z",
                                }
                            ],
                        }
                    ],
                }
            ],
        },
    )

    with OctopusClient(_config()) as client:
        account = client.get_account()

    assert account.number == "A-TEST0001"
    assert len(account.properties) == 1
    assert account.properties[0].gas_meter_points[0].mprn == "1234567890"


def test_get_gas_and_electricity_consumption_pagination(httpx_mock: HTTPXMock) -> None:
    gas_p1 = (
        "https://api.octopus.energy/v1/gas-meter-points/12345/meters/G4K1/consumption/"
        "?period_from=2026-01-01T00%3A00%3A00Z&period_to=2026-01-02T00%3A00%3A00Z"
        "&page_size=25000&order_by=period"
    )
    gas_p2 = "https://api.octopus.energy/v1/gas-meter-points/12345/meters/G4K1/consumption/?page=2"
    elec_p1 = (
        "https://api.octopus.energy/v1/electricity-meter-points/99999/meters/E6S1/consumption/"
        "?period_from=2026-01-01T00%3A00%3A00Z&period_to=2026-01-02T00%3A00%3A00Z"
        "&page_size=25000&order_by=period"
    )

    httpx_mock.add_response(
        url=gas_p1,
        json={
            "count": 2,
            "next": gas_p2,
            "results": [
                {
                    "consumption": 0.5,
                    "interval_start": "2026-01-01T00:00:00Z",
                    "interval_end": "2026-01-01T00:30:00Z",
                }
            ],
        },
    )
    httpx_mock.add_response(
        url=gas_p2,
        json={
            "count": 2,
            "next": None,
            "results": [
                {
                    "consumption": 0.7,
                    "interval_start": "2026-01-01T00:30:00Z",
                    "interval_end": "2026-01-01T01:00:00Z",
                }
            ],
        },
    )
    httpx_mock.add_response(
        url=elec_p1,
        json={
            "count": 1,
            "next": None,
            "results": [
                {
                    "consumption": 1.25,
                    "interval_start": "2026-01-01T00:00:00Z",
                    "interval_end": "2026-01-01T00:30:00Z",
                }
            ],
        },
    )

    with OctopusClient(_config()) as client:
        gas = client.get_gas_consumption(
            "12345",
            "G4K1",
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 1, 2, tzinfo=UTC),
        )
        elec = client.get_electricity_consumption(
            "99999",
            "E6S1",
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 1, 2, tzinfo=UTC),
        )

    assert len(gas) == 2
    assert gas[1].consumption == 0.7
    assert len(elec) == 1
    assert elec[0].consumption == 1.25


def test_list_products_detail_and_tariff_rates(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url=(
            "https://api.octopus.energy/v1/products/"
            "?is_business=false&is_prepay=false&page_size=100"
            "&available_at=2026-12-10T00%3A00%3A00Z&is_tracker=true"
        ),
        json={
            "results": [
                {
                    "code": "SILVER-25-09-02",
                    "display_name": "Octopus Tracker",
                    "is_tracker": True,
                    "is_variable": True,
                    "brand": "OCTOPUS_ENERGY",
                }
            ],
            "next": None,
        },
    )
    httpx_mock.add_response(
        url="https://api.octopus.energy/v1/products/SILVER-25-09-02/",
        json={"code": "SILVER-25-09-02", "display_name": "Octopus Tracker"},
    )
    httpx_mock.add_response(
        url=(
            "https://api.octopus.energy/v1/products/SILVER-25-09-02/"
            "gas-tariffs/G-1R-SILVER-25-09-02-J/standard-unit-rates/"
            "?period_from=2026-12-01T00%3A00%3A00Z&period_to=2026-12-10T00%3A00%3A00Z&page_size=1500"
        ),
        json={
            "results": [
                {
                    "value_exc_vat": 8.0,
                    "value_inc_vat": 8.4,
                    "valid_from": "2026-12-01T00:00:00Z",
                    "valid_to": "2026-12-02T00:00:00Z",
                    "payment_method": None,
                }
            ],
            "next": None,
        },
    )
    httpx_mock.add_response(
        url=(
            "https://api.octopus.energy/v1/products/SILVER-25-09-02/"
            "gas-tariffs/G-1R-SILVER-25-09-02-J/standing-charges/"
            "?period_from=2026-12-01T00%3A00%3A00Z&period_to=2026-12-10T00%3A00%3A00Z&page_size=1500"
        ),
        json={
            "results": [
                {
                    "value_exc_vat": 31.08,
                    "value_inc_vat": 32.64,
                    "valid_from": "2026-09-02T00:00:00Z",
                    "valid_to": None,
                    "payment_method": None,
                }
            ],
            "next": None,
        },
    )

    external_client = httpx.Client()
    try:
        with OctopusClient(_config(), http_client=external_client) as client:
            prods = client.list_products(
                available_at=datetime(2026, 12, 10, tzinfo=UTC),
                is_tracker=True,
            )
            detail = client.get_product_detail("SILVER-25-09-02")
            units, scs = client.get_tariff_rates(
                "SILVER-25-09-02",
                "G-1R-SILVER-25-09-02-J",
                "gas",
                datetime(2026, 12, 1, tzinfo=UTC),
                datetime(2026, 12, 10, tzinfo=UTC),
            )
        assert not external_client.is_closed
    finally:
        external_client.close()

    assert len(prods) == 1
    assert detail["code"] == "SILVER-25-09-02"
    assert len(units) == 1
    assert units[0].value_inc_vat == 8.4
    assert len(scs) == 1
    assert scs[0].value_inc_vat == 32.64


def test_retries_on_429_and_transport_error(
    httpx_mock: HTTPXMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("octopus_tracker.client.time.sleep", lambda _: None)
    url = "https://api.octopus.energy/v1/products/TEST/"

    httpx_mock.add_response(url=url, status_code=429, headers={"Retry-After": "1"})
    httpx_mock.add_exception(httpx.ReadTimeout("timeout"), url=url)
    httpx_mock.add_response(url=url, json={"code": "TEST"})

    with OctopusClient(_config()) as client:
        detail = client.get_product_detail("TEST")
    assert detail == {"code": "TEST"}


def test_non_dict_payload_and_transport_exhaustion(
    httpx_mock: HTTPXMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("octopus_tracker.client.time.sleep", lambda _: None)
    httpx_mock.add_response(url="https://api.octopus.energy/v1/products/BAD/", json=[1, 2, 3])
    for _ in range(4):
        httpx_mock.add_exception(
            httpx.ConnectError("down"),
            url="https://api.octopus.energy/v1/products/DOWN/",
        )

    with OctopusClient(_config()) as client:
        with pytest.raises(ValueError, match="Expected JSON object"):
            client.get_product_detail("BAD")
        with pytest.raises(httpx.ConnectError):
            client.get_product_detail("DOWN")
