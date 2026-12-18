"""Domain data models shared across fetcher, state store, summarizer, renderer, and notifiers."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ImportanceLevel = Literal["高", "中", "低"]

RegulationCategory = Literal[
    "中国证监会",
    "证券与资本市场",
    "银行与保险监管",
    "货币与外汇政策",
    "基金自律与纪律处分",
    "市场监管与反垄断",
    "综合宏观政策",
    "律所实务解读",
]

CATEGORY_ORDER: list[RegulationCategory] = [
    "中国证监会",
    "证券与资本市场",
    "银行与保险监管",
    "货币与外汇政策",
    "基金自律与纪律处分",
    "市场监管与反垄断",
    "综合宏观政策",
    "律所实务解读",
]

IMPORTANCE_RANK: dict[str, int] = {"高": 0, "中": 1, "低": 2}
PRIORITY_RANK: dict[str, int] = {"high": 0, "medium": 1, "low": 2}


SourceType = Literal["rsshub", "rss", "html_list", "json_list", "sitemap"]


class RawItem(BaseModel):
    """Normalized item fetched from RSSHub, direct RSS, HTML lists, JSON APIs, or XML sitemaps."""

    item_id: str = ""
    fingerprint: str
    feed_id: str
    feed_name: str
    agency: str
    feed_category: str
    priority: Literal["high", "medium", "low"] = "medium"
    title: str
    link: str
    published_at: datetime | None = None
    content: str = ""
    is_pdf: bool = False
    source_type: SourceType = "rsshub"


class FeedFetchResult(BaseModel):
    """Execution summary for a single feed source (used in health reporting)."""

    feed_id: str
    feed_name: str
    agency: str
    source_type: str
    status: Literal["ok", "error", "skipped"]
    fetched_count: int = 0
    new_count: int = 0
    duration_ms: int = 0
    error: str | None = None
    items: list[RawItem] = Field(default_factory=list)


class AnalyzedRegulation(BaseModel):
    """Structured per-item compliance analysis emitted by Google Gemini."""

    item_id: str = Field(description="输入条目的原始编号（例如 ITEM-001），必须原样回填")
    is_relevant: bool = Field(
        description=(
            "是否具备法规/监管/合规/实务解读价值；纯机构招聘、招标采购、礼节性外事活动或"
            "律所纯业绩喜报/获奖宣传应标记为 false"
        )
    )
    importance: ImportanceLevel = Field(
        description="重要性评级：高=重磅立法/新规/征求意见/重大处罚或吊销登记；中=重要监管通知/典型纪律处分/深度律所解读；低=一般动态"
    )
    category: RegulationCategory = Field(description="归属监管或实务板块")
    title: str = Field(description="清晰准确的标题（保留关键文号或受处分主体名称）")
    summary: str = Field(
        description="80-160字精炼摘要：若是法规需突出修订/新增要点；若是中基协纪律处分需说明主体、违规事由与处分措施；若是律所文章需提炼核心观点"
    )
    compliance_impact: str = Field(
        description="实务合规关注点：适用主体、生效/征求意见截止时间、风控或整改建议"
    )
    tags: list[str] = Field(description="2-4个简短业务标签（不含#号），如 IPO、私募备案、反垄断")


class BatchAnalysisSchema(BaseModel):
    """Schema for per-batch Gemini analysis when daily item volume exceeds single-call batch size."""

    items: list[AnalyzedRegulation]


class ExecutiveSummarySchema(BaseModel):
    """Schema for synthesizing daily executive summary across multiple batches."""

    executive_summary: str = Field(description="今日监管风向与实务焦点综述（3-5句，客观专业）")
    key_highlights: list[str] = Field(description="今日最值得关注的3-5条要点（每条不超过60字）")


class DailyDigestSynthesis(BaseModel):
    """Single-pass Gemini structured output schema."""

    executive_summary: str = Field(description="今日监管风向与实务焦点综述（3-5句，客观专业）")
    key_highlights: list[str] = Field(description="今日最值得关注的3-5条要点（每条不超过60字）")
    items: list[AnalyzedRegulation]


class EnrichedRegulation(BaseModel):
    """Verified analyzed item joined back with original source URL, agency, and publish date."""

    item_id: str
    importance: ImportanceLevel
    category: RegulationCategory
    title: str
    summary: str
    compliance_impact: str
    tags: list[str] = Field(default_factory=list)
    link: str
    agency: str
    feed_name: str
    published_date: str
    is_pdf: bool = False


class DailyDigest(BaseModel):
    """Complete rendered digest payload shared across Markdown archiving and Webhook pushing."""

    digest_date: str
    generated_at: str
    model_name: str
    executive_summary: str
    key_highlights: list[str] = Field(default_factory=list)
    items: list[EnrichedRegulation] = Field(default_factory=list)
    filtered_out_count: int = 0
    total_new_items: int = 0
    fetch_results: list[FeedFetchResult] = Field(default_factory=list)
    github_digest_url: str | None = None

    @property
    def high_importance_items(self) -> list[EnrichedRegulation]:
        return [item for item in self.items if item.importance == "高"]

    @property
    def has_high_importance(self) -> bool:
        return bool(self.high_importance_items)
