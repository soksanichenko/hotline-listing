"""FastAPI application: multi-tenant Hotline price dashboard."""

import asyncio
import logging
import os
import statistics
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import httpx
import yaml
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from .cache import Cache
from .client import extract_path, fetch_chart, fetch_ek_page, fetch_offer_prices
from .config import AppConfig, ProductConfig
from .db import (
    config_create,
    config_delete,
    config_get,
    config_get_owner,
    config_set_alert_state,
    config_update,
    configs_list_for_owner,
    configs_list_with_owner_email,
    create_db_if_not_exists,
    init_db,
)
from .ek_parser import EkData
from .models import ProductSummary
from .notifications import send_price_alert

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).parent.parent.parent
_ROOT_PATH = os.getenv("ROOT_PATH", "")
config = AppConfig.from_yaml(Path(os.getenv("CONFIG_PATH", "config.yaml")))

templates = Jinja2Templates(directory=_ROOT / "templates")
_cache: Cache | None = None
_http: httpx.AsyncClient | None = None
_ek_http: httpx.AsyncClient | None = None
_scheduler: AsyncIOScheduler | None = None


# ── Jinja2 filters ────────────────────────────────────────────────────────────


def _fmt_uah(value: float) -> str:
    return f"{value:,.0f} ₴".replace(",", " ")


def _fmt_usd(value: float) -> str:
    return f"${value:,.2f}"


def _sparkline(prices: list[float]) -> str:
    if len(prices) < 2:
        return ""
    mn, mx = min(prices), max(prices)
    rng = mx - mn or 1
    w, h = 90, 28
    pts = [
        f"{i / (len(prices) - 1) * w:.1f},{h - (p - mn) / rng * (h - 4) - 2:.1f}"
        for i, p in enumerate(prices)
    ]
    return " ".join(pts)


templates.env.filters["uah"] = _fmt_uah
templates.env.filters["usd"] = _fmt_usd
templates.env.filters["sparkline"] = _sparkline
# ROOT_PATH is set by the reverse proxy deployment (e.g., '/hotline-listing').
# Empty string means the app is served at the root.
templates.env.globals["root_path"] = os.getenv("ROOT_PATH", "")
templates.env.globals["static_version"] = os.getenv("STATIC_VERSION", "")


# ── Lifespan ──────────────────────────────────────────────────────────────────


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _cache, _http, _ek_http, _scheduler
    create_db_if_not_exists(config.sync_database_url)
    init_db(config.async_database_url)
    _cache = Cache(config.redis_url, config.cache_ttl)
    _http = httpx.AsyncClient(timeout=15.0)
    # ek.ua answers HTTP/1.1 requests with a Cloudflare challenge.
    _ek_http = httpx.AsyncClient(timeout=15.0, http2=True)
    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(
        _check_price_alerts, "interval", seconds=config.price_check_interval
    )
    _scheduler.start()
    yield
    _scheduler.shutdown()
    await _cache.close()
    await _http.aclose()
    await _ek_http.aclose()


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=_ROOT / "static"), name="static")


# ── Shared helpers ────────────────────────────────────────────────────────────


def _parse_hotline_date(ts: str) -> str:
    """Convert DD.MM.YYYY to ISO 8601 (YYYY-MM-DD) for JS Date parsing."""
    try:
        return datetime.strptime(ts, "%d.%m.%Y").replace(tzinfo=UTC).date().isoformat()
    except (ValueError, TypeError):
        return ts


def _normalize_series(series: list) -> list:
    return [[_parse_hotline_date(ts), price] for ts, price in series]


def _growth(series: list) -> dict | None:
    """Return the change from the first to the last [ISO date, price] point, in
    percent, or None when there is nothing to compare."""
    if len(series) < 2 or not series[0][1]:
        return None
    since, first = series[0]
    return {"pct": (series[-1][1] / first - 1) * 100, "since": since}


def _slug_to_title(path: str) -> str:
    return path.replace("-", " ").title()


_STALE_CHART_DAYS = 3
_OFFER_PRICES_TTL = 1800
_STALE_EK_DAYS = 14


