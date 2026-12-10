"""Pydantic models for Octopus Energy REST API payloads and cached data."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

FuelType = Literal["gas", "electricity"]


class TariffAgreement(BaseModel):
    """A tariff agreement attached to a meter point."""

    model_config = ConfigDict(extra="ignore")

    tariff_code: str
    valid_from: datetime
    valid_to: datetime | None = None


class ElectricityMeter(BaseModel):
    """An electricity meter attached to an MPAN."""

    model_config = ConfigDict(extra="ignore")

    serial_number: str
    registers: list[dict[str, Any]] = Field(default_factory=list)


class ElectricityMeterPoint(BaseModel):
    """An electricity meter point (MPAN) and its agreements."""

    model_config = ConfigDict(extra="ignore")

    mpan: str
    profile_class: int | None = None
    consumption_standard: int | None = None
    meters: list[ElectricityMeter] = Field(default_factory=list)
    agreements: list[TariffAgreement] = Field(default_factory=list)
    is_export: bool = False


class GasMeter(BaseModel):
    """A gas meter attached to an MPRN."""

    model_config = ConfigDict(extra="ignore")

    serial_number: str


class GasMeterPoint(BaseModel):
    """A gas meter point (MPRN) and its agreements."""

    model_config = ConfigDict(extra="ignore")

    mprn: str
    consumption_standard: int | None = None
    meters: list[GasMeter] = Field(default_factory=list)
    agreements: list[TariffAgreement] = Field(default_factory=list)


class Property(BaseModel):
    """An account property with gas and electricity meter points."""

    model_config = ConfigDict(extra="ignore")

    id: int
    moved_in_at: datetime | None = None
    moved_out_at: datetime | None = None
    address_line_1: str = ""
    postcode: str = ""
    electricity_meter_points: list[ElectricityMeterPoint] = Field(default_factory=list)
    gas_meter_points: list[GasMeterPoint] = Field(default_factory=list)


class Account(BaseModel):
    """Octopus Energy account metadata."""

    model_config = ConfigDict(extra="ignore")

    number: str
    properties: list[Property] = Field(default_factory=list)


class ConsumptionInterval(BaseModel):
    """A single half-hourly consumption reading."""

    model_config = ConfigDict(extra="ignore")

    consumption: float
    interval_start: datetime
    interval_end: datetime


class TariffRate(BaseModel):
    """A single time-bounded unit rate or standing charge (in pence)."""

    model_config = ConfigDict(extra="ignore")

    value_exc_vat: float
    value_inc_vat: float
    valid_from: datetime
    valid_to: datetime | None = None
    payment_method: str | None = None


class ProductSummary(BaseModel):
    """High-level Octopus product metadata from /v1/products/."""

    model_config = ConfigDict(extra="ignore")

    code: str
    direction: str = "IMPORT"
    full_name: str = ""
    display_name: str = ""
    description: str = ""
    is_variable: bool = False
    is_green: bool = False
    is_tracker: bool = False
    is_prepay: bool = False
    is_business: bool = False
    is_restricted: bool = False
    term: int | None = None
    available_from: datetime | None = None
    available_to: datetime | None = None
    brand: str = ""


class TariffSeries(BaseModel):
    """Cached rates and metadata for a single regional tariff."""

    model_config = ConfigDict(extra="ignore")

    tariff_code: str
    product_code: str
    fuel: FuelType
    display_name: str = ""
    full_name: str = ""
    is_variable: bool = False
    is_tracker: bool = False
    term: int | None = None
    exit_fee_inc_vat_pence: float = 0.0
    unit_rates: list[TariffRate] = Field(default_factory=list)
    standing_charges: list[TariffRate] = Field(default_factory=list)


class SyncMetadata(BaseModel):
    """Metadata describing the last local cache sync."""

    model_config = ConfigDict(extra="ignore")

    synced_at: datetime
    period_from: datetime
    period_to: datetime
    gsp_region: str | None = None
    gas_mprn: str | None = None
    gas_serial: str | None = None
    electricity_mpan: str | None = None
    electricity_serial: str | None = None
    cached_tariffs: list[str] = Field(default_factory=list)
