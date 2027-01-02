"""HTTP route tests via FastAPI TestClient."""

from datetime import UTC, datetime, timedelta

import sqlalchemy


def _create_config(client, owner="u1", email=None):
    headers = {"X-Discord-User-Id": owner}
    if email:
        headers["X-Discord-Email"] = email
    resp = client.post("/", headers=headers, follow_redirects=False)
    return resp.headers["location"].split("/")[1]


# ── landing / create / import / logout ──────────────────────────────────────


def test_landing_page_anonymous(client):
    resp = client.get("/")
    assert resp.status_code == 200


def test_landing_lists_only_own_configs(client):
    config_id = _create_config(client, owner="owner-1")

    resp_owner = client.get("/", headers={"X-Discord-User-Id": "owner-1"})
    assert config_id in resp_owner.text

    resp_anon = client.get("/")
    assert config_id not in resp_anon.text


def test_create_config_redirects_to_edit(client):
    resp = client.post("/", headers={"X-Discord-User-Id": "u1"}, follow_redirects=False)
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert location.endswith("/edit")
    config_id = location.split("/")[1]

    edit_resp = client.get(f"/{config_id}/edit", headers={"X-Discord-User-Id": "u1"})
    assert edit_resp.status_code == 200


def test_import_yaml_happy_path(client):
    yaml_body = b"products:\n  - url: https://hotline.ua/ua/cat/some-item/\n"
    resp = client.post(
        "/import",
        files={"file": ("cfg.yaml", yaml_body, "text/yaml")},
        headers={"X-Discord-User-Id": "u1"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    config_id = resp.headers["location"].split("/")[1]

    edit_resp = client.get(f"/{config_id}/edit", headers={"X-Discord-User-Id": "u1"})
    assert "some-item" in edit_resp.text


def test_import_yaml_with_name(client):
    yaml_body = (
        b"name: Laptops\nproducts:\n  - url: https://hotline.ua/ua/cat/some-item/\n"
    )
    resp = client.post(
        "/import",
        files={"file": ("cfg.yaml", yaml_body, "text/yaml")},
        headers={"X-Discord-User-Id": "u1"},
        follow_redirects=False,
    )
    config_id = resp.headers["location"].split("/")[1]
    edit_resp = client.get(f"/{config_id}/edit", headers={"X-Discord-User-Id": "u1"})
    assert "Laptops" in edit_resp.text


def test_import_invalid_yaml_returns_400(client):
    resp = client.post(
        "/import",
        files={"file": ("cfg.yaml", b"not: valid: yaml: at: all: ][", "text/yaml")},
        headers={"X-Discord-User-Id": "u1"},
    )
    assert resp.status_code == 400


def test_import_missing_required_field_returns_400(client):
    resp = client.post(
        "/import",
        files={
            "file": ("cfg.yaml", b"products:\n  - title: no url here\n", "text/yaml")
        },
        headers={"X-Discord-User-Id": "u1"},
    )
    assert resp.status_code == 400


def test_logout_clears_cookie(client):
    resp = client.post("/logout", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].endswith("/")
    set_cookie = resp.headers.get("set-cookie", "")
    assert "zw_session=" in set_cookie
    assert "Max-Age=0" in set_cookie or "max-age=0" in set_cookie.lower()


# ── dashboard ────────────────────────────────────────────────────────────────


def test_dashboard_404_for_unknown_config(client):
    resp = client.get("/00000000-0000-0000-0000-000000000000")
    assert resp.status_code == 404


def test_dashboard_empty_products_200(client):
    config_id = _create_config(client)
    resp = client.get(f"/{config_id}")
    assert resp.status_code == 200


def test_dashboard_renders_chart_price(client, fake_hotline):
    recent = (datetime.now(UTC) - timedelta(days=1)).strftime("%d.%m.%Y")
    fake_hotline.set_chart(
        "some-item",
        {
            "priceUAH": [[recent, 999]],
            "minPriceUAH": [[recent, 900]],
            "priceUSD": [[recent, 25]],
            "quantity": [[recent, 3]],
        },
    )
    config_id = _create_config(client, owner="u1")
    client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "u1"},
        json={"products": [{"url": "https://hotline.ua/ua/cat/some-item/"}]},
    )
    resp = client.get(f"/{config_id}")
    assert resp.status_code == 200
    assert "999" in resp.text


