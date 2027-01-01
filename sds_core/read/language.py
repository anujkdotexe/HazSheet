"""Whole-document language detection behind a small swappable interface."""

from __future__ import annotations

import importlib.metadata
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from lingua import Language, LanguageDetectorBuilder

from ..reference import LanguageDetectorSettings, load_language_detector_settings

_UNICODE_WORD_RE = re.compile(r"[^\W\d_]{2,}")
_CJK_RUN_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]{2,}")
_NON_SPACE_RE = re.compile(r"\S")
_UNICODE_ALPHA_CHAR_RE = re.compile(r"[^\W\d_]")

_DETECTOR_CACHE: dict[tuple[bool, tuple[str, ...]], Any] = {}


@dataclass(frozen=True)
class LanguageDetectionResult:
    available: bool
    error: str | None
    languages: tuple[str, ...]
    confidence: float
    unsure: bool
    unsure_reason: str | None
    has_substantial_second_language: bool
    second_language: str | None
    second_language_share: float
    pages: tuple[dict[str, Any], ...]
    detector_version: str


def get_detector_version() -> str:
    """Return installed lingua-language-detector package version, or 'unavailable'."""
    try:
        ver = importlib.metadata.version("lingua-language-detector")
        return f"lingua-language-detector=={ver}"
    except (importlib.metadata.PackageNotFoundError, OSError):
        return "unavailable"


def _get_lingua_detector(settings: LanguageDetectorSettings) -> Any:
    cache_key = (settings.use_all_languages, settings.candidate_languages)
    cached = _DETECTOR_CACHE.get(cache_key)
    if cached is not None:
        return cached

    if settings.use_all_languages:
        detector = LanguageDetectorBuilder.from_all_languages().with_preloaded_language_models().build()
    else:
        lang_objs = []
        for name in settings.candidate_languages:
            enum_member = getattr(Language, name.strip().upper(), None)
            if enum_member is None:
                raise ValueError(f"Unsupported candidate language: {name}")
            lang_objs.append(enum_member)
        detector = LanguageDetectorBuilder.from_languages(*lang_objs).with_preloaded_language_models().build()
    _DETECTOR_CACHE[cache_key] = detector
    return detector


def _extract_usable_lines(raw_text: str, settings: LanguageDetectorSettings) -> list[str]:
    """Drop code/number table lines so only prose-bearing lines of any script are scored."""
    kept: list[str] = []
    for line in raw_text.splitlines():
        non_space = len(_NON_SPACE_RE.findall(line))
        if non_space == 0:
            continue
        alpha_chars = len(_UNICODE_ALPHA_CHAR_RE.findall(line))
        if alpha_chars / non_space < settings.min_line_alpha_ratio:
            continue
        alpha_words = _UNICODE_WORD_RE.findall(line)
        if len(alpha_words) < settings.min_line_alpha_words and not _CJK_RUN_RE.search(line):
            continue
        kept.append(line.strip())
    return kept


def _char_script(ch: str) -> str:
    name = unicodedata.name(ch, "")
    if not name:
        return "OTHER"
    head = name.split()[0]
    if head in ("HIRAGANA", "KATAKANA", "CJK", "HANGUL"):
        return "CJK"
    return head


def _split_lines_by_script(lines: list[str]) -> dict[str, list[str]]:
    """Group usable lines by their dominant Unicode script."""
    buckets: dict[str, list[str]] = defaultdict(list)
    for line in lines:
        counts: dict[str, int] = defaultdict(int)
        for ch in line:
            if ch.isalpha():
                counts[_char_script(ch)] += 1
        if not counts:
            continue
        dominant = max(counts.items(), key=lambda kv: kv[1])[0]
        buckets[dominant].append(line)
    return buckets


def _format_lang_name(lingua_lang: Any) -> str:
    return str(lingua_lang.name).title()


