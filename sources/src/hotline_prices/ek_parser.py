"""Parser for ek.ua (e-Katalog) product pages.

The page carries everything we need as plain text: current prices in a JSON-LD
block and the weekly price history in the data of its chart call
(`EKCharts.init(...)`). Both are read without executing any page JavaScript.
"""

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, TypedDict

_JSON_LD_RE = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.DOTALL
)
_POINT_RE = re.compile(
    r'\{"date":(\d+),"min":"?([\d.]+)"?,"max":"?([\d.]+)"?,"avg":"?([\d.]+)"?\}'
)
# Timestamps are midnight in Kyiv (UTC+2 or UTC+3), i.e. the previous day in UTC.
# A fixed shift gives the right date in both cases without needing tz data.
_KYIV_SHIFT = timedelta(hours=3)


class EkData(TypedDict):
    """Prices found on an ek.ua product page."""

    low: float | None
    high: float | None
    count: int
    history: list[list]  # [ISO date, average price], oldest first


def _aggregate_offers(node: Any) -> Iterator[dict]:
    if isinstance(node, dict):
        if node.get("@type") == "AggregateOffer":
            yield node
        for value in node.values():
            yield from _aggregate_offers(value)
    elif isinstance(node, list):
        for value in node:
            yield from _aggregate_offers(value)


def _parse_offers(html: str) -> tuple[float | None, float | None, int]:
    """Return (lowest price, highest price, offer count) from the JSON-LD."""
    for block in _JSON_LD_RE.findall(html):
        try:
            for offer in _aggregate_offers(json.loads(block, strict=False)):
                return (
                    float(offer["lowPrice"]),
                    float(offer["highPrice"]),
                    int(offer["offerCount"]),
                )
        except (ValueError, KeyError, TypeError):
            continue
    return None, None, 0


def _parse_history(html: str) -> list[list]:
    """Return weekly [ISO date, average price] points.

    When ek.ua has no early data for a product, it fills the start of the series
    with copies of the latest point. Those would hide any growth, so they are
    dropped.
    """
    points = _POINT_RE.findall(html)
    start = 0
    while start < len(points) - 1 and points[start][1:] == points[-1][1:]:
        start += 1
    return [
        [
            (datetime.fromtimestamp(int(ms) / 1000, UTC) + _KYIV_SHIFT)
            .date()
            .isoformat(),
            float(avg),
        ]
        for ms, _, _, avg in points[start:]
    ]


def parse_ek_page(html: str) -> EkData:
    """Extract current prices and price history; missing parts come back empty."""
    low, high, count = _parse_offers(html)
    return {"low": low, "high": high, "count": count, "history": _parse_history(html)}