def test_dashboard_stale_price_uses_client_side_i18n_hook(client, fake_hotline):
    old = (datetime.now(UTC) - timedelta(days=10)).strftime("%d.%m.%Y")
    fake_hotline.set_chart(
        "some-item", {"priceUAH": [[old, 999]], "priceUSD": [], "quantity": []}
    )
    config_id = _create_config(client, owner="u1")
    client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "u1"},
        json={"products": [{"url": "https://hotline.ua/ua/cat/some-item/"}]},
    )
    resp = client.get(f"/{config_id}")
    assert f'data-i18n-stale data-date="{old}"' in resp.text


# ── chart ────────────────────────────────────────────────────────────────────


def test_chart_404_for_unknown_config(client):
    resp = client.get("/00000000-0000-0000-0000-000000000000/chart/some-slug")
    assert resp.status_code == 404


def test_chart_matched_product_uses_its_title(client, fake_hotline):
    fake_hotline.set_chart(
        "some-item", {"priceUAH": [], "priceUSD": [], "quantity": []}
    )
    config_id = _create_config(client, owner="u1")
    client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "u1"},
        json={
            "products": [
                {"url": "https://hotline.ua/ua/cat/some-item/", "title": "My Title"}
            ]
        },
    )
    resp = client.get(f"/{config_id}/chart/some-item")
    assert resp.status_code == 200
    assert "My Title" in resp.text


def test_chart_unmatched_slug_still_renders(client, fake_hotline):
    config_id = _create_config(client)
    resp = client.get(f"/{config_id}/chart/no-such-product")
    assert resp.status_code == 200


# ── edit / ownership ─────────────────────────────────────────────────────────


def test_edit_404_for_unknown_config(client):
    resp = client.get(
        "/00000000-0000-0000-0000-000000000000/edit",
        headers={"X-Discord-User-Id": "u1"},
    )
    assert resp.status_code == 404


def test_edit_403_for_non_owner(client):
    config_id = _create_config(client, owner="owner-1")
    resp = client.get(f"/{config_id}/edit", headers={"X-Discord-User-Id": "other-user"})
    assert resp.status_code == 403


def test_edit_401_for_owned_config_without_header(client):
    config_id = _create_config(client, owner="owner-1")
    resp = client.get(f"/{config_id}/edit")
    assert resp.status_code == 401


def test_edit_200_for_owner(client):
    config_id = _create_config(client, owner="owner-1")
    resp = client.get(f"/{config_id}/edit", headers={"X-Discord-User-Id": "owner-1"})
    assert resp.status_code == 200


# ── save ─────────────────────────────────────────────────────────────────────


def test_save_happy_path_persists_and_redirects(client):
    config_id = _create_config(client, owner="owner-1")
    resp = client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "owner-1"},
        json={"products": [{"url": "https://hotline.ua/ua/cat/some-item/"}]},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/{config_id}"

    edit_resp = client.get(
        f"/{config_id}/edit", headers={"X-Discord-User-Id": "owner-1"}
    )
    assert "some-item" in edit_resp.text


def test_save_name_persists_and_shows_up_everywhere(client):
    config_id = _create_config(client, owner="owner-1")
    client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "owner-1"},
        json={"products": [], "name": "Laptops"},
    )

    edit_resp = client.get(
        f"/{config_id}/edit", headers={"X-Discord-User-Id": "owner-1"}
    )
    assert "Laptops" in edit_resp.text

    dashboard_resp = client.get(f"/{config_id}")
    assert "Laptops" in dashboard_resp.text

    landing_resp = client.get("/", headers={"X-Discord-User-Id": "owner-1"})
    assert "Laptops" in landing_resp.text


def test_save_empty_name_clears_it(client):
    config_id = _create_config(client, owner="owner-1")
    client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "owner-1"},
        json={"products": [], "name": "Laptops"},
    )
    client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "owner-1"},
        json={"products": [], "name": ""},
    )
    edit_resp = client.get(
        f"/{config_id}/edit", headers={"X-Discord-User-Id": "owner-1"}
    )
    assert "Laptops" not in edit_resp.text


def test_save_invalid_product_returns_422(client):
    config_id = _create_config(client, owner="owner-1")
    resp = client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "owner-1"},
        json={"products": [{"title": "missing url"}]},
    )
    assert resp.status_code == 422


def test_save_404_for_unknown_config(client):
    resp = client.post(
        "/00000000-0000-0000-0000-000000000000/save",
        json={"products": []},
        headers={"X-Discord-User-Id": "u1"},
    )
    assert resp.status_code == 404


def test_save_403_for_non_owner(client):
    config_id = _create_config(client, owner="owner-1")
    resp = client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "other"},
        json={"products": []},
    )
    assert resp.status_code == 403


