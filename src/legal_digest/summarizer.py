"""Google Gemini API summarizer with Pydantic Structured Outputs and batch synthesis."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import TypeVar
from zoneinfo import ZoneInfo

from google import genai
from google.genai import types
from pydantic import BaseModel

from legal_digest.config import GlobalSettings
from legal_digest.models import (
    IMPORTANCE_RANK,
    BatchAnalysisSchema,
    DailyDigest,
    DailyDigestSynthesis,
    EnrichedRegulation,
    ExecutiveSummarySchema,
    FeedFetchResult,
    RawItem,
)

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

SYSTEM_INSTRUCTION = """\
你是一名资深中国金融、证券、私募基金与市场监管合规法务专家，负责为金融机构法务合规团队、基金经理与资本市场律师撰写每日高质量法规与实务动态摘要。

请严格遵守以下分析准则：
1. **严格基于原文，禁止编造**：不得虚构原文未提及的文号、罚没金额、生效日期或条款内容；`item_id` 必须与输入编号完全一致。
2. **精准去噪（is_relevant）**：
   - 保留：法律法规、部门规章、规范性文件、监管规则指引、公开征求意见稿、行政处罚决定、监管措施、中基协纪律处分决定书与自律规则、权威政策解读、以及红圈律所具有实务价值的法规解读与案例评析。
   - 过滤（`is_relevant: false`）：纯机构招聘、招标采购、人事任免、会议礼节性报道、以及律所纯交易业绩喜报/获奖宣传/活动预告（例如“助力XX完成IPO”“荣登XX榜单”等不含实质法规分析的文章）。
3. **差异化提炼重点**：
   - **立法/新规/征求意见**：写明发文机构、适用主体、核心制度变化及生效或征求意见截止时间。
   - **证监会/金融监管总局行政处罚与监管措施**：突出涉事主体、核心违法违规行为及处罚/措施要点。
   - **中基协纪律处分案例**：突出受处分机构或人员、主要违规事实（如未按规定备案、关联交易未披露、利益输送、风控缺失、不配合检查等）及具体纪律处分结果（公开谴责、暂停备案、撤销管理人登记、取消从业资格等）。
   - **红圈律所文章**：归类至「律所实务解读」，提炼作者针对特定新规或司法趋势的核心实务观点与操作建议。
4. **重要性评级（importance）**：
   - `高`：重磅立法/新规发布、重要公开征求意见、具有行业风向标意义的重大行政处罚或撤销登记级纪律处分。
   - `中`：重要监管通知、政策解读、典型处罚/处分案例、高价值律所深度实务解读。
   - `低`：常规业务公告或参考性动态。