def _chart_stale_since(uah_series: list) -> str | None:
    """Return the last price point's date string if it's older than
    _STALE_CHART_DAYS, else None. hotline.ua sometimes keeps updating a
    product's seller/quantity data while its price series silently stops
    moving, which would otherwise make us show/alert on a frozen price."""
    if not uah_series:
        return "—"
    last_date_str = uah_series[-1][0]
    try:
        last_date = (
            datetime.strptime(last_date_str, "%d.%m.%Y").replace(tzinfo=UTC).date()
        )
    except (ValueError, TypeError):
        return None
    if (datetime.now(UTC).date() - last_date).days > _STALE_CHART_DAYS:
        return last_date_str
    return None


async def _get_offer_prices(path: str, url: str) -> list[float]:
    """Return per-seller offer prices for a product, cached for _OFFER_PRICES_TTL
    — shorter than the chart cache_ttl, since this backs price-target alerts
    and should stay closer to price_check_interval's freshness.

    Empty list means "no data" (fetch/parse failure, or hotline.ua changed
    its page format) — callers treat that as a soft failure, not an error.
    """
    cache_key = f"hotline:offers:{path}"
    prices = await _cache.get(cache_key)
    if prices is None:
        try:
            prices = await fetch_offer_prices(_http, url)
        except Exception:
            logger.exception("Failed to fetch seller offers for %s", path)
            return []
        await _cache.set(cache_key, prices, ttl=_OFFER_PRICES_TTL)
    return prices


async def _get_ek_data(url: str) -> EkData | None:
    """Return prices and history from an ek.ua product page, cached for cache_ttl.

    None means the page could not be fetched; callers go on without ek.ua.
    """
    # The same product has a page with and without the /ua/ prefix.
    cache_key = f"hotline:ek:{url.rsplit('/', 1)[-1]}"
    try:
        data = await _cache.get(cache_key)
        if data is None:
            data = await fetch_ek_page(_ek_http, url)
            if data["low"] is None and not data["history"]:
                logger.warning("No prices parsed from ek.ua page %s", url)
            await _cache.set(cache_key, data)
    except Exception:
        logger.exception("Failed to get ek.ua data for %s", url)
        return None
    return data


async def _get_ek_summary(
    product: ProductConfig, price_history_uah: list[float]
) -> ProductSummary | None:
    """Build a summary from ek.ua, or None if it has no fresh price either."""
    if not product.ek_url:
        return None
    data = await _get_ek_data(product.ek_url)
    if not data or data["low"] is None or not data["history"]:
        return None
    last_date, avg = data["history"][-1]
    age = datetime.now(UTC).date() - date.fromisoformat(last_date)
    if age.days > _STALE_EK_DAYS:
        return None
    path = extract_path(product.url)
    return ProductSummary(
        path=path,
        title=product.title or _slug_to_title(path),
        hotline_url=product.url,
        # The average is up to a week old, so keep it within current offers.
        price_uah=min(max(avg, data["low"]), data["high"]),
        price_usd=0,
        quantity=data["count"],
        min_price_uah=data["low"],
        count=product.count,
        purchase_price=product.purchase_price,
        purchase_date=product.purchase_date,
        price_history_uah=price_history_uah,
        ek_price_url=product.ek_url,
    )


