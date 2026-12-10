"""Tests for configuration loading and secret safety."""

from __future__ import annotations

from pathlib import Path

import pytest

from octopus_tracker.config import DEFAULT_BASE_URL, OctopusConfig, normalize_base_url


def test_normalize_base_url() -> None:
    assert normalize_base_url("https://api.octopus.energy/") == DEFAULT_BASE_URL
    assert normalize_base_url("https://api.octopus.energy/v1") == DEFAULT_BASE_URL
    assert normalize_base_url("https://api.octopus.energy/v1/") == DEFAULT_BASE_URL
    assert normalize_base_url("https://custom.example/api") == "https://custom.example/api"


def test_from_env_standard(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OCTOPUS_API_KEY", "sk_live_secret_123")
    monkeypatch.setenv("OCTOPUS_ACCOUNT_NUMBER", "A-1234ABCD")
    monkeypatch.setenv("OCTOPUS_BASE_URL", "https://api.octopus.energy/v1/")

    cfg = OctopusConfig.from_env(data_dir=tmp_path)
    assert cfg.api_key == "sk_live_secret_123"
    assert cfg.account_number == "A-1234ABCD"
    assert cfg.base_url == DEFAULT_BASE_URL
    assert cfg.data_dir == tmp_path
    assert cfg.reports_dir == tmp_path / "reports"
    # Credentials must not leak in repr
    assert "sk_live_secret_123" not in repr(cfg)
    assert "A-1234ABCD" not in repr(cfg)


def test_from_env_fallback_typo_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OCTOPUS_API_KEY", raising=False)
    monkeypatch.setenv("OCTOPUS_AP_KEI", "sk_live_fallback")
    monkeypatch.setenv("OCTOPUS_ACCOUNT_NUMBER", "A-9999ZZZZ")
    monkeypatch.delenv("OCTOPUS_BASE_URL", raising=False)

    cfg = OctopusConfig.from_env()
    assert cfg.api_key == "sk_live_fallback"
    assert cfg.base_url == DEFAULT_BASE_URL


def test_from_env_missing_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OCTOPUS_API_KEY", raising=False)
    monkeypatch.delenv("OCTOPUS_AP_KEI", raising=False)
    monkeypatch.delenv("OCTOPUS_ACCOUNT_NUMBER", raising=False)

    with pytest.raises(ValueError, match="OCTOPUS_API_KEY"):
        OctopusConfig.from_env()
