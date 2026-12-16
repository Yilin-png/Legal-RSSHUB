"""Tests for Google Gemini summarizer structured mapping, filtering, and batching."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel

from legal_digest.config import GlobalSettings
from legal_digest.models import (
    AnalyzedRegulation,
    BatchAnalysisSchema,
    DailyDigestSynthesis,
    ExecutiveSummarySchema,
    RawItem,
)
from legal_digest.summarizer import GeminiSummarizer


def _raw(idx: int, agency: str = "中国证监会") -> RawItem:
    return RawItem(
        fingerprint=f"fp-{idx}",
        feed_id=f"feed_{idx}",
        feed_name="测试源",
        agency=agency,
        feed_category="证券与资本市场",
        title=f"原始标题 {idx}",
        link=f"https://official.example.gov.cn/doc/{idx}.html",
        published_at=datetime(2026, 12, 7, 10, 0, tzinfo=UTC),
        content=f"原始正文内容 {idx}",
    )


def test_single_pass_summarizer_maps_verified_urls_and_filters_noise() -> None:
    def fake_generate(_prompt: str, schema_cls: type[BaseModel]) -> BaseModel:
        assert schema_cls is DailyDigestSynthesis
        return DailyDigestSynthesis(
            executive_summary="今日监管聚焦私募基金自律检查与资本市场新规。",
            key_highlights=["证监会发布重要规则指引", "中基协公开谴责违规私募机构"],
            items=[
                AnalyzedRegulation(
                    item_id="ITEM-001",
                    is_relevant=True,
                    importance="高",
                    category="证券与资本市场",
                    title="证监会发布新规指引",
                    summary="明确发行信息披露与中介机构尽职调查核查底线。",
                    compliance_impact="保荐机构与发行人需按新规补充核查底稿。",
                    tags=["#IPO", "信息披露"],
                ),
                AnalyzedRegulation(
                    item_id="ITEM-002",
                    is_relevant=False,
                    importance="低",
                    category="律所实务解读",
                    title="某律所荣获年度大奖喜报",
                    summary="纯品牌宣传内容。",
                    compliance_impact="无",
                    tags=["宣传"],
                ),
                # Hallucinated item_id should be safely ignored.
                AnalyzedRegulation(
                    item_id="ITEM-999",
                    is_relevant=True,
                    importance="高",
                    category="综合宏观政策",
                    title="幻觉条目",
                    summary="不应出现在结果中",
                    compliance_impact="无",
                    tags=[],
                ),
            ],
        )

    summarizer = GeminiSummarizer(
        api_key=None,
        model_name="gemini-4-hydrogen",
        settings=GlobalSettings(llm_batch_size=10),
        generate_fn=fake_generate,
    )
    digest = summarizer.summarize(
        items=[_raw(1), _raw(2, agency="某红圈律所")],
        fetch_results=[],
        digest_date="2026-12-08",
        now=datetime(2026, 12, 8, 0, 30, tzinfo=UTC),
    )

    assert len(digest.items) == 1
    assert digest.filtered_out_count == 1
    assert digest.items[0].link == "https://official.example.gov.cn/doc/1.html"
    assert digest.items[0].tags == ["IPO", "信息披露"]


def test_batched_summarizer_runs_map_reduce_when_exceeding_batch_size() -> None:
    calls: list[str] = []

    def fake_generate(prompt: str, schema_cls: type[BaseModel]) -> BaseModel:
        calls.append(schema_cls.__name__)
        if schema_cls is BatchAnalysisSchema:
            found_ids = [
                token
                for token in ("ITEM-001", "ITEM-002", "ITEM-003")
                if token in prompt
            ]
            return BatchAnalysisSchema(
                items=[
                    AnalyzedRegulation(
                        item_id=item_id,
                        is_relevant=True,
                        importance="高" if item_id == "ITEM-003" else "中",
                        category="基金自律与纪律处分",
                        title=f"处分案例 {item_id}",
                        summary="因未按规定备案产品被公开谴责。",
                        compliance_impact="私募管理人应自查备案合规性。",
                        tags=["中基协", "纪律处分"],
                    )
                    for item_id in found_ids
                ]
            )
        assert schema_cls is ExecutiveSummarySchema
        return ExecutiveSummarySchema(
            executive_summary="跨批次汇总：中基协连续披露多起私募纪律处分决定。",
            key_highlights=["多起私募机构因未合规备案受到公开谴责"],
        )

    summarizer = GeminiSummarizer(
        api_key=None,
        model_name="gemini-4-hydrogen",
        settings=GlobalSettings(llm_batch_size=2),
        generate_fn=fake_generate,
    )
    digest = summarizer.summarize(
        items=[_raw(1), _raw(2), _raw(3)],
        fetch_results=[],
        digest_date="2026-12-08",
        now=datetime(2026, 12, 8, 0, 30, tzinfo=UTC),
    )

    assert calls == ["BatchAnalysisSchema", "BatchAnalysisSchema", "ExecutiveSummarySchema"]
    assert len(digest.items) == 3
    # High importance item sorted first.
    assert digest.items[0].item_id == "ITEM-003"
    assert digest.items[0].importance == "高"


def test_summarizer_falls_back_to_secondary_model_on_503() -> None:
    attempted_models: list[str] = []

    class _FakeResponse:
        def __init__(self, parsed: BaseModel) -> None:
            self.parsed = parsed

    class _FakeModels:
        def generate_content(self, *, model: str, contents: str, config: object) -> _FakeResponse:
            attempted_models.append(model)
            if model == "gemini-4-hydrogen":
                raise RuntimeError("503 UNAVAILABLE: high demand")
            return _FakeResponse(
                DailyDigestSynthesis(
                    executive_summary="备用模型成功生成法规综述。",
                    key_highlights=["自动切换至稳定模型"],
                    items=[
                        AnalyzedRegulation(
                            item_id="ITEM-001",
                            is_relevant=True,
                            importance="高",
                            category="证券与资本市场",
                            title="测试新规",
                            summary="测试摘要。",
                            compliance_impact="测试合规影响。",
                            tags=["测试"],
                        )
                    ],
                )
            )

    class _FakeClient:
        models = _FakeModels()

    summarizer = GeminiSummarizer(
        api_key="fake-key",
        model_name="gemini-4-hydrogen",
        settings=GlobalSettings(llm_batch_size=10),
        max_retries=1,
        fallback_models=["gemini-3.8-flash", "gemini-3.6-flash"],
    )
    summarizer._client = _FakeClient()  # type: ignore[assignment]

    digest = summarizer.summarize(
        items=[_raw(1)],
        fetch_results=[],
        digest_date="2026-12-11",
        now=datetime(2026, 12, 11, 0, 30, tzinfo=UTC),
    )

    assert attempted_models == ["gemini-4-hydrogen", "gemini-3.8-flash"]
    assert digest.model_name == "gemini-3.8-flash"
    assert len(digest.items) == 1


def test_prompt_payload_truncates_full_text_to_max_content_chars() -> None:
    from zoneinfo import ZoneInfo

    from legal_digest.summarizer import _build_items_prompt_payload

    long_item = _raw(1).model_copy(update={"item_id": "ITEM-001", "content": "甲" * 10000})
    payload = _build_items_prompt_payload([long_item], tz=ZoneInfo("Asia/Shanghai"), max_content_chars=500)
    assert "甲" * 500 in payload
    assert "甲" * 600 not in payload