async def _get_product(product: ProductConfig) -> ProductSummary:
    path = extract_path(product.url)
    chart_key = f"hotline:chart:{path}"

    try:
        chart = await _cache.get(chart_key)
        if chart is None:
            chart = await fetch_chart(_http, path)
            await _cache.set(chart_key, chart)
    except Exception as exc:
        logger.exception("Failed to fetch chart for %s", path)
        if ek_summary := await _get_ek_summary(product, []):
            return ek_summary
        return ProductSummary(
            path=path,
            title=product.title or _slug_to_title(path),
            hotline_url=product.url,
            price_uah=0,
            price_usd=0,
            quantity=0,
            min_price_uah=0,
            count=product.count,
            purchase_price=product.purchase_price,
            purchase_date=product.purchase_date,
            error=str(exc),
        )

    uah_series = chart["priceUAH"]
    usd_series = chart["priceUSD"]
    qty_series = chart["quantity"]
    min_uah_series = chart.get("minPriceUAH", [])

    if stale_since := _chart_stale_since(uah_series):
        offer_prices = await _get_offer_prices(path, product.url)
        if offer_prices:
            return ProductSummary(
                path=path,
                title=product.title or _slug_to_title(path),
                hotline_url=product.url,
                price_uah=statistics.median(offer_prices),
                price_usd=0,
                quantity=len(offer_prices),
                min_price_uah=min(offer_prices),
                count=product.count,
                purchase_price=product.purchase_price,
                purchase_date=product.purchase_date,
                price_history_uah=[p for _, p in uah_series[-60:]],
            )
        if ek_summary := await _get_ek_summary(
            product, [p for _, p in uah_series[-60:]]
        ):
            return ek_summary
        return ProductSummary(
            path=path,
            title=product.title or _slug_to_title(path),
            hotline_url=product.url,
            # Last known (stale) price — kept out of the price/total columns
            # by the template's `error` gate, but still feeds price_diff so
            # the change-vs-purchase-price column isn't blanked too.
            price_uah=uah_series[-1][1] if uah_series else 0,
            price_usd=0,
            quantity=0,
            min_price_uah=0,
            count=product.count,
            purchase_price=product.purchase_price,
            purchase_date=product.purchase_date,
            error=f"Ціна застаріла (з {stale_since})",
            stale_since=stale_since,
        )

    return ProductSummary(
        path=path,
        title=product.title or _slug_to_title(path),
        hotline_url=product.url,
        price_uah=uah_series[-1][1] if uah_series else 0,
        price_usd=usd_series[-1][1] if usd_series else 0,
        quantity=qty_series[-1][1] if qty_series else 0,
        min_price_uah=min_uah_series[-1][1] if min_uah_series else 0,
        count=product.count,
        purchase_price=product.purchase_price,
        purchase_date=product.purchase_date,
        price_history_uah=[p for _, p in uah_series[-60:]],
    )


async def _check_price_alerts() -> None:
    """Background job: for every product with a target_price, notify the
    config owner by email once its price drops to or below that target.
    Re-arms once the price rises back above the target, so a later dip
    notifies again instead of staying silent forever.

    Compares against the real per-seller minimum price scraped from the
    product page (_get_offer_prices), not getChart's minPriceUAH — that
    GraphQL aggregate can lag the live lowest seller price by up to a day.
    """
    for cfg in await configs_list_with_owner_email():
        products = _db_to_products(cfg["data"])
        alert_state = dict(cfg["alert_state"])
        changed = False
        for product in products:
            if product.target_price is None:
                continue
            state = alert_state.get(product.url, {})
            path = extract_path(product.url)
            offer_prices = await _get_offer_prices(path, product.url)
            if not offer_prices:
                logger.warning("No seller offers parsed for %s", product.url)
                continue
            min_price = min(offer_prices)

            if min_price > product.target_price:
                if not state.get("armed", True):
                    alert_state[product.url] = {"armed": True}
                    changed = True
                continue

            if not state.get("armed", True):
                continue

            title = product.title or _slug_to_title(path)
            try:
                await asyncio.to_thread(
                    send_price_alert,
                    config,
                    cfg["owner_discord_email"],
                    title,
                    min_price,
                    product.url,
                )
            except Exception:
                logger.exception("Failed to send price alert for %s", product.url)
                continue
            alert_state[product.url] = {
                "armed": False,
                "last_notified_price": min_price,
                "notified_at": datetime.now(UTC).isoformat(),
            }
            changed = True

        if changed:
            await config_set_alert_state(cfg["id"], alert_state)


def _render_ctx(products: list[ProductSummary], request: Request, **extra) -> dict:
    ok = [p for p in products if not p.error]
    diffs = [p.total_diff for p in ok if p.total_diff is not None]
    purchases = [p.purchase_price * p.count for p in ok if p.purchase_price is not None]
    return {
        "request": request,
        "products": products,
        "total_uah": sum(p.total_uah for p in ok),
        "total_usd": sum(p.total_usd for p in ok),
        "total_purchase": sum(purchases) if purchases else None,
        "total_diff": sum(diffs) if diffs else None,
        "updated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "cache_ttl_min": config.cache_ttl // 60,
        **extra,
    }


