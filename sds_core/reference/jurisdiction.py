"""Jurisdiction, language cue, and abbreviation list reference loaders."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import openpyxl

from .base import (
    _CACHE,
    _REPO_ROOT,
    DEFAULT_REFERENCE_DIR,
    _load_cached,
    _read_json_file,
    _require_non_empty_str_list,
    logger,
)
from .runtime import load_supported_languages


@dataclass(frozen=True)
class LanguageDetectorSettings:
    use_all_languages: bool
    candidate_languages: tuple[str, ...]
    min_line_alpha_words: int
    min_line_alpha_ratio: float
    min_page_usable_chars: int
    min_doc_usable_chars: int
    min_confidence: float
    same_script_line_min_confidence: float
    multi_language_page_min_chars: int
    second_language_min_share: float
    second_language_min_chars: int
    second_language_majority_share: float
    second_language_majority_min_chars: int


def load_language_detector_settings(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> LanguageDetectorSettings:
    """Load candidate languages and thresholds from language_detector.json."""
    def _parse(data: dict[str, Any], path: Path) -> LanguageDetectorSettings:
        candidates = _require_non_empty_str_list(data.get("candidate_languages"), "candidate_languages", path)
        return LanguageDetectorSettings(
            use_all_languages=bool(data.get("use_all_languages", True)),
            candidate_languages=candidates,
            min_line_alpha_words=int(data["min_line_alpha_words"]),
            min_line_alpha_ratio=float(data["min_line_alpha_ratio"]),
            min_page_usable_chars=int(data["min_page_usable_chars"]),
            min_doc_usable_chars=int(data["min_doc_usable_chars"]),
            min_confidence=float(data["min_confidence"]),
            same_script_line_min_confidence=float(data.get("same_script_line_min_confidence", 0.85)),
            multi_language_page_min_chars=int(data["multi_language_page_min_chars"]),
            second_language_min_share=float(data["second_language_min_share"]),
            second_language_min_chars=int(data["second_language_min_chars"]),
            second_language_majority_share=float(data["second_language_majority_share"]),
            second_language_majority_min_chars=int(data["second_language_majority_min_chars"]),
        )

    return _load_cached(ref_dir, "language_detector.json", _parse)


def load_canonical_jurisdictions(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> dict[str, str]:
    """Load lowercase jurisdiction alias to canonical display name mapping."""
    path = ref_dir / "jurisdiction_cues.json"
    if not path.is_file():
        raise FileNotFoundError(f"Missing reference file: {path}")
    mtime_ns = path.stat().st_mtime_ns
    cache_key = (str(ref_dir), "jurisdiction_cues.json:canonical_jurisdictions")
    cached = _CACHE.get(cache_key)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    _, data = _read_json_file(ref_dir, "jurisdiction_cues.json")
    raw = data.get("canonical_jurisdictions") or {}
    if not isinstance(raw, dict):
        raise TypeError(f"Reference file {path}: 'canonical_jurisdictions' must be an object")
    parsed: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip():
            raise ValueError(f"Reference file {path}: 'canonical_jurisdictions' entries must be non-empty strings")
        parsed[k.strip().lower()] = v.strip()
    _CACHE[cache_key] = (mtime_ns, parsed)
    return parsed



@dataclass(frozen=True)
class AbbreviationLists:
    country_codes: dict[str, tuple[str, ...]]
    language_codes: dict[str, tuple[str, ...]]
    allowed_languages: frozenset[str]
    from_workbook: bool


def _fold_ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower().strip()


def _clean_cell_text(val: Any) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val).replace("\xa0", " ")).strip()


def _resolve_abbreviation_list_path(ref_dir: Path, data: dict[str, Any], xlsx_path: Path | None) -> Path:
    if xlsx_path is not None:
        return xlsx_path
    raw = data.get("abbreviation_list_path")
    if not isinstance(raw, str) or not raw.strip():
        return ref_dir.parent / "data/reference_list/Language_Jurisdiction_Abbreviation_List.xlsx"
    candidate = Path(raw.strip())
    return candidate if candidate.is_absolute() else (_REPO_ROOT / candidate)


def load_abbreviation_lists(
    ref_dir: Path = DEFAULT_REFERENCE_DIR,
    *,
    xlsx_path: Path | None = None,
) -> AbbreviationLists:
    """Load country and language short codes from the runtime Excel workbook, falling back to tracked codes."""
    json_path = ref_dir / "jurisdiction_cues.json"
    if not json_path.is_file():
        raise FileNotFoundError(f"Missing reference file: {json_path}")
    json_mtime, data = _read_json_file(ref_dir, "jurisdiction_cues.json")
    resolved_xlsx = _resolve_abbreviation_list_path(ref_dir, data, xlsx_path)
    xlsx_mtime = resolved_xlsx.stat().st_mtime_ns if resolved_xlsx.is_file() else -1
    cache_key = (str(ref_dir), "abbreviation_lists", str(resolved_xlsx))
    cached = _CACHE.get(cache_key)
    if cached is not None and cached[0] == (json_mtime, xlsx_mtime):
        return cached[1]

    canon_map = load_canonical_jurisdictions(ref_dir)
    if not resolved_xlsx.is_file():
        logger.warning(
            "Abbreviation list workbook not found at %s; falling back to tracked reference codes",
            resolved_xlsx,
        )
        tracked_codes = load_country_codes(ref_dir)
        fallback_country = {k: (v,) for k, v in tracked_codes.items()}
        fallback_langs = frozenset(load_supported_languages(ref_dir))
        result = AbbreviationLists(
            country_codes=fallback_country,
            language_codes={},
            allowed_languages=fallback_langs,
            from_workbook=False,
        )
        _CACHE[cache_key] = ((json_mtime, xlsx_mtime), result)
        return result

    wb = openpyxl.load_workbook(resolved_xlsx, read_only=True, data_only=True)
    try:
        lang_map: dict[str, list[str]] = {}
        allowed_langs: set[str] = set()
        if "Language Master" in wb.sheetnames:
            ws_lang = wb["Language Master"]
            rows_iter = ws_lang.iter_rows(values_only=True)
            headers = [_clean_cell_text(c).lower() for c in next(rows_iter, ())]
            code_idx = headers.index("code") if "code" in headers else 0
            lang_idx = headers.index("language") if "language" in headers else 1
            for row in rows_iter:
                if not row or max(code_idx, lang_idx) >= len(row):
                    continue
                code = _clean_cell_text(row[code_idx]).lower()
                lang = _clean_cell_text(row[lang_idx]).lower()
                if lang:
                    allowed_langs.add(lang)
                if code and lang:
                    lang_map.setdefault(code, [])
                    if lang not in lang_map[code]:
                        lang_map[code].append(lang)

        jur_map: dict[str, list[str]] = {}
        if "Jurisdiction" in wb.sheetnames:
            ws_jur = wb["Jurisdiction"]
            rows_iter = ws_jur.iter_rows(values_only=True)
            headers = [_clean_cell_text(c).lower() for c in next(rows_iter, ())]
            abbr_idx = headers.index("abbreviation") if "abbreviation" in headers else 0
            jur_idx = headers.index("jurisdiction") if "jurisdiction" in headers else 1
            for row in rows_iter:
                if not row or max(abbr_idx, jur_idx) >= len(row):
                    continue
                abbr = _clean_cell_text(row[abbr_idx]).lower()
                jur_raw = _clean_cell_text(row[jur_idx]).lower()
                if not abbr or not jur_raw:
                    continue
                jur_canon = canon_map.get(jur_raw, jur_raw).lower()
                jur_map.setdefault(abbr, [])
                for variant in {jur_raw, jur_canon, _fold_ascii(jur_raw), _fold_ascii(jur_canon)}:
                    if variant and variant not in jur_map[abbr]:
                        jur_map[abbr].append(variant)
    finally:
        wb.close()

    if "eu" not in jur_map:
        jur_map["eu"] = [canon_map.get("eu", "europe").lower()]

    result = AbbreviationLists(
        country_codes={k: tuple(v) for k, v in jur_map.items()},
        language_codes={k: tuple(v) for k, v in lang_map.items()},
        allowed_languages=frozenset(allowed_langs),
        from_workbook=True,
    )
    _CACHE[cache_key] = ((json_mtime, xlsx_mtime), result)
    return result


def load_country_codes(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> dict[str, str]:
    """Load lowercase 2-letter country code to normalised jurisdiction name mapping."""
    path = ref_dir / "jurisdiction_cues.json"
    if not path.is_file():
        raise FileNotFoundError(f"Missing reference file: {path}")
    mtime_ns = path.stat().st_mtime_ns
    cache_key = (str(ref_dir), "jurisdiction_cues.json:country_codes")
    cached = _CACHE.get(cache_key)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    _, data = _read_json_file(ref_dir, "jurisdiction_cues.json")
    raw = data.get("country_codes")
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"Reference file {path}: 'country_codes' must be a non-empty object")
    parsed: dict[str, str] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip():
            raise ValueError(f"Reference file {path}: 'country_codes' entries must be non-empty strings")
        parsed[k.strip().lower()] = v.strip().lower()
    _CACHE[cache_key] = (mtime_ns, parsed)
    return parsed