5. **输出语言**：全部使用专业、简练的简体中文。
"""


def _build_items_prompt_payload(
    items: list[RawItem],
    tz: ZoneInfo,
    max_content_chars: int = 2500,
) -> str:
    records = []
    for item in items:
        pub_str = (
            item.published_at.astimezone(tz).strftime("%Y-%m-%d")
            if item.published_at
            else "未知日期"
        )
        raw_text = (item.content or "").strip()
        if len(raw_text) > max_content_chars:
            raw_text = raw_text[:max_content_chars].rstrip() + "..."
        records.append(
            {
                "item_id": item.item_id,
                "agency": item.agency,
                "feed_name": item.feed_name,
                "default_category": item.feed_category,
                "published_date": pub_str,
                "is_pdf": item.is_pdf,
                "title": item.title,
                "content": raw_text or "(仅有标题，未抓取到正文)",
            }
        )
    return json.dumps(records, ensure_ascii=False, indent=2)


class GeminiSummarizer:
    """Wrapper over the official `google-genai` SDK for structured legal digest synthesis."""

    def __init__(
        self,
        api_key: str | None,
        model_name: str,
        settings: GlobalSettings,
        generate_fn: Callable[[str, type[BaseModel]], BaseModel] | None = None,
        max_retries: int = 2,
        fallback_models: list[str] | None = None,
    ) -> None:
        self.model_name = model_name
        self.fallback_models = [
            m for m in (fallback_models or []) if m and m != model_name
        ]
        self.settings = settings
        self.max_retries = max_retries
        self._generate_fn = generate_fn
        self._client: genai.Client | None = None
        if generate_fn is None:
            if not api_key:
                raise ValueError("GEMINI_API_KEY is required to run GeminiSummarizer.")
            self._client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(
                    retry_options=types.HttpRetryOptions(
                        attempts=2,
                        initial_delay=1.5,
                        max_delay=5.0,
                    )
                ),
            )

    def _candidate_models(self) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []
        for name in [self.model_name, *self.fallback_models]:
            if name and name not in seen:
                seen.add(name)
                ordered.append(name)
        return ordered

    def _call_structured(self, prompt: str, schema_cls: type[T]) -> T:
        if self._generate_fn is not None:
            result = self._generate_fn(prompt, schema_cls)
            if isinstance(result, schema_cls):
                return result
            return schema_cls.model_validate(result)

        assert self._client is not None
        last_exc: Exception | None = None
        candidates = self._candidate_models()
        for model_idx, current_model in enumerate(candidates):
            for attempt in range(1, self.max_retries + 1):
                try:
                    response = self._client.models.generate_content(
                        model=current_model,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            system_instruction=SYSTEM_INSTRUCTION,
                            response_mime_type="application/json",
                            response_schema=schema_cls,
                        ),
                    )
                    parsed = getattr(response, "parsed", None)
                    result_obj: T
                    if isinstance(parsed, schema_cls):
                        result_obj = parsed
                    elif isinstance(parsed, dict):
                        result_obj = schema_cls.model_validate(parsed)
                    else:
                        text = getattr(response, "text", None)
                        if not text:
                            raise ValueError("Gemini returned an empty response payload.")
                        result_obj = schema_cls.model_validate_json(text)

                    if current_model != self.model_name:
                        logger.info(
                            "Gemini fallback succeeded with model %s (primary %s was unavailable).",
                            current_model,
                            self.model_name,
                        )
                        self.model_name = current_model
                    return result_obj
                except Exception as exc:
                    last_exc = exc
                    logger.warning(
                        "Gemini API call failed on %s (attempt %d/%d): %s",
                        current_model,
                        attempt,
                        self.max_retries,
                        exc,
                    )
                    if attempt < self.max_retries:
                        time.sleep(2.0 * attempt)
            if model_idx + 1 < len(candidates):
                logger.warning(
                    "Failing over from Gemini model %s to %s...",
                    current_model,
                    candidates[model_idx + 1],
                )
        assert last_exc is not None
        raise last_exc

    def summarize(
        self,
        items: list[RawItem],
        fetch_results: list[FeedFetchResult],
        digest_date: str,
        now: datetime,
        github_digest_url: str | None = None,
    ) -> DailyDigest:
        """Analyze raw items with Gemini and assemble a verified `DailyDigest`."""
        tz = ZoneInfo(self.settings.timezone)
        generated_at = now.astimezone(tz).strftime("%Y-%m-%d %H:%M CST")

        if not items:
            return DailyDigest(
                digest_date=digest_date,
                generated_at=generated_at,
                model_name=self.model_name,
                executive_summary="今日监控的各金融监管机构、中基协及红圈律所渠道暂无新增法规或实务文章更新。",
                key_highlights=[],
                items=[],
                filtered_out_count=0,
                total_new_items=0,
                fetch_results=fetch_results,
                github_digest_url=github_digest_url,
            )

        # Assign deterministic local IDs to prevent URL hallucination.
        indexed_items: list[RawItem] = []
        raw_by_id: dict[str, RawItem] = {}
        for idx, item in enumerate(items, start=1):
            item_id = f"ITEM-{idx:03d}"
            numbered = item.model_copy(update={"item_id": item_id})
            indexed_items.append(numbered)
            raw_by_id[item_id] = numbered

        if len(indexed_items) <= self.settings.llm_batch_size:
            payload = _build_items_prompt_payload(
                indexed_items,
                tz=tz,
                max_content_chars=self.settings.max_content_chars,
            )
            prompt = (
                f"今天是 {digest_date}。以下是最新采集到的 {len(indexed_items)} 条法规、纪律处分与律所文章原始数据。\n"
                "请逐条完成合规相关性判断、重要性评级、分类、摘要与合规影响分析，并生成今日监管风向综述与必读要点：\n\n"
                f"{payload}"
            )
            synthesis = self._call_structured(prompt, DailyDigestSynthesis)
            analyzed_list = synthesis.items
            executive_summary = synthesis.executive_summary
            key_highlights = synthesis.key_highlights
        else:
            analyzed_list = []
            batch_size = self.settings.llm_batch_size
            for start in range(0, len(indexed_items), batch_size):
                chunk = indexed_items[start : start + batch_size]
                payload = _build_items_prompt_payload(
                    chunk,
                    tz=tz,
                    max_content_chars=self.settings.max_content_chars,
                )
                chunk_prompt = (
                    f"今天是 {digest_date}。以下是本批次采集到的 {len(chunk)} 条原始数据，"
                    "请逐条完成合规相关性判断、重要性评级、分类、摘要与合规影响分析：\n\n"
                    f"{payload}"
                )
                batch_result = self._call_structured(chunk_prompt, BatchAnalysisSchema)
                analyzed_list.extend(batch_result.items)

            relevant_briefs = [
                {
                    "item_id": a.item_id,
                    "importance": a.importance,
                    "category": a.category,
                    "title": a.title,
                    "summary": a.summary,
                }
                for a in analyzed_list
                if a.is_relevant and a.item_id in raw_by_id
            ]
            if relevant_briefs:
                synth_prompt = (
                    f"今天是 {digest_date}。以下是今日筛选出的 {len(relevant_briefs)} 条有效法规与实务动态摘要，"
                    "请在此基础上提炼今日监管风向核心综述（3-5句）以及3-5条必读要点：\n\n"
                    f"{json.dumps(relevant_briefs, ensure_ascii=False, indent=2)}"
                )
                summary_result = self._call_structured(synth_prompt, ExecutiveSummarySchema)
                executive_summary = summary_result.executive_summary
                key_highlights = summary_result.key_highlights
            else:
                executive_summary = "今日抓取到的新增条目经研判均为事务性或非合规类动态，暂无重要法规更新。"
                key_highlights = []

        enriched: list[EnrichedRegulation] = []
        filtered_out = 0
        seen_ids: set[str] = set()
        for analyzed in analyzed_list:
            raw = raw_by_id.get(analyzed.item_id)
            if raw is None or analyzed.item_id in seen_ids:
                continue
            seen_ids.add(analyzed.item_id)
            if not analyzed.is_relevant:
                filtered_out += 1
                continue
            pub_date = (
                raw.published_at.astimezone(tz).strftime("%Y-%m-%d")
                if raw.published_at
                else digest_date
            )
            enriched.append(
                EnrichedRegulation(
                    item_id=analyzed.item_id,
                    importance=analyzed.importance,
                    category=analyzed.category,
                    title=analyzed.title.strip() or raw.title,
                    summary=analyzed.summary.strip(),
                    compliance_impact=analyzed.compliance_impact.strip(),
                    tags=[t.lstrip("#").strip() for t in analyzed.tags if t.strip()][:4],
                    link=raw.link,
                    agency=raw.agency,
                    feed_name=raw.feed_name,
                    published_date=pub_date,
                    is_pdf=raw.is_pdf,
                )
            )

        enriched.sort(
            key=lambda x: (
                IMPORTANCE_RANK.get(x.importance, 1),
                x.published_date,
            )
        )
        # Keep highest importance first, and within same importance newest published_date first.
        enriched.sort(key=lambda x: x.published_date, reverse=True)
        enriched.sort(key=lambda x: IMPORTANCE_RANK.get(x.importance, 1))

        return DailyDigest(
            digest_date=digest_date,
            generated_at=generated_at,
            model_name=self.model_name,
            executive_summary=executive_summary.strip(),
            key_highlights=[h.strip() for h in key_highlights if h.strip()][:5],
            items=enriched,
            filtered_out_count=filtered_out,
            total_new_items=len(indexed_items),
            fetch_results=fetch_results,
            github_digest_url=github_digest_url,
        )


PDF_OCR_PROMPT = (
    "请准确识别并完整转录这份中文监管文件/纪律处分决定书 PDF 的全部正文文字。"
    "要求：1) 严格忠于原文，保留标题、文号、当事人、违规事实、处理依据、处分决定、落款机构与日期；"
    "2) 按自然段落合理换行，去除页眉页脚与无意义噪点；"
    "3) 直接输出转录正文，不要添加任何额外说明或编造内容。"
)


class GeminiPdfOcr:
    """Multimodal PDF OCR extractor backed by Google Gemini with model failover."""

    def __init__(
        self,
        api_key: str,
        models: list[str],
        *,
        max_retries: int = 1,
        timeout_ms: int = 60_000,
    ) -> None:
        self.models = [m for m in dict.fromkeys(models) if m]
        if not self.models:
            raise ValueError("At least one Gemini model is required for PDF OCR.")
        self.max_retries = max_retries
        self._exhausted_models: set[str] = set()
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=timeout_ms,
                retry_options=types.HttpRetryOptions(
                    attempts=1,
                ),
            ),
        )

    def extract_text(
        self,
        pdf_bytes: bytes,
        title: str = "",
        max_chars: int = 30000,
    ) -> str:
        """Transcribe scanned PDF bytes into clean Chinese text using Gemini."""
        if not pdf_bytes:
            return ""
        pdf_part = types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf")
        prompt = f"文档标题：{title}\n\n{PDF_OCR_PROMPT}" if title else PDF_OCR_PROMPT

        for model_name in self.models:
            if model_name in self._exhausted_models:
                continue
            for attempt in range(1, self.max_retries + 1):
                try:
                    response = self._client.models.generate_content(
                        model=model_name,
                        contents=[pdf_part, prompt],
                    )
                    text = (getattr(response, "text", None) or "").strip()
                    if text:
                        if len(text) > max_chars:
                            text = text[:max_chars].rstrip() + "..."
                        return text
                except Exception as exc:
                    err_str = str(exc)
                    logger.warning(
                        "Gemini PDF OCR failed on %s for '%s' (attempt %d/%d): %s",
                        model_name,
                        title or "pdf",
                        attempt,
                        self.max_retries,
                        exc,
                    )
                    if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                        self._exhausted_models.add(model_name)
                        break
                    if attempt < self.max_retries:
                        time.sleep(1.5 * attempt)
        return ""

