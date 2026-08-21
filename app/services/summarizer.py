"""Human-readable explanation for a prediction card.

LLM is optional by design: with GLM_API_KEY set the summary comes from the
model (cached per prediction row), without it a deterministic f-string keeps
the service fully functional offline.
"""

from dataclasses import dataclass

import httpx
from loguru import logger

from app.config import get_settings

_GLM_URL = "https://api.z.ai/api/paas/v4/chat/completions"
_GLM_MODEL = "glm-4.7-flash"
_TIMEOUT_SECONDS = 20.0

_DIRECTION_RU = {"up": "рост", "down": "падение", "flat": "боковик"}


@dataclass(frozen=True, slots=True)
class SummaryOutcome:
    text: str
    llm_raw: str | None  # non-None -> caller must persist it to summary_cached


def _facts(source) -> dict:  # noqa: ANN001 - duck-typed Prediction/PredictionResult
    factors = getattr(source, "factors", None) or {}
    models = sorted(
        factors.get("models", []),
        key=lambda entry: entry.get("weight") or 0.0,
        reverse=True,
    )
    top = models[0] if models else {}
    return {
        "coin": None,
        "predicted_price": float(source.predicted_price),
        "target_date": source.target_date.isoformat(),
        "direction": source.direction,
        "confidence": float(source.confidence),
        "risk_level": source.risk_level,
        "risk_reason": source.risk_reason,
        "top_model": top.get("name"),
        "top_weight": top.get("weight"),
        "ensemble_price": factors.get("ensemble_price"),
        "avg_sentiment": (factors.get("news") or {}).get("avg_sentiment_7d"),
    }


def _template(facts: dict) -> str:
    direction = _DIRECTION_RU.get(facts["direction"], facts["direction"])
    return (
        f"Ансамбль из трёх моделей прогнозирует {facts['predicted_price']:.2f} $ "
        f"к {facts['target_date']}: направление - {direction}, "
        f"уверенность {facts['confidence']:.0%}. "
        f"Наибольший вклад: {facts['top_model']} ({(facts['top_weight'] or 0):.0%} веса). "
        f"Риск ({facts['risk_level']}): {facts['risk_reason']}."
    )


def _prompt(facts: dict) -> str:
    return (
        "Ты аналитик крипторынка. Составь краткое объяснение прогноза цены "
        "(2-3 предложения, по-русски), обязательно упомянув главный фактор и риск. "
        "Строго без обещаний доходности и без финансовых советов.\n"
        f"Данные прогноза: {facts}"
    )


def _call_glm(prompt: str) -> str | None:
    """One-shot LLM call; any failure degrades to the template, never raises."""
    api_key = get_settings().glm_api_key
    if not api_key:
        return None
    try:
        response = httpx.post(
            _GLM_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": _GLM_MODEL,
                "temperature": 0.3,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        return content.strip() if isinstance(content, str) else None
    except Exception:
        logger.warning("GLM summarization failed, falling back to template")
        return None


def build_summary(source, coin_symbol: str) -> SummaryOutcome:  # noqa: ANN001
    """Summary text for one prediction card.

    Order: existing cache -> LLM (if configured) -> deterministic template.
    The coin_symbol argument is reserved for future per-coin phrasing.
    """
    del coin_symbol
    cached = getattr(source, "summary_cached", None)
    if cached:
        return SummaryOutcome(text=cached, llm_raw=None)

    facts = _facts(source)
    llm_text = _call_glm(_prompt(facts))
    if llm_text and llm_text.strip():
        clean = llm_text.strip()
        return SummaryOutcome(text=clean, llm_raw=clean)
    return SummaryOutcome(text=_template(facts), llm_raw=None)
