"""Application configuration loaded from YAML."""

import re
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, field_validator, model_validator

_EK_PRODUCT_RE = re.compile(r"https://ek\.ua/(?:ua/)?[^/?#\s]+\.htm")


class ProductConfig(BaseModel):
    """Single product entry from config."""

    url: str
    title: str | None = None
    count: int = 1
    purchase_price: float | None = None
    purchase_date: date | None = None
    target_price: float | None = None
    ek_url: str | None = None

    @field_validator("url")
    @classmethod
    def _only_hotline(cls, url: str) -> str:
        """Accept only https hotline.ua pages: the server fetches this URL."""
        parts = urlsplit(url)
        host = parts.hostname or ""
        if not (
            parts.scheme == "https"
            and (host == "hotline.ua" or host.endswith(".hotline.ua"))
            and parts.netloc.lower() == host
        ):
            raise ValueError("url must be an https://hotline.ua/ product page")
        return url

    @field_validator("ek_url")
    @classmethod
    def _only_ek(cls, ek_url: str | None) -> str | None:
        """Accept only ek.ua product pages: the server fetches this URL."""
        if ek_url is not None and not _EK_PRODUCT_RE.fullmatch(ek_url):
            raise ValueError("ek_url must be an https://ek.ua/....htm product page")
        return ek_url


class AppConfig(BaseModel):
    """Top-level config model."""

    redis_url: str = "redis://localhost:6379"
    database_url: str = "postgresql://postgres:postgres@localhost:5432/hotline_prices"
    cache_ttl: int = 3600
    city_id: int = 154
    products: list[ProductConfig] = []
    price_check_interval: int = 1800
    smtp_host: str = "mail.zelgray.work"
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = "noreply@zelgray.work"

    @property
    def sync_database_url(self) -> str:
        """SQLAlchemy sync URL for psycopg3 (postgresql+psycopg://...)."""
        return self.database_url.replace("postgresql://", "postgresql+psycopg://", 1)

    @property
    def async_database_url(self) -> str:
        """SQLAlchemy async URL for psycopg3 (postgresql+psycopg_async://...)."""
        return self.database_url.replace(
            "postgresql://", "postgresql+psycopg_async://", 1
        )

    @model_validator(mode="before")
    @classmethod
    def _normalize_products(cls, data: dict) -> dict:
        """Accept both string URLs and {url, title} dicts."""
        products = data.get("products", [])
        data["products"] = [{"url": p} if isinstance(p, str) else p for p in products]
        return data

    @classmethod
    def from_yaml(cls, path: Path | str) -> "AppConfig":
        """Load config from a YAML file."""
        with open(path) as f:
            return cls(**yaml.safe_load(f))
