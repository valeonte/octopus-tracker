"""Configuration loading for Octopus Energy API access and local paths."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_BASE_URL = "https://api.octopus.energy"


def normalize_base_url(raw_url: str) -> str:
    """Normalize Octopus API base URL so endpoints resolve cleanly under /v1."""
    cleaned = raw_url.strip().rstrip("/")
    if cleaned.endswith("/v1"):
        cleaned = cleaned[:-3]
    return cleaned


@dataclass(frozen=True)
class OctopusConfig:
    """Runtime configuration derived from environment variables."""

    api_key: str = field(repr=False)
    account_number: str = field(repr=False)
    base_url: str = DEFAULT_BASE_URL
    data_dir: Path = Path("data")

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @classmethod
    def from_env(cls, data_dir: Path | None = None) -> OctopusConfig:
        """Load credentials and paths from environment variables.

        Expects OCTOPUS_API_KEY and OCTOPUS_ACCOUNT_NUMBER to be set
        (for example, by sourcing the user's secrets script).
        """
        api_key = (
            os.environ.get("OCTOPUS_API_KEY", "").strip()
            or os.environ.get("OCTOPUS_AP_KEI", "").strip()
        )
        account_number = os.environ.get("OCTOPUS_ACCOUNT_NUMBER", "").strip()
        raw_base_url = os.environ.get("OCTOPUS_BASE_URL", DEFAULT_BASE_URL).strip()
        base_url = normalize_base_url(raw_base_url or DEFAULT_BASE_URL)

        missing: list[str] = []
        if not api_key:
            missing.append("OCTOPUS_API_KEY")
        if not account_number:
            missing.append("OCTOPUS_ACCOUNT_NUMBER")
        if missing:
            joined = ", ".join(missing)
            msg = (
                f"Missing required environment variable(s): {joined}. "
                "Source your secrets script before running API commands."
            )
            raise ValueError(msg)

        resolved_data_dir = (
            data_dir if data_dir is not None else Path(os.environ.get("OCTOPUS_DATA_DIR", "data"))
        )
        return cls(
            api_key=api_key,
            account_number=account_number,
            base_url=base_url,
            data_dir=resolved_data_dir,
        )
