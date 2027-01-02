"""Tests for the ek.ua product page parser."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hotline_prices.ek_parser import parse_ek_page

_FIXTURE = Path(__file__).parent / "fixtures" / "ek_samsung_980_pro_page.html"


def _chart_html(points: list[tuple[str, int, int, int]]) -> str:
    """A page with only the price chart; points are (iso_date, min, max, avg)."""
    data = [
        {
            "date": int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp())
            * 1000,
            "min": str(mn),
            "max": str(mx),
            "avg": str(avg),
        }
        for day, mn, mx, avg in points
    ]
    chart = json.dumps({"data": data}, separators=(",", ":"))
    return f"<script>EKCharts.init('x', {chart});</script>"


def test_parses_real_page():
    data = parse_ek_page(_FIXTURE.read_text())
    assert data["low"] == 11550
    assert data["high"] == 12709
    assert data["count"] == 3
    assert data["history"][-1] == ["2026-12-28", 12021.0]
    # 105 points on the page, the first 16 are copies of the last one.
    assert len(data["history"]) == 89


def test_drops_only_leading_filler():
    html = _chart_html(
        [
            ("2026-01-04", 90, 110, 100),
            ("2026-01-11", 90, 110, 100),
            ("2026-01-18", 40, 60, 50),
            ("2026-01-25", 90, 110, 100),
            ("2026-02-01", 90, 110, 100),
        ]
    )
    assert parse_ek_page(html)["history"] == [
        ["2026-01-18", 50.0],
        ["2026-01-25", 100.0],
        ["2026-02-01", 100.0],
    ]


def test_leading_point_with_same_avg_but_other_range_is_kept():
    html = _chart_html([("2026-01-04", 80, 120, 100), ("2026-01-11", 90, 110, 100)])
    assert len(parse_ek_page(html)["history"]) == 2


def test_constant_series_keeps_the_last_point():
    html = _chart_html([(f"2026-01-{d:02}", 90, 110, 100) for d in (4, 11, 18)])
    assert parse_ek_page(html)["history"] == [["2026-01-18", 100.0]]


def test_history_without_offers():
    data = parse_ek_page(_chart_html([("2026-01-04", 90, 110, 100)]))
    assert data["low"] is None
    assert data["high"] is None
    assert data["count"] == 0
    assert data["history"] == [["2026-01-04", 100.0]]


@pytest.mark.parametrize(
    "html",
    [
        "",
        "<html><body>Just a moment...</body></html>",
        '<script type="application/ld+json">{broken</script>',
        '<script type="application/ld+json">{"offers": {"@type": "Offer"}}</script>',
        '<script type="application/ld+json">'
        '{"offers": {"@type": "AggregateOffer", "lowPrice": "n/a"}}</script>',
    ],
)
def test_unusable_page_gives_empty_result(html):
    assert parse_ek_page(html) == {"low": None, "high": None, "count": 0, "history": []}
