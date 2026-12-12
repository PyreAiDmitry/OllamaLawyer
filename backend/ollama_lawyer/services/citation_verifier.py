from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class CitationItem:
    id: str
    title: str
    locator: str
    quote: str
    origin: str
    document_id: str | None = None
    url: str | None = None
    verified: bool = True
    warning: str | None = None
    source_deleted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "locator": self.locator,
            "quote": self.quote,
            "origin": self.origin,
            "document_id": self.document_id,
            "url": self.url,
            "verified": self.verified,
            "warning": self.warning,
            "source_deleted": self.source_deleted,
        }


@dataclass
class VerificationReport:
    citations: list[CitationItem] = field(default_factory=list)
    unverified_claims: list[dict[str, str]] = field(default_factory=list)
    grounded_ratio: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "citations": [c.to_dict() for c in self.citations],
            "unverified_claims": self.unverified_claims,
            "grounded_ratio": self.grounded_ratio,
        }


_CITATION_GROUP_RE = re.compile(r"\[(S\d+(?:\s*,\s*S\d+)*)\]")
_CITATION_ID_RE = re.compile(r"S\d+")
_STATUTE_RE = re.compile(
    r"(?:(?:ч\.\s*\d+\s+|п\.\s*\d+(?:\.\d+)?\s+)*(?:ст\.|стать[яиейю])\s*(\d+(?:\.\d+)?)"
    r"(?:\s+(Федеральн\w*\s+закон\w*(?:\s+от\s+[\d\.]+)?\s*№?\s*\d+(?:-ФЗ)?|ГК\s*РФ|АПК\s*РФ|ГПК\s*РФ|ТК\s*РФ|НК\s*РФ|УК\s*РФ|КоАП\s*РФ|ЖК\s*РФ|СК\s*РФ|ФЗ[\-\s№]*\d+(?:-ФЗ)?|\d+-ФЗ|ЗоЗПП))?)",
    re.IGNORECASE,
)
_CASE_NUM_RE = re.compile(
    r"\b(?:А\d{2}-\d{3,7}/\d{2,4}|№\s*\d-\d{2,6}/\d{2,4}|30[0-9]-ЭС\d{2}-\d{3,6})\b",
    re.IGNORECASE,
)


def _extract_citation_ids(text: str) -> list[str]:
    out: list[str] = []
    for grp in _CITATION_GROUP_RE.finditer(text):
        out.extend(_CITATION_ID_RE.findall(grp.group(1)))
    return out


_CODE_SYNONYMS: dict[str, list[str]] = {
    "гк рф": ["гк рф", "гражданск", "гражданского кодекса"],
    "апк рф": ["апк рф", "арбитражно", "арбитражного процессуального"],
    "гпк рф": ["гпк рф", "гражданского процессуального"],
    "тк рф": ["тк рф", "трудов"],
    "нк рф": ["нк рф", "налогов"],
    "ук рф": ["ук рф", "уголовн"],
    "коап рф": ["коап", "административн"],
    "жк рф": ["жк рф", "жилищн"],
    "ск рф": ["ск рф", "семейн"],
    "зозпп": ["зозпп", "защите прав потребителей", "2300-1"],
}


def _normalize_text_for_match(text: str) -> str:
    low = text.lower().replace("ё", "е")
    low = re.sub(r"\s+", " ", low)
    return low


def _source_supports_statute(source_blob: str, art_num: str, code_raw: str | None) -> bool:
    norm = _normalize_text_for_match(source_blob)
    # Require a genuine statutory marker ("ст.", "статья", "статьи", "статьей", "article", or range "ст. 309–310")
    # so incidental numbers like "Договор № 333" never falsely verify "ст. 333 ГК РФ"
    art_pat = re.compile(
        rf"(?:ст\.|стать[яиейю]|статьи|article)\s*(?:\d+(?:\.\d+)?\s*[,\-–и]\s*)*{re.escape(art_num)}\b"
    )
    if not art_pat.search(norm):
        return False
    if not code_raw:
        return True
    code_norm = re.sub(r"\s+", " ", code_raw.strip().lower().replace("ё", "е"))
    if code_norm in _CODE_SYNONYMS:
        return any(syn in norm for syn in _CODE_SYNONYMS[code_norm])
    # Extract law number (e.g. "38" from "Федерального закона от 13.03.2006 № 38-ФЗ" or "ФЗ-38")
    fz_match = re.search(r"(?:№\s*|фз[\-\s№]*)(\d+)(?:-фз)?|\b(\d+)-фз\b", code_norm)
    if fz_match:
        law_num = fz_match.group(1) or fz_match.group(2)
        return bool(law_num and re.search(rf"\b{re.escape(law_num)}\b", norm))
    return code_norm in norm


