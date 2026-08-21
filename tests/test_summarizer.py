from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pytest

import app.services.summarizer as summarizer_module
from app.services.summarizer import build_summary


@dataclass
class _Source:
    """Duck-typed stand-in for a Prediction row."""

    predicted_price: Decimal = Decimal("123.45")
    target_date: date = date(2026, 8, 28)
    direction: str = "up"
    confidence: float = 0.8
    risk_level: str = "LOW"
    risk_reason: str = "все индикаторы в норме"
    factors: dict | None = None
    summary_cached: str | None = None


def _source(**overrides) -> _Source:
    source = _Source(
        factors={
            "models": [
                {"name": "sma", "weight": 0.2},
                {"name": "linreg", "weight": 0.6},
                {"name": "ema", "weight": 0.2},
            ],
            "ensemble_price": 123.0,
        },
        **overrides,
    )
    return source


@pytest.fixture(autouse=True)
def no_api_key(monkeypatch):
    settings = summarizer_module.get_settings()
    monkeypatch.setattr(settings, "glm_api_key", "")


def test_template_contains_all_key_numbers():
    outcome = build_summary(_source(), "BTC")

    assert outcome.llm_raw is None
    assert "123.45" in outcome.text
    assert "2026-08-28" in outcome.text
    assert "рост" in outcome.text  # direction 'up' translated
    assert "80%" in outcome.text
    assert "linreg" in outcome.text
    assert "60% веса" in outcome.text


def test_llm_used_when_key_present(monkeypatch):
    settings = summarizer_module.get_settings()
    monkeypatch.setattr(settings, "glm_api_key", "test-key")
    monkeypatch.setattr(summarizer_module, "_call_glm", lambda prompt: "  LLM says buy  ")

    outcome = build_summary(_source(), "BTC")

    assert outcome.text == "LLM says buy"
    assert outcome.llm_raw == "LLM says buy"


def test_llm_failure_falls_back_to_template(monkeypatch):
    settings = summarizer_module.get_settings()
    monkeypatch.setattr(settings, "glm_api_key", "test-key")
    monkeypatch.setattr(summarizer_module, "_call_glm", lambda prompt: None)

    outcome = build_summary(_source(), "BTC")

    assert outcome.llm_raw is None
    assert "123.45" in outcome.text


def test_cached_summary_short_circuits_llm(monkeypatch):
    def _explode(prompt):
        raise AssertionError("LLM must not be called when cache exists")

    monkeypatch.setattr(summarizer_module, "_call_glm", _explode)

    outcome = build_summary(_source(summary_cached="CACHED TEXT"), "BTC")

    assert outcome.text == "CACHED TEXT"
    assert outcome.llm_raw is None
