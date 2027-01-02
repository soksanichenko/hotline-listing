"""Tests for hotline_prices.app's price-fetching logic: _get_product,
_get_offer_prices, _check_price_alerts. Calls these directly (not via
TestClient HTTP requests) — see tests/test_app_routes.py for route coverage."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from hotline_prices.config import ProductConfig
from hotline_prices.db import config_create, configs_list_with_owner_email


def _nuxt_html(prices: list[float]) -> str:
    params = ",".join(chr(ord("a") + i) for i in range(len(prices)))
    edges = ",".join(
        f"{{node:{{price:{chr(ord('a') + i)}}}}}" for i in range(len(prices))
    )
    args = ",".join(str(p) for p in prices)
    return (
        "<html><body><script>window.__NUXT__=(function("
        f"{params}){{return {{state:{{product:{{offers:{{edges:[{edges}]}}}}}}}}}})"
        f"({args});</script></body></html>"
    )


async def test_get_product_happy_path(client, fake_hotline, app_module):
    fake_hotline.set_chart(
        "some-slug",
        {
            "priceUAH": [[datetime.now(UTC).strftime("%d.%m.%Y"), 12000]],
            "minPriceUAH": [[datetime.now(UTC).strftime("%d.%m.%Y"), 11000]],
            "priceUSD": [[datetime.now(UTC).strftime("%d.%m.%Y"), 300]],
            "quantity": [[datetime.now(UTC).strftime("%d.%m.%Y"), 4]],
        },
    )
    summary = await app_module._get_product(
        ProductConfig(url="https://hotline.ua/ua/cat/some-slug/")
    )
    assert summary.error is None
    assert summary.price_uah == 12000
    assert summary.price_usd == 300
    assert summary.quantity == 4
    assert summary.min_price_uah == 11000
    assert summary.price_history_uah == [12000]


async def test_get_product_fetch_chart_error(
    client, fake_hotline, app_module, monkeypatch
):
    async def _raise(*_args, **_kwargs):
        raise ValueError("boom")

    monkeypatch.setattr(app_module, "fetch_chart", _raise)
    summary = await app_module._get_product(
        ProductConfig(url="https://hotline.ua/ua/cat/some-slug/")
    )
    assert summary.error == "boom"
    assert summary.price_uah == 0
    assert summary.min_price_uah == 0


async def test_get_product_stale_fallback_with_offers(client, fake_hotline, app_module):
    old = (datetime.now(UTC) - timedelta(days=10)).strftime("%d.%m.%Y")
    fake_hotline.set_chart(
        "some-slug", {"priceUAH": [[old, 12000]], "priceUSD": [], "quantity": []}
    )
    url = "https://hotline.ua/ua/cat/some-slug/"
    fake_hotline.set_page_html(url, _nuxt_html([19000, 21000]))

    summary = await app_module._get_product(ProductConfig(url=url))
    assert summary.error is None
    assert summary.price_uah == 20000
    assert summary.min_price_uah == 19000
    assert summary.quantity == 2


async def test_get_product_stale_fallback_uses_median_not_mean(
    client, fake_hotline, app_module
):
    old = (datetime.now(UTC) - timedelta(days=10)).strftime("%d.%m.%Y")
    fake_hotline.set_chart(
        "some-slug", {"priceUAH": [[old, 12000]], "priceUSD": [], "quantity": []}
    )
    url = "https://hotline.ua/ua/cat/some-slug/"
    # One outlier seller: mean would be 15750, median ignores it.
    fake_hotline.set_page_html(url, _nuxt_html([10000, 11000, 12000, 30000]))

    summary = await app_module._get_product(ProductConfig(url=url))
    assert summary.price_uah == 11500
    assert summary.min_price_uah == 10000
    assert summary.quantity == 4


async def test_get_product_stale_fallback_without_offers(
    client, fake_hotline, app_module
):
    old = (datetime.now(UTC) - timedelta(days=10)).strftime("%d.%m.%Y")
    fake_hotline.set_chart(
        "some-slug", {"priceUAH": [[old, 12000]], "priceUSD": [], "quantity": []}
    )
    summary = await app_module._get_product(
        ProductConfig(url="https://hotline.ua/ua/cat/some-slug/")
    )
    assert summary.error == f"Ціна застаріла (з {old})"
    assert summary.stale_since == old
    assert summary.price_uah == 12000


async def test_get_product_stale_fallback_without_offers_still_computes_diff(
    client, fake_hotline, app_module
):
    old = (datetime.now(UTC) - timedelta(days=10)).strftime("%d.%m.%Y")
    fake_hotline.set_chart(
        "some-slug", {"priceUAH": [[old, 12000]], "priceUSD": [], "quantity": []}
    )
    summary = await app_module._get_product(
        ProductConfig(url="https://hotline.ua/ua/cat/some-slug/", purchase_price=10000)
    )
    assert summary.error is not None
    assert summary.price_diff == 2000
    assert summary.total_diff == 2000


async def test_get_offer_prices_caches(client, fake_hotline, app_module):
    url = "https://hotline.ua/ua/cat/some-slug/"
    fake_hotline.set_page_html(url, _nuxt_html([19000]))
    first = await app_module._get_offer_prices("some-slug", url)
    fake_hotline.set_page_html(
        url, _nuxt_html([1])
    )  # would change the result if not cached
    second = await app_module._get_offer_prices("some-slug", url)
    assert first == second == [19000.0]


async def test_check_price_alerts_above_target_no_email(
    client, fake_hotline, app_module, monkeypatch
):
    send_mock = Mock()
    monkeypatch.setattr(app_module, "send_price_alert", send_mock)
    url = "https://hotline.ua/ua/cat/expensive/"
    fake_hotline.set_page_html(url, _nuxt_html([50000]))
    await config_create(
        {"products": [{"url": url, "count": 1, "target_price": 20000}]},
        owner_discord_email="buyer@example.com",
    )

    await app_module._check_price_alerts()

    send_mock.assert_not_called()


async def test_check_price_alerts_state_machine(
    client, fake_hotline, fake_redis, app_module, monkeypatch
):
    send_mock = Mock()
    monkeypatch.setattr(app_module, "send_price_alert", send_mock)
    url = "https://hotline.ua/ua/cat/watched/"
    config_id = await config_create(
        {"products": [{"url": url, "count": 1, "target_price": 20000}]},
        owner_discord_email="buyer@example.com",
    )

    async def alert_state_for(cid):
        rows = await configs_list_with_owner_email()
        return next(r["alert_state"] for r in rows if r["id"] == cid)

    async def set_price_and_check(price: float) -> None:
        # _get_offer_prices caches per product path — flush so each step
        # sees the new price, simulating the cache having expired by the
        # next scheduled _check_price_alerts run.
        await fake_redis.flushall()
        fake_hotline.set_page_html(url, _nuxt_html([price]))
        await app_module._check_price_alerts()

    # price above target: stays armed, no email
    await set_price_and_check(50000)
    send_mock.assert_not_called()

    # price drops to/below target: sends once, disarms
    await set_price_and_check(19000)
    send_mock.assert_called_once()
    assert send_mock.call_args.args[3] == 19000
    state = await alert_state_for(config_id)
    assert state[url]["armed"] is False
    assert state[url]["last_notified_price"] == 19000

    # still below target, already disarmed: stays silent
    send_mock.reset_mock()
    await set_price_and_check(19000)
    send_mock.assert_not_called()

    # price rises back above target: re-arms
    await set_price_and_check(50000)
    send_mock.assert_not_called()
    state = await alert_state_for(config_id)
    assert state[url]["armed"] is True

    # dips again after re-arming: notifies again
    await set_price_and_check(18000)
    send_mock.assert_called_once()


# ── ek.ua fallback ───────────────────────────────────────────────────────────

_URL = "https://hotline.ua/ua/cat/some-slug/"
_EK_URL = "https://ek.ua/ua/SOME-ITEM.htm"
_EK_PRODUCT = ProductConfig(url=_URL, ek_url=_EK_URL, purchase_price=10000, count=2)


def _days_ago(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


def _set_stale_chart(fake_hotline) -> str:
    old = _days_ago(10).strftime("%d.%m.%Y")
    fake_hotline.set_chart(
        "some-slug", {"priceUAH": [[old, 9500]], "priceUSD": [], "quantity": []}
    )
    return old


def _set_ek(fake_hotline, avg=12000, low=11000, high=13000, days_ago=5) -> None:
    fake_hotline.set_ek_page(
        _EK_URL, low, high, [(_days_ago(days_ago).date().isoformat(), avg)]
    )


def _assert_filled_from_ek(summary) -> None:
    assert summary.error is None
    assert summary.stale_since is None
    assert summary.price_uah == 12000
    assert summary.min_price_uah == 11000
    assert summary.quantity == 4
    assert summary.price_usd == 0
    assert summary.total_uah == 24000
    assert summary.total_diff == 4000
    assert summary.ek_price_url == _EK_URL


async def test_ek_fills_stale_chart_without_offers(client, fake_hotline, app_module):
    _set_stale_chart(fake_hotline)
    _set_ek(fake_hotline)
    _assert_filled_from_ek(await app_module._get_product(_EK_PRODUCT))


async def test_ek_fills_when_hotline_request_fails(client, fake_hotline, app_module):
    fake_hotline.set_status("https://hotline.ua/svc/frontend-api/graphql", 500)
    _set_ek(fake_hotline)
    _assert_filled_from_ek(await app_module._get_product(_EK_PRODUCT))


async def test_ek_fills_when_hotline_has_no_chart(client, fake_hotline, app_module):
    fake_hotline.set_chart("some-slug", None)
    _set_ek(fake_hotline)
    _assert_filled_from_ek(await app_module._get_product(_EK_PRODUCT))


async def test_no_chart_and_no_ek_link_is_an_error_row(
    client, fake_hotline, app_module
):
    fake_hotline.set_chart("some-slug", None)
    summary = await app_module._get_product(ProductConfig(url=_URL))
    assert summary.error
    assert summary.price_uah == 0


async def test_hotline_offers_win_over_ek(client, fake_hotline, app_module):
    _set_stale_chart(fake_hotline)
    fake_hotline.set_page_html(_URL, _nuxt_html([19000, 21000]))
    _set_ek(fake_hotline)
    summary = await app_module._get_product(_EK_PRODUCT)
    assert summary.price_uah == 20000
    assert summary.ek_price_url is None
    assert _EK_URL not in fake_hotline.requested


async def test_fresh_chart_wins_over_ek(client, fake_hotline, app_module):
    today = _days_ago(0).strftime("%d.%m.%Y")
    fake_hotline.set_chart(
        "some-slug", {"priceUAH": [[today, 15000]], "priceUSD": [], "quantity": []}
    )
    _set_ek(fake_hotline)
    summary = await app_module._get_product(_EK_PRODUCT)
    assert summary.price_uah == 15000
    assert summary.ek_price_url is None
    assert _EK_URL not in fake_hotline.requested


@pytest.mark.parametrize("avg,expected", [(15000, 13000), (9000, 11000)])
async def test_ek_price_is_limited_to_current_offers(
    client, fake_hotline, app_module, avg, expected
):
    _set_stale_chart(fake_hotline)
    _set_ek(fake_hotline, avg=avg)
    summary = await app_module._get_product(_EK_PRODUCT)
    assert summary.price_uah == expected


@pytest.mark.parametrize("case", ["old_point", "no_offers", "blocked"])
async def test_unusable_ek_data_keeps_the_stale_row(
    client, fake_hotline, app_module, case
):
    old = _set_stale_chart(fake_hotline)
    if case == "old_point":
        _set_ek(fake_hotline, days_ago=15)
    elif case == "no_offers":
        _set_ek(fake_hotline, low=None, high=None)
    else:
        fake_hotline.set_status(_EK_URL, 403)
    summary = await app_module._get_product(_EK_PRODUCT)
    assert summary.stale_since == old
    assert summary.error
    assert summary.price_uah == 9500
    assert summary.total_diff == -1000
    assert summary.ek_price_url is None


async def test_ek_data_is_cached_for_both_link_forms(client, fake_hotline, app_module):
    _set_ek(fake_hotline)
    first = await app_module._get_ek_data(_EK_URL)
    second = await app_module._get_ek_data("https://ek.ua/SOME-ITEM.htm")
    assert first == second
    assert first["low"] == 11000
    assert [u for u in fake_hotline.requested if "ek.ua" in u] == [_EK_URL]


async def test_price_alerts_never_use_ek(client, fake_hotline, app_module, monkeypatch):
    send_mock = Mock()
    monkeypatch.setattr(app_module, "send_price_alert", send_mock)
    _set_ek(fake_hotline)
    await config_create(
        {"products": [{"url": _URL, "ek_url": _EK_URL, "target_price": 20000}]},
        owner_discord_email="buyer@example.com",
    )
    await app_module._check_price_alerts()
    send_mock.assert_not_called()
    assert _EK_URL not in fake_hotline.requested


async def test_cache_failure_with_ek_link_is_an_error_row(
    client, app_module, monkeypatch
):
    async def _raise(*_args, **_kwargs):
        raise ConnectionError("redis is down")

    monkeypatch.setattr(app_module._cache, "get", _raise)
    summary = await app_module._get_product(_EK_PRODUCT)
    assert summary.error == "redis is down"