def test_save_refreshes_owner_email(client, database_url):
    config_id = _create_config(client, owner="owner-1")
    client.post(
        f"/{config_id}/save",
        headers={
            "X-Discord-User-Id": "owner-1",
            "X-Discord-Email": "owner@example.com",
        },
        json={"products": []},
    )
    sync_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = sqlalchemy.create_engine(sync_url)
    with engine.connect() as conn:
        email = conn.execute(
            sqlalchemy.text("SELECT owner_discord_email FROM configs WHERE id = :id"),
            {"id": config_id},
        ).scalar_one()
    engine.dispose()
    assert email == "owner@example.com"


# ── delete ───────────────────────────────────────────────────────────────────


def test_delete_403_for_non_owner(client):
    config_id = _create_config(client, owner="owner-1")
    resp = client.post(f"/{config_id}/delete", headers={"X-Discord-User-Id": "other"})
    assert resp.status_code == 403


def test_delete_happy_path(client):
    config_id = _create_config(client, owner="owner-1")
    resp = client.post(
        f"/{config_id}/delete",
        headers={"X-Discord-User-Id": "owner-1"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].endswith("/")

    resp = client.get(f"/{config_id}")
    assert resp.status_code == 404


# ── identity header and product URL restrictions ─────────────────────────────


def test_gated_routes_answer_401_without_user_header(client):
    config_id = _create_config(client, owner="owner-1")
    yaml_file = {"file": ("cfg.yaml", b"products: []\n", "text/yaml")}
    assert client.post("/").status_code == 401
    assert client.post("/import", files=yaml_file).status_code == 401
    assert client.post(f"/{config_id}/save", json={"products": []}).status_code == 401
    assert client.post(f"/{config_id}/delete").status_code == 401
    assert client.get(f"/{config_id}").status_code == 200  # sharing stays open


def test_config_without_owner_is_not_editable_by_anyone(client, database_url):
    config_id = _create_config(client, owner="owner-1")
    engine = sqlalchemy.create_engine(
        database_url.replace("postgresql://", "postgresql+psycopg://")
    )
    with engine.begin() as conn:
        conn.execute(
            sqlalchemy.text(
                "UPDATE configs SET owner_discord_user_id = NULL WHERE id = :id"
            ),
            {"id": config_id},
        )
    engine.dispose()
    headers = {"X-Discord-User-Id": "someone"}
    assert client.get(f"/{config_id}/edit", headers=headers).status_code == 403
    assert client.post(f"/{config_id}/delete", headers=headers).status_code == 403


def test_save_rejects_url_outside_hotline(client):
    config_id = _create_config(client, owner="owner-1")
    resp = client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "owner-1"},
        json={"products": [{"url": "http://redis:6379/"}]},
    )
    assert resp.status_code == 422


def test_import_rejects_url_outside_hotline(client):
    resp = client.post(
        "/import",
        files={
            "file": ("cfg.yaml", b"products:\n  - http://127.0.0.1/a\n", "text/yaml")
        },
        headers={"X-Discord-User-Id": "u1"},
        follow_redirects=False,
    )
    assert resp.status_code == 400


def test_invalid_stored_url_is_skipped_not_fetched(app_module):
    data = {
        "products": [
            {"url": "http://redis:6379/"},
            {"url": "https://hotline.ua/ua/cat/some-item/"},
        ]
    }
    urls = [p.url for p in app_module._db_to_products(data)]
    assert urls == ["https://hotline.ua/ua/cat/some-item/"]


# ── ek.ua link ───────────────────────────────────────────────────────────────

_EK_URL = "https://ek.ua/ua/SOME-ITEM.htm"


def test_save_persists_ek_url(client):
    config_id = _create_config(client, owner="u1")
    headers = {"X-Discord-User-Id": "u1"}
    resp = client.post(
        f"/{config_id}/save",
        headers=headers,
        json={
            "products": [
                {"url": "https://hotline.ua/ua/cat/some-item/", "ek_url": _EK_URL}
            ]
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert (
        f'value="{_EK_URL}"' in client.get(f"/{config_id}/edit", headers=headers).text
    )


def test_import_persists_ek_url(client):
    content = (
        "products:\n  - url: https://hotline.ua/ua/cat/some-item/\n"
        f"    ek_url: {_EK_URL}\n"
    )
    headers = {"X-Discord-User-Id": "u1"}
    resp = client.post(
        "/import",
        files={"file": ("cfg.yaml", content.encode(), "text/yaml")},
        headers=headers,
        follow_redirects=False,
    )
    assert (
        f'value="{_EK_URL}"'
        in client.get(resp.headers["location"], headers=headers).text
    )


def test_save_rejects_ek_url_outside_ek(client):
    config_id = _create_config(client, owner="u1")
    resp = client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "u1"},
        json={
            "products": [
                {
                    "url": "https://hotline.ua/ua/cat/some-item/",
                    "ek_url": "http://redis:6379/",
                }
            ]
        },
    )
    assert resp.status_code == 422