def detect_document_languages(page_texts: dict[int, str]) -> LanguageDetectionResult:
    """Detect document language(s) page-by-page weighted by usable text across all scripts."""
    settings = load_language_detector_settings()
    version = get_detector_version()
    try:
        detector = _get_lingua_detector(settings)
    except (ImportError, RuntimeError, ValueError, TypeError, OSError) as exc:
        return LanguageDetectionResult(
            available=False,
            error=f"{type(exc).__name__}: {exc}",
            languages=(),
            confidence=0.0,
            unsure=False,
            unsure_reason=None,
            has_substantial_second_language=False,
            second_language=None,
            second_language_share=0.0,
            pages=(),
            detector_version=version,
        )

    lang_chars: dict[str, int] = defaultdict(int)
    weighted_conf_sum = 0.0
    total_scored_chars = 0
    page_summaries: list[dict[str, Any]] = []

    try:
        for page_num in sorted(page_texts):
            usable_lines = _extract_usable_lines(page_texts[page_num] or "", settings)
            usable = "\n".join(usable_lines)
            u_chars = len(usable)
            if u_chars < settings.min_page_usable_chars:
                page_summaries.append({"page": page_num, "usable_chars": u_chars, "language": None, "confidence": 0.0})
                continue

            script_buckets = _split_lines_by_script(usable_lines)
            page_top_lang: str | None = None
            page_top_chars = -1
            page_top_conf = 0.0

            for script_lines in script_buckets.values():
                script_text = "\n".join(script_lines)
                s_chars = len(script_text)
                if s_chars < settings.min_page_usable_chars:
                    continue
                confs = detector.compute_language_confidence_values(script_text)
                if not confs:
                    continue
                s_top = confs[0]
                s_name = _format_lang_name(s_top.language)
                s_conf = float(s_top.value)

                line_lang_chars: dict[str, int] = defaultdict(int)
                if s_chars >= settings.multi_language_page_min_chars and len(script_lines) >= 2:
                    low_conf_chars = 0
                    for ln in script_lines:
                        if len(ln) < settings.min_page_usable_chars:
                            low_conf_chars += len(ln)
                            continue
                        lconfs = detector.compute_language_confidence_values(ln)
                        if lconfs and float(lconfs[0].value) >= settings.same_script_line_min_confidence:
                            line_lang_chars[_format_lang_name(lconfs[0].language)] += len(ln)
                        else:
                            low_conf_chars += len(ln)
                    if len(line_lang_chars) >= 2:
                        if low_conf_chars:
                            line_lang_chars[s_name] += low_conf_chars
                        for lname, lchars in line_lang_chars.items():
                            lang_chars[lname] += lchars
                    else:
                        lang_chars[s_name] += s_chars
                else:
                    lang_chars[s_name] += s_chars

                weighted_conf_sum += s_chars * s_conf
                total_scored_chars += s_chars
                if s_chars > page_top_chars:
                    page_top_chars = s_chars
                    page_top_lang = s_name
                    page_top_conf = s_conf

            page_summaries.append(
                {
                    "page": page_num,
                    "usable_chars": u_chars,
                    "language": page_top_lang,
                    "confidence": round(page_top_conf, 4),
                }
            )
    except (ImportError, RuntimeError, ValueError, TypeError, OSError) as exc:
        return LanguageDetectionResult(
            available=False,
            error=f"{type(exc).__name__}: {exc}",
            languages=(),
            confidence=0.0,
            unsure=False,
            unsure_reason=None,
            has_substantial_second_language=False,
            second_language=None,
            second_language_share=0.0,
            pages=tuple(page_summaries),
            detector_version=version,
        )

    if total_scored_chars < settings.min_doc_usable_chars or not lang_chars:
        return LanguageDetectionResult(
            available=True,
            error=None,
            languages=(),
            confidence=0.0,
            unsure=True,
            unsure_reason="too_little_usable_text",
            has_substantial_second_language=False,
            second_language=None,
            second_language_share=0.0,
            pages=tuple(page_summaries),
            detector_version=version,
        )

    ranked = sorted(lang_chars.items(), key=lambda kv: kv[1], reverse=True)
    total_lang_chars = sum(c for _, c in ranked)
    avg_conf = round(weighted_conf_sum / total_scored_chars, 4)

    second_lang: str | None = None
    second_share = 0.0
    has_second = False
    if len(ranked) >= 2 and total_lang_chars > 0:
        sec_name, sec_chars = ranked[1]
        second_share = round(sec_chars / total_lang_chars, 4)
        if (
            (second_share >= settings.second_language_min_share and sec_chars >= settings.second_language_min_chars)
            or (
                second_share >= settings.second_language_majority_share
                and sec_chars >= settings.second_language_majority_min_chars
            )
        ):
            has_second = True
            second_lang = sec_name

    unsure = avg_conf < settings.min_confidence
    detected_langs = (ranked[0][0], second_lang) if (has_second and second_lang) else (ranked[0][0],)
    return LanguageDetectionResult(
        available=True,
        error=None,
        languages=detected_langs,
        confidence=avg_conf,
        unsure=unsure,
        unsure_reason="low_confidence" if unsure else None,
        has_substantial_second_language=has_second,
        second_language=second_lang,
        second_language_share=second_share,
        pages=tuple(page_summaries),
        detector_version=version,
    )
