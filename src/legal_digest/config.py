"""Configuration schemas and loaders for feeds and runtime environment variables."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

SourceType = Literal["rsshub", "rss", "html_list", "json_list", "sitemap"]


class HtmlSelectorConfig(BaseModel):
    """Declarative CSS & regex rules for scraping static regulatory/law-firm list pages."""

    item_selector: str = "li, tr, article"
    title_selector: str = "a"
    link_selector: str = "a"
    date_selector: str | None = None
    date_regex: str = r"(\d{4}[-/年.]\d{1,2}[-/月.]\d{1,2}|\b\d{1,2}/\d{1,2}\s+\d{4}\b|\b\d{2}-\d{2}\b)"
    link_include_pattern: str | None = None
    content_selector: str | None = None
    fetch_detail: bool = False
    fetch_pdf_text: bool = False
    headers: dict[str, str] = Field(default_factory=dict)
    base_url: str | None = None
    document_write_unwrap: bool = False


HtmlListConfig = HtmlSelectorConfig


class JsonListConfig(BaseModel):
    """Declarative rules for scraping JSON, JSONP, or HTML-in-JSON API endpoints."""

    method: Literal["GET", "POST"] = "GET"
    params: dict[str, str | list[str]] = Field(default_factory=dict)
    form_data: dict[str, str | list[str]] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    jsonp_strip: bool = False
    items_path: str | None = None
    title_field: str | None = None
    link_fields: list[str] = Field(default_factory=list)
    date_field: str | None = None
    base_url: str | None = None
    html_field: str | None = None
    html: HtmlSelectorConfig | None = None
    content_selector: str | None = None
    fetch_detail: bool = False
    fetch_pdf_text: bool = False

    @model_validator(mode="after")
    def validate_json_list_fields(self) -> JsonListConfig:
        if self.html_field:
            if self.html is None:
                self.html = HtmlSelectorConfig()
        else:
            if not self.items_path:
                raise ValueError(
                    "JsonListConfig requires 'items_path' when 'html_field' is not set."
                )
            if not self.title_field:
                raise ValueError(
                    "JsonListConfig requires 'title_field' when 'html_field' is not set."
                )
            if not self.link_fields:
                raise ValueError(
                    "JsonListConfig requires non-empty 'link_fields' when 'html_field' is not set."
                )
        return self


class SitemapConfig(BaseModel):
    """Declarative rules for scraping XML sitemap feeds."""

    link_include_pattern: str | None = None
    title_strip_suffix: str | None = None
    content_selector: str | None = None
    fetch_detail: bool = True
    headers: dict[str, str] = Field(default_factory=dict)


class FeedConfig(BaseModel):
    """Definition of a single regulatory or law-firm information feed."""

    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    agency: str = Field(min_length=1)
    category: str = Field(min_length=1)
    source_type: SourceType = "rsshub"
    rsshub_route: str | None = None
    url: str | None = None
    priority: Literal["high", "medium", "low"] = "medium"
    enabled: bool = True
    max_items: int = Field(default=20, ge=1, le=100)
    html: HtmlSelectorConfig | None = None
    json_list: JsonListConfig | None = None
    sitemap: SitemapConfig | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def validate_source_endpoint(self) -> FeedConfig:
        if self.source_type == "rsshub":
            if not self.rsshub_route or not self.rsshub_route.startswith("/"):
                raise ValueError(
                    f"Feed '{self.id}': source_type='rsshub' requires rsshub_route starting with '/'."
                )
        else:
            if not self.url or not self.url.startswith(("http://", "https://")):
                raise ValueError(
                    f"Feed '{self.id}': source_type='{self.source_type}' requires an http(s) url."
                )
        if self.source_type == "html_list" and self.html is None:
            self.html = HtmlSelectorConfig()
        if self.source_type == "json_list" and self.json_list is None:
            raise ValueError(
                f"Feed '{self.id}': source_type='json_list' requires a 'json_list' configuration block."
            )
        if self.source_type == "sitemap" and self.sitemap is None:
            self.sitemap = SitemapConfig()
        return self

    def resolve_url(self, rsshub_base_url: str) -> str:
        """Resolve the concrete HTTP URL to fetch for this feed."""
        if self.source_type == "rsshub":
            assert self.rsshub_route is not None
            return f"{rsshub_base_url.rstrip('/')}/{self.rsshub_route.lstrip('/')}"
        assert self.url is not None
        return self.url


class GlobalSettings(BaseModel):
    """Global defaults loaded from `config/feeds.yaml`."""

    timezone: str = "Asia/Shanghai"
    default_lookback_hours: int = Field(default=48, ge=1, le=720)
    first_run_max_items: int = Field(default=25, ge=1, le=200)
    max_content_chars: int = Field(default=2500, ge=200, le=20000)
    archive_max_content_chars: int = Field(default=30000, ge=2500, le=200000)
    archive_max_articles: int = Field(default=600, ge=50, le=5000)
    archive_all_fetched: bool = True
    max_archive_enrich_per_run: int = Field(default=120, ge=0, le=1000)
    max_pdf_pages: int = Field(default=20, ge=1, le=100)
    enable_scanned_pdf_ocr: bool = True
    max_ocr_pdfs_per_run: int = Field(default=15, ge=0, le=100)
    state_retention_days: int = Field(default=90, ge=7, le=3650)
    request_timeout_seconds: int = Field(default=35, ge=5, le=180)
    max_concurrency: int = Field(default=5, ge=1, le=20)
    llm_batch_size: int = Field(default=18, ge=1, le=50)
    max_readme_entries: int = Field(default=30, ge=1, le=365)


class FeedsDocument(BaseModel):
    """Top-level structure of `config/feeds.yaml`."""

    settings: GlobalSettings = Field(default_factory=GlobalSettings)
    feeds: list[FeedConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def ensure_unique_feed_ids(self) -> FeedsDocument:
        seen: set[str] = set()
        for feed in self.feeds:
            if feed.id in seen:
                raise ValueError(f"Duplicate feed id found in config: '{feed.id}'")
            seen.add(feed.id)
        return self

    def enabled_feeds(self) -> list[FeedConfig]:
        """Return only enabled feeds preserving config order."""
        return [feed for feed in self.feeds if feed.enabled]


DEFAULT_GEMINI_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
)


class RuntimeConfig(BaseModel):
    """Runtime credentials and endpoint settings loaded from environment variables."""

    rsshub_base_url: str = "http://127.0.0.1:1200"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-4-hydrogen"
    gemini_fallback_models: list[str] = Field(
        default_factory=lambda: list(DEFAULT_GEMINI_FALLBACK_MODELS)
    )
    github_repository: str | None = None
    github_branch: str = "main"
    http_proxy: str | None = None

    feishu_webhook_url: str | None = None
    feishu_webhook_secret: str | None = None
    dingtalk_webhook_url: str | None = None
    dingtalk_webhook_secret: str | None = None
    wecom_webhook_url: str | None = None

    @classmethod
    def from_env(cls) -> RuntimeConfig:
        """Construct RuntimeConfig from process environment variables."""

        def _env(name: str, default: str | None = None) -> str | None:
            raw = os.environ.get(name)
            if raw is None or raw.strip() == "":
                return default
            return raw.strip()

        raw_fallbacks = _env("GEMINI_FALLBACK_MODELS")
        if raw_fallbacks is not None:
            fallback_models = [m.strip() for m in raw_fallbacks.split(",") if m.strip()]
        else:
            fallback_models = list(DEFAULT_GEMINI_FALLBACK_MODELS)

        return cls(
            rsshub_base_url=_env("RSSHUB_BASE_URL", "http://127.0.0.1:1200")
            or "http://127.0.0.1:1200",
            gemini_api_key=_env("GEMINI_API_KEY"),
            gemini_model=_env("GEMINI_MODEL", "gemini-4-hydrogen") or "gemini-4-hydrogen",
            gemini_fallback_models=fallback_models,
            github_repository=_env("GITHUB_REPOSITORY"),
            github_branch=_env("GITHUB_REF_NAME", "main") or "main",
            http_proxy=_env("LEGAL_DIGEST_PROXY") or _env("HTTPS_PROXY"),
            feishu_webhook_url=_env("FEISHU_WEBHOOK_URL"),
            feishu_webhook_secret=_env("FEISHU_WEBHOOK_SECRET"),
            dingtalk_webhook_url=_env("DINGTALK_WEBHOOK_URL"),
            dingtalk_webhook_secret=_env("DINGTALK_WEBHOOK_SECRET"),
            wecom_webhook_url=_env("WECOM_WEBHOOK_URL"),
        )

    def build_digest_github_url(self, digest_date: str) -> str | None:
        """Construct a clickable GitHub link to `digests/YYYY-MM-DD.md` if repository is known."""
        if not self.github_repository:
            return None
        return (
            f"https://github.com/{self.github_repository}"
            f"/blob/{self.github_branch}/digests/{digest_date}.md"
        )


def load_feeds_document(path: Path) -> FeedsDocument:
    """Load and validate a YAML feeds configuration file."""
    if not path.exists():
        raise FileNotFoundError(f"Feeds configuration not found: {path}")
    raw_data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return FeedsDocument.model_validate(raw_data)
