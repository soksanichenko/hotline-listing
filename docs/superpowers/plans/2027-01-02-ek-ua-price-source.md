# ek.ua Price Source Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show ek.ua price history and growth on the chart page, and fill dashboard prices from ek.ua when Hotline has no fresh ones.

**Architecture:** `ek_parser.py` turns an ek.ua product page into a small JSON-serializable dict. `client.py` fetches the page, `app.py` caches the dict and uses it in two places: the dashboard fallback and the chart route.

**Tech Stack:** Python 3.12, FastAPI, Pydantic, httpx, Jinja2, Chart.js 4.4.7, pytest. No new dependencies.

**Spec:** `docs/superpowers/specs/2027-01-02-ek-ua-price-history-design.md`

## Global Constraints

- Accepted links: `https://ek.ua/<PRODUCT>.htm` and `https://ek.ua/ua/<PRODUCT>.htm` only.
- Never execute page JavaScript; never follow redirects to ek.ua targets.
- Cache key `hotline:ek:{page}`, TTL `cache_ttl`.
- A weekly point older than 14 days is not fresh.
- Price alerts, sparklines and the database schema do not change.
- User-facing text in UK, EN and RU. Code follows the repository's double-quote ruff style.

## Review Focus

1. Hotline answers `{"chart": null}` (an unknown slug): today this crashes the dashboard; expect an error row, or ek.ua prices when linked. Task 3.
2. Hotline is down but ek.ua has history: the chart page shows the ek.ua line, not 502. Task 4.
3. ek.ua answers 403, 404 or a captcha page: same result as without a link. Tasks 3 and 4.
4. A product out of stock on ek.ua (history, but no offers): no dashboard fallback, the chart line still works. Tasks 1 and 3.
5. ek.ua weekly average outside the current offer range after a jump: the price is limited to the range. Task 3.

---

### Task 1: Parse an ek.ua page

**Files:**
- Create: `sources/src/hotline_prices/ek_parser.py`, `tests/test_ek_parser.py`, `tests/fixtures/ek_samsung_980_pro_page.html` (real page cut down to its JSON-LD and `EKCharts.init` scripts)

**Interfaces:**
- Produces: `parse_ek_page(html: str) -> EkData`, where `EkData` is a `TypedDict` with `low: float | None`, `high: float | None`, `count: int`, `history: list[list]` (`[iso_date, avg]`, oldest first)

- [ ] **Step 1: Write the failing tests**
  - Fixture: `low == 11550`, `high == 12709`, `count == 3`, `history[-1] == ["2026-12-27", 12021.0]`, `len(history) == 89` (105 points minus 16 filler ones).
  - Leading points whose min, max and avg all equal the last point's are dropped; the same values in the middle stay.
  - Constant series of 3 points: only the last remains.
  - History without JSON-LD: `low is None`, `count == 0`, history present.
  - `""`, a page without a chart, and malformed JSON-LD: empty result, no exception.
- [ ] **Step 2: Run** `.venv/bin/python3 -m pytest tests/test_ek_parser.py`. Expected: import error.
- [ ] **Step 3: Implement.** Points match `{"date":<ms>,"min":"..","max":"..","avg":".."}`; dates are UTC. Prices come from the JSON-LD object whose `offers` has `@type` `AggregateOffer`.
- [ ] **Step 4: Run the same command.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: parse ek.ua product pages`

### Task 2: The `ek_url` field

**Files:**
- Modify: `sources/src/hotline_prices/config.py`, `sources/templates/edit.html` (both row templates, `collectProducts`, `toYaml`), `sources/static/i18n.js`
- Test: `tests/test_config.py`, `tests/test_app_routes.py`

**Interfaces:**
- Produces: `ProductConfig.ek_url: str | None = None`

- [ ] **Step 1: Write the failing tests**
  - Accepted: `https://ek.ua/SAMSUNG-MZ-V8P1T0BW.htm`, `https://ek.ua/ua/SAMSUNG-MZ-V8P1T0BW.htm`, `None`.
  - Rejected: `http://` scheme, `https://ek.ua.example.com/A.htm`, `https://user@ek.ua/A.htm`, `https://ek.ua:8080/A.htm`, `https://ek.ua/ua/prices/a/`, `https://ek.ua/ek-list.php?search_=a`, `https://ek.ua/A.htm?x=1`.
  - `/save` and `/import` with `ek_url`: the edit page contains the link. `/save` with a bad one: 422.
