# ek.ua as a second price source

## Intent

The owner wants to see how product prices have grown over time. No decision or
notification hangs on it: it is a historical view. The same source should also fill the
dashboard prices when Hotline has no fresh ones.

Two things get in the way today:

- The chart uses a category axis, so points are evenly spaced regardless of their
  dates. Hotline returns sparse points for 2024-2025 and almost daily ones for 2026,
  which squeezes two years of growth into the left edge.
- Hotline is the only source, and its series contains gaps and outliers.

## Goals

- A true time scale on the chart page.
- An optional ek.ua line next to the Hotline one.
- Growth in percent for each source, with the date it is counted from.
- Dashboard prices from ek.ua when Hotline has no fresh data.

## Non-goals

- Changes to sparklines or price alerts: alerts keep using Hotline offers only.
- Other shops (Telemart, Rozetka and so on).
- Storing our own price history in the database.
- Automatic search for the ek.ua page: its robots.txt disallows search.
- Removing outliers from the Hotline series; they stay visible as they are.

## Approaches

- **A. Fix the chart only.** Cheapest, no new source. 2025 stays sparse and there is
  nothing to check outliers against.
- **B. A plus an ek.ua line (picked by the owner).** An even weekly series for two years
  and an independent check. Costs a manually pasted link per product and one more
  parser that can break.

## Design

**Config.** `ProductConfig` gets `ek_url: str | None = None`. Only
`https://ek.ua/<PRODUCT>.htm` and `https://ek.ua/ua/<PRODUCT>.htm` are accepted, because
the server fetches the URL. It is stored in the existing JSONB, so no migration is
needed. YAML import and export support it.

**Editor.** One optional field, "URL on ek.ua", translated to UK, EN and RU.

**Parsing.** A new module, `ek_parser.py`, reads the `{date, min, max, avg}` points that
the product page embeds in its `EKCharts.init(...)` call, as text and JSON, without
executing JavaScript. We use `avg`, the closest match to Hotline's `priceUAH`.
When ek.ua has no early data it fills the start with a copy of the latest point (seen
on 2 of 4 products, 16 weeks each). Leading points identical to the last one are
dropped; the last point is always kept.

The current `lowPrice`, `highPrice` and `offerCount` come from the page's JSON-LD.

**Fetching.** When the chart page is opened, or when the dashboard needs the fallback
below. No redirects are followed. Prices and history come from one request and are cached
in Redis together for `cache_ttl` (1 hour) under `hotline:ek:{page}`. On any failure the
error is logged and the app behaves as it does without an ek.ua link.

**Dashboard fallback.** The order is: a fresh Hotline chart, then Hotline seller offers
(as today, when the chart is stale), then ek.ua. ek.ua is also used when the Hotline chart
request fails or returns no data. From ek.ua:

- Price: the latest weekly `avg`, limited to the current `lowPrice`-`highPrice` range.
  The median of offers is not available: the page lists only the first 5 of them. A
  weekly point older than 14 days does not count as fresh.
- Min price: the current `lowPrice`.
- Total and change: calculated from the price as usual, and the row counts in the footer.
- USD price: 0, as in the existing offers fallback.

Such a row has no error badge; a small "ek.ua" label linking to the product page is shown
next to the price. If ek.ua has no usable data either, today's error row is shown.

Buy total needs no source (purchase price x count) and is already shown in every row. Only
the footer sum skips rows with an error, so a row filled from ek.ua is counted there again.

**Chart.** The x axis becomes a linear scale over timestamps with date labels, so no
date adapter dependency is added. Lines: Hotline UAH, ek.ua UAH (same axis), Hotline USD.
An ek.ua link is added to the header next to the Hotline one.

**Growth.** Above the chart, per source: the last point against the first one, for
example "Hotline +156% since 01.01.2024". The start dates differ between sources, so
each is always shown. Hidden when a series has fewer than two points.

## Testing

- Parser: a trimmed real page as a fixture, filler at the start, a constant series, a
  page without a chart.
- Config: accepted and rejected `ek_url` values.
- Dashboard fallback: each step of the order, a failed Hotline request, an old weekly
  point, price limiting, footer totals, the label; alerts never use ek.ua.
- Routes: the chart with ek.ua data, without a link, and with ek.ua failing; saving and
  importing `ek_url`.
- The chart page checked in a browser.

## Left to the builder

Colors, exact wording, and the structure of the parsing code.