def _save_item(client, **fields) -> str:
    """Create a config with one product and return its id."""
    config_id = _create_config(client, owner="u1")
    resp = client.post(
        f"/{config_id}/save",
        headers={"X-Discord-User-Id": "u1"},
        json={"products": [{"url": "https://hotline.ua/ua/cat/some-item/", **fields}]},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    return config_id


def test_dashboard_labels_ek_price_and_counts_it_in_totals(client, fake_hotline):
    old = (datetime.now(UTC) - timedelta(days=10)).strftime("%d.%m.%Y")
    week_ago = (datetime.now(UTC) - timedelta(days=7)).date().isoformat()
    fake_hotline.set_chart(
        "some-item", {"priceUAH": [[old, 999]], "priceUSD": [], "quantity": []}
    )
    fake_hotline.set_ek_page(_EK_URL, 11000, 13000, [(week_ago, 12000)])
    config_id = _save_item(client, ek_url=_EK_URL, count=2, purchase_price=10000)

    page = client.get(f"/{config_id}").text
    body, footer = page.split("<tfoot>")
    assert f'class="source-label" href="{_EK_URL}"' in body
    assert "row-error" not in body
    for amount in (24000, 20000, 4000):  # total, purchase total, change
        assert f"{amount:,} ₴".replace(",", "\xa0") in footer


_GRAPHQL_URL = "https://hotline.ua/svc/frontend-api/graphql"
_EK_POINTS = [("2025-01-06", 5000), ("2026-12-28", 12500)]  # +150%


def _set_hotline_history(fake_hotline) -> None:
    fake_hotline.set_chart(
        "some-item",
        {
            "priceUAH": [["01.01.2024", 4000], ["02.01.2027", 12000]],  # +200%
            "priceUSD": [["01.01.2024", 100], ["02.01.2027", 280]],
            "quantity": [],
        },
    )


def test_chart_shows_both_sources_and_growth(client, fake_hotline):
    _set_hotline_history(fake_hotline)
    fake_hotline.set_ek_page(_EK_URL, 11000, 13000, _EK_POINTS)
    config_id = _save_item(client, ek_url=_EK_URL)
    page = client.get(f"/{config_id}/chart/some-item").text
    assert '[["2025-01-06", 5000.0], ["2026-12-28", 12500.0]]' in page
    assert f'href="{_EK_URL}"' in page
    assert "+200%" in page
    assert "01.01.2024" in page
    assert "+150%" in page
    assert "06.01.2025" in page


def test_chart_without_ek_link(client, fake_hotline):
    _set_hotline_history(fake_hotline)
    config_id = _save_item(client)
    page = client.get(f"/{config_id}/chart/some-item").text
    assert "+200%" in page
    assert "const ekSeries = [];" in page
    assert not [u for u in fake_hotline.requested if "ek.ua" in u]


def test_chart_with_ek_blocked_shows_hotline_only(client, fake_hotline):
    _set_hotline_history(fake_hotline)
    fake_hotline.set_status(_EK_URL, 403)
    config_id = _save_item(client, ek_url=_EK_URL)
    resp = client.get(f"/{config_id}/chart/some-item")
    assert resp.status_code == 200
    assert "+200%" in resp.text
    assert "const ekSeries = [];" in resp.text


def test_chart_with_hotline_down_shows_ek_only(client, fake_hotline):
    fake_hotline.set_status(_GRAPHQL_URL, 500)
    fake_hotline.set_ek_page(_EK_URL, None, None, _EK_POINTS)
    config_id = _save_item(client, ek_url=_EK_URL)
    resp = client.get(f"/{config_id}/chart/some-item")
    assert resp.status_code == 200
    assert "+150%" in resp.text
    assert "const uahSeries = [];" in resp.text


def test_chart_with_both_sources_down_is_502(client, fake_hotline):
    fake_hotline.set_status(_GRAPHQL_URL, 500)
    fake_hotline.set_status(_EK_URL, 403)
    config_id = _save_item(client, ek_url=_EK_URL)
    assert client.get(f"/{config_id}/chart/some-item").status_code == 502