def _db_to_products(data: dict) -> list[ProductConfig]:
    """Products of a stored config; invalid entries are skipped, not fetched."""
    products = []
    for item in data.get("products", []):
        try:
            products.append(ProductConfig(**item))
        except ValidationError:
            logger.warning("Skipping invalid stored product %r", item.get("url"))
    return products


def _require_user(request: Request) -> str:
    """Return the Discord user id set by the SSO gate, or raise 401."""
    user_id = request.headers.get("X-Discord-User-Id")
    if not user_id:
        raise HTTPException(status_code=401, detail="Discord login required")
    return user_id


async def _require_owner(config_id: UUID, request: Request) -> None:
    """Raise 401 without a user, 404 if the config doesn't exist, 403 if it
    isn't owned by that user."""
    user_id = _require_user(request)
    exists, owner = await config_get_owner(config_id)
    if not exists:
        raise HTTPException(status_code=404, detail="Config not found")
    if owner != user_id:
        raise HTTPException(status_code=403, detail="Not the owner of this config")


def _products_to_db(products: list[ProductConfig], name: str | None = None) -> dict:
    data = {
        "products": [
            {
                k: v
                for k, v in p.model_dump(mode="json").items()
                if v is not None or k in ("url", "count")
            }
            for p in products
        ]
    }
    if name:
        data["name"] = name
    return data


# ── Routes: landing ───────────────────────────────────────────────────────────


@app.get("/", response_class=HTMLResponse)
async def landing(request: Request) -> HTMLResponse:
    discord_user_id = request.headers.get("X-Discord-User-Id")
    my_configs = (
        await configs_list_for_owner(discord_user_id) if discord_user_id else []
    )
    return templates.TemplateResponse(
        request,
        "landing.html",
        {
            "request": request,
            "avatar_url": request.headers.get("X-Discord-Avatar-Url"),
            "my_configs": my_configs,
        },
    )


@app.post("/")
async def create_config(request: Request) -> RedirectResponse:
    """Create an empty config, owned by the requesting Discord user, and
    redirect to its editor."""
    config_id = await config_create(
        {"products": []},
        owner_discord_user_id=_require_user(request),
        owner_discord_email=request.headers.get("X-Discord-Email"),
    )
    return RedirectResponse(f"{_ROOT_PATH}/{config_id}/edit", status_code=303)


@app.post("/import")
async def import_yaml(file: UploadFile, request: Request) -> RedirectResponse:
    """Parse an uploaded YAML config and store it as a new config, owned by
    the requesting Discord user."""
    user_id = _require_user(request)
    raw = await file.read()
    try:
        data = yaml.safe_load(raw)
        products = [
            ProductConfig(**p) if isinstance(p, dict) else ProductConfig(url=p)
            for p in data.get("products", [])
            if p
        ]
        name = data.get("name")
    except Exception as exc:
        logger.exception("Failed to parse uploaded YAML config")
        raise HTTPException(status_code=400, detail=f"Invalid YAML: {exc}")
    config_id = await config_create(
        _products_to_db(products, name),
        owner_discord_user_id=user_id,
        owner_discord_email=request.headers.get("X-Discord-Email"),
    )
    return RedirectResponse(f"{_ROOT_PATH}/{config_id}/edit", status_code=303)


@app.post("/logout")
async def logout() -> RedirectResponse:
    """Clears the Discord-bridged `zw_session` cookie the portal set on
    zelgray.work — a purely local action, not a real Discord logout: this
    app has no session of its own to clear (no local login exists here at
    all), and as long as `portal_session` is still valid on
    meow-elite.club, the very next Discord-gated page load re-bridges a
    fresh `zw_session` automatically. Same cookie every zelgray.work-rooted
    gated service shares, so this also affects any of them open in the
    same browser — not a bug, that's the point of a root-domain-scoped
    session.
    """
    response = RedirectResponse(f"{_ROOT_PATH}/", status_code=303)
    response.delete_cookie("zw_session", domain="zelgray.work", path="/")
    return response


