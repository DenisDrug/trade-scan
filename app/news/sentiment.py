"""Deterministic local VADER classification for news text."""

from dataclasses import dataclass
from typing import Literal

try:
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer  # type: ignore[import-untyped]
except ImportError:  # Keep news ingestion usable when the optional model is unavailable.
    SentimentIntensityAnalyzer = None


VADER_PROVENANCE = "vaderSentiment/3.3.2"
VADER_THRESHOLD = 0.05


@dataclass(frozen=True)
class Sentiment:
    bias: Literal["buy", "sell", "neutral"] | None
    score: float | None
    provenance: str | None


_ANALYZER = SentimentIntensityAnalyzer() if SentimentIntensityAnalyzer is not None else None


def classify_sentiment(title: str, summary: str | None = None) -> Sentiment:
    """Classify combined title and summary; missing text/model stays unknown."""
    text = " ".join(part.strip() for part in (title, summary or "") if part.strip())
    if not text or _ANALYZER is None:
        return Sentiment(None, None, None)
    score = float(_ANALYZER.polarity_scores(text)["compound"])
    bias: Literal["buy", "sell", "neutral"] = (
        "buy" if score >= VADER_THRESHOLD else "sell" if score <= -VADER_THRESHOLD else "neutral"
    )
    return Sentiment(bias, score, VADER_PROVENANCE)