def verify_response(
    markdown_text: str,
    source_registry: list[dict[str, Any]],
) -> VerificationReport:
    """Verifies [S#] citations, preserves verbatim quotes, and flags ungrounded statutes/case IDs."""
    by_id: dict[str, dict[str, Any]] = {str(s["id"]): s for s in source_registry}
    cited_ids_ordered: list[str] = []
    unverified_claims: list[dict[str, str]] = []
    seen_unverified: set[str] = set()

    for sid in _extract_citation_ids(markdown_text):
        if sid not in by_id:
            key = f"missing:{sid}"
            if key not in seen_unverified:
                seen_unverified.add(key)
                unverified_claims.append(
                    {
                        "label": f"[{sid}]",
                        "reason": "Ссылка не соответствует ни одному переданному источнику (Требует проверки).",
                        "kind": "invalid_citation_id",
                    }
                )
        elif sid not in cited_ids_ordered:
            cited_ids_ordered.append(sid)

    # Build immutable verbatim CitationItems for cited sources (plus any remaining retrieved sources if none cited)
    citations: list[CitationItem] = []
    for sid in cited_ids_ordered:
        src = by_id[sid]
        origin = str(src.get("origin", "local_doc"))
        warning = src.get("warning")
        if origin == "builtin_reference" and not warning:
            warning = "Справочный чек-лист РФ — проверьте актуальную редакцию закона"
        citations.append(
            CitationItem(
                id=sid,
                title=str(src.get("title", sid)),
                locator=str(src.get("locator", "")),
                quote=str(src.get("quote", "")),  # ALWAYS verbatim from source_registry
                origin=origin,
                document_id=src.get("document_id"),
                url=src.get("url"),
                verified=True,
                warning=warning,
            )
        )

    # Build combined corpus of cited sources (or all sources if cited subset exists)
    cited_corpus = "\n".join(
        f"{by_id[sid].get('title', '')} {by_id[sid].get('locator', '')} {by_id[sid].get('quote', '')}"
        for sid in cited_ids_ordered
    )

    total_legal_refs = 0
    grounded_legal_refs = 0

    # Split into sentences without breaking Russian legal abbreviations (ст., п., ч., абз., гл.)
    sentences = re.split(
        r"\n+|(?<!\bст)(?<!\bч)(?<!\bп)(?<!\bпп)(?<!\bабз)(?<!\bгл)(?<!\bразд)(?<!\bг)(?<!\bруб)[\.\!\?]\s+(?=[А-ЯЁA-Z«\"\(])",
        markdown_text,
        flags=re.IGNORECASE,
    )
    for sent in sentences:
        sent_tags = [t for t in _extract_citation_ids(sent) if t in by_id]
        sent_sources_blob = "\n".join(
            f"{by_id[t].get('title', '')} {by_id[t].get('locator', '')} {by_id[t].get('quote', '')}"
            for t in sent_tags
        )

        for sm in _STATUTE_RE.finditer(sent):
            total_legal_refs += 1
            label = sm.group(0).strip()
            art_num = sm.group(1)
            code_raw = sm.group(2)
            supported = (
                bool(sent_tags) and _source_supports_statute(sent_sources_blob, art_num, code_raw)
            ) or (
                bool(cited_ids_ordered) and bool(sent_tags) and _source_supports_statute(cited_corpus, art_num, code_raw)
            )
            if supported:
                grounded_legal_refs += 1
            else:
                key = f"statute:{label.lower()}"
                if key not in seen_unverified:
                    seen_unverified.add(key)
                    unverified_claims.append(
                        {
                            "label": label,
                            "reason": "Норма упомянута без подтверждения в привязанных источниках — Требует проверки.",
                            "kind": "unverified_statute",
                        }
                    )

        for cm in _CASE_NUM_RE.finditer(sent):
            total_legal_refs += 1
            case_label = cm.group(0).strip()
            norm_case = _normalize_text_for_match(case_label).replace("№ ", "")
            supported = bool(sent_tags) and norm_case in _normalize_text_for_match(sent_sources_blob)
            if supported:
                grounded_legal_refs += 1
            else:
                key = f"case:{norm_case}"
                if key not in seen_unverified:
                    seen_unverified.add(key)
                    unverified_claims.append(
                        {
                            "label": case_label,
                            "reason": "Номер судебного дела не найден в привязанных источниках — Требует проверки.",
                            "kind": "unverified_case",
                        }
                    )

    if total_legal_refs > 0:
        grounded_ratio = round(grounded_legal_refs / total_legal_refs, 3)
    elif unverified_claims:
        grounded_ratio = 0.0
    else:
        grounded_ratio = 1.0

    return VerificationReport(
        citations=citations,
        unverified_claims=unverified_claims,
        grounded_ratio=grounded_ratio,
    )