# ── Routes: dashboard ─────────────────────────────────────────────────────────


@app.get("/{config_id}", response_class=HTMLResponse)
async def dashboard(config_id: UUID, request: Request) -> HTMLResponse:
    data = await config_get(config_id)
    if data is None:
        raise HTTPException(status_code=404, detail="Config not found")

    product_cfgs = _db_to_products(data)
    products = list(await asyncio.gather(*[_get_product(p) for p in product_cfgs]))
    ctx = _render_ctx(products, request, config_id=config_id, name=data.get("name"))
    return templates.TemplateResponse(request, "dashboard.html", ctx)


# ── Routes: chart ─────────────────────────────────────────────────────────────


@app.get("/{config_id}/chart/{product_slug}", response_class=HTMLResponse)
async def product_chart(
    config_id: UUID, product_slug: str, request: Request
) -> HTMLResponse:
    data = await config_get(config_id)
    if data is None:
        raise HTTPException(status_code=404, detail="Config not found")

    product_cfgs = _db_to_products(data)
    matched = next(
        (p for p in product_cfgs if extract_path(p.url) == product_slug), None
    )
    title = matched.title if matched and matched.title else _slug_to_title(product_slug)
    hotline_url = matched.url if matched else None
    ek_url = matched.ek_url if matched else None
    ek_data = await _get_ek_data(ek_url) if ek_url else None
    ek_series = ek_data["history"] if ek_data else []

    chart_key = f"hotline:chart:{product_slug}"
    try:
        chart = await _cache.get(chart_key)
        if chart is None:
            chart = await fetch_chart(_http, product_slug)
            await _cache.set(chart_key, chart)
    except Exception as exc:
        logger.exception("Failed to fetch chart data for %s", product_slug)
        if not ek_series:
            raise HTTPException(
                status_code=502, detail=f"Failed to fetch chart data: {exc}"
            )
        chart = {}

    uah_series = _normalize_series(chart.get("priceUAH", []))
    return templates.TemplateResponse(
        request,
        "chart.html",
        {
            "request": request,
            "config_id": config_id,
            "title": title,
            "hotline_url": hotline_url,
            "ek_url": ek_url,
            "uah_series": uah_series,
            "ek_series": ek_series,
            "hotline_growth": _growth(uah_series),
            "ek_growth": _growth(ek_series),
            "usd_series": _normalize_series(chart.get("priceUSD", [])),
            "qty_series": chart.get("quantity", []),
        },
    )


# ── Routes: editor ────────────────────────────────────────────────────────────


@app.get("/{config_id}/edit", response_class=HTMLResponse)
async def edit_form(config_id: UUID, request: Request) -> HTMLResponse:
    await _require_owner(config_id, request)
    data = await config_get(config_id)
    if data is None:
        raise HTTPException(status_code=404, detail="Config not found")
    products = _db_to_products(data)
    return templates.TemplateResponse(
        request,
        "edit.html",
        {
            "request": request,
            "config_id": config_id,
            "products": products,
            "name": data.get("name"),
            "avatar_url": request.headers.get("X-Discord-Avatar-Url"),
        },
    )


@app.post("/{config_id}/save")
async def save_config(config_id: UUID, request: Request) -> RedirectResponse:
    """Accept JSON body {products: [...]} and persist to DB."""
    await _require_owner(config_id, request)
    body = await request.json()
    try:
        products = [ProductConfig(**p) for p in body.get("products", [])]
    except Exception as exc:
        logger.exception("Invalid product data for config %s", config_id)
        raise HTTPException(status_code=422, detail=str(exc))
    updated = await config_update(
        config_id,
        _products_to_db(products, body.get("name")),
        owner_discord_email=request.headers.get("X-Discord-Email"),
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Config not found")
    return RedirectResponse(f"{_ROOT_PATH}/{config_id}", status_code=303)


@app.post("/{config_id}/delete")
async def delete_config(config_id: UUID, request: Request) -> RedirectResponse:
    """Delete a config. Owner-only."""
    await _require_owner(config_id, request)
    await config_delete(config_id)
    return RedirectResponse(f"{_ROOT_PATH}/", status_code=303)
