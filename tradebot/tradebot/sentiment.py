from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

_an = SentimentIntensityAnalyzer()
# Finance-specific boosts VADER doesn't know
_an.lexicon.update(
    {
        "surge": 2.5,
        "surges": 2.5,
        "soar": 2.5,
        "soars": 2.5,
        "rally": 2.0,
        "beats": 2.0,
        "upgrade": 2.0,
        "bullish": 2.5,
        "record": 1.5,
        "plunge": -2.8,
        "plunges": -2.8,
        "slump": -2.2,
        "downgrade": -2.0,
        "bearish": -2.5,
        "miss": -1.8,
        "misses": -1.8,
        "lawsuit": -2.0,
        "probe": -1.8,
        "hack": -3.0,
        "hacked": -3.0,
        "bankruptcy": -3.5,
        "layoffs": -1.8,
        "recall": -1.8,
        "ban": -2.0,
    }
)


def score(text: str) -> float:
    """Compound sentiment in [-1, 1]."""
    return _an.polarity_scores(text)["compound"]