- [ ] **Step 2: Run** `.venv/bin/python3 -m pytest tests/test_config.py tests/test_app_routes.py`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** Label key `label_ek_url`: "URL на ek.ua (опціонально)", "URL on ek.ua (optional)", "URL на ek.ua (необязательно)".
- [ ] **Step 4: Run the same command.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: add an optional ek.ua link to products`

### Task 3: Dashboard fallback

**Files:**
- Modify: `sources/src/hotline_prices/client.py`, `app.py`, `models.py`, `sources/templates/dashboard.html`, `sources/static/style.css`
- Test: `tests/conftest.py`, `tests/test_client.py`, `tests/test_app_pricing.py`, `tests/test_app_routes.py`

**Interfaces:**
- Consumes: `parse_ek_page`, `EkData`, `ProductConfig.ek_url`
- Produces:
  - `client.fetch_ek_page(client: httpx.AsyncClient, url: str) -> EkData`
  - `client.fetch_chart` raises `ValueError` when `chart` is null
  - `app._get_ek_data(url: str) -> EkData | None` (cached; `None` on failure)
  - `ProductSummary.ek_price_url: str | None = None`, set only when the price came from ek.ua
  - `FakeHotline.set_ek_page(url, low, high, points)` and `FakeHotline.set_status(url, code)` in `conftest.py`

- [ ] **Step 1: Write the failing tests** for `_get_product`, with low 11000, high 13000 and a recent average of 12000 unless stated
  - Stale chart, no Hotline offers: `error is None`, `price_uah == 12000`, `min_price_uah == 11000`, `quantity` is the offer count, `price_usd == 0`, `ek_price_url` is the link.
  - Same result when the Hotline request raises and when its chart is null.
  - Stale chart with Hotline offers, and a fresh chart: ek.ua is not requested, `ek_price_url is None`.
  - Average 15000: price 13000. Average 9000: price 11000.
  - Latest point 15 days old, no current offers, or a 403: today's error row, including the last known price used for the change column.
  - Chart null without a link: an error row, not an exception.
  - A second call is served from the cache; `/ua/` and plain links share one entry.
  - Dashboard HTML: the label links to ek.ua, and the footer totals include the row.
  - `_check_price_alerts` never requests ek.ua.
- [ ] **Step 2: Run** `.venv/bin/python3 -m pytest tests/test_client.py tests/test_app_pricing.py tests/test_app_routes.py`. Expected: the new tests fail.
- [ ] **Step 3: Implement** the order from the spec: fresh chart, Hotline offers, ek.ua, error row.
- [ ] **Step 4: Run the same command.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: fill dashboard prices from ek.ua when Hotline is stale`

### Task 4: Chart page

**Files:**
- Modify: `sources/src/hotline_prices/app.py`, `sources/templates/chart.html`, `sources/static/i18n.js`, `sources/static/style.css`, `README.md`, `CLAUDE.md`
- Test: `tests/test_app_helpers.py`, `tests/test_app_routes.py`

**Interfaces:**
- Consumes: `_get_ek_data`, `FakeHotline.set_ek_page`, `FakeHotline.set_status`
- Produces: `app._growth(series: list) -> dict | None` with `pct: float` and `since: str` (ISO date); template variables `ek_url`, `ek_series`, `hotline_growth`, `ek_growth`

- [ ] **Step 1: Write the failing tests**
  - `_growth([["2024-01-01", 4650], ["2027-01-02", 11917]])`: `since == "2024-01-01"`, `round(pct) == 156`. Falling prices give a negative value. Empty, one-point and zero-start series give `None`.
  - Chart page with ek.ua data: contains the series, the link and both growth values.
  - Without a link, and with ek.ua answering 403: 200, no ek.ua growth.
  - Hotline fails with ek.ua history: 200 with the ek.ua series. Hotline fails without it: 502, as today.
- [ ] **Step 2: Run** `.venv/bin/python3 -m pytest tests/test_app_helpers.py tests/test_app_routes.py`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** Datasets use `{x: <UTC ms>, y}` on a `linear` x scale with dates formatted in UTC; tooltips use the nearest point on x. Labels: "Hotline, ₴", "ek.ua, ₴", "Hotline, $". The word before the date comes from the i18n key `growth_since`: "з", "since", "с".
- [ ] **Step 4: Run the same command.** Expected: PASS.
- [ ] **Step 5: Check in a browser** with real data for Samsung 990 PRO: both lines, tooltips, growth, language switch, a phone-width window, and the editor field and dashboard label.
- [ ] **Step 6: Update `README.md` and `CLAUDE.md`**: the new field, module, fallback order and filler points.
- [ ] **Step 7: Run the full suite and** `uvx pre-commit run --all-files`. Expected: all pass.
- [ ] **Step 8: Commit** `feat: show ek.ua history and price growth on the chart`
