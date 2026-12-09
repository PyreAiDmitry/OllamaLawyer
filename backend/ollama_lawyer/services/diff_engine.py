from __future__ import annotations

import difflib
import re
from typing import Any

_NUMBER_RE = re.compile(r"\d+(?:[\s\u00a0.,]\d+)*\s*(?:%|руб\.?|₽|дн(?:ей|я)?|месяц\w*|лет|год\w*|USD|EUR)?", re.IGNORECASE)
_MONTH_RE = re.compile(
    r"\b(?:январ\w*|феврал\w*|март\w*|апрел\w*|ма[йяею]\w*|июн\w*|июл\w*|август\w*|сентябр\w*|октябр\w*|ноябр\w*|декабр\w*)\b",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(r"\b(?:не|без|ни|кроме|исключая|отсутств\w*|освобожда\w*)\b", re.IGNORECASE)
_MODAL_RE = re.compile(
    r"\b(?:вправе|обязан\w*|должен|должн\w*|может|могут|имеет\s+право|подлежит|допускается|запрещается|односторонн\w*|автоматически|безусловно)\b",
    re.IGNORECASE,
)
_JURISDICTION_RE = re.compile(
    r"\b(?:подсудност\w*|арбитражн\w*|суд[ауе]?\s+г\.|третейск\w*|претензионн\w*|неустойк\w*|штраф\w*|пен[ия]\w*|ответственност\w*|расторжени\w*|убытк\w*)\b",
    re.IGNORECASE,
)


def _split_blocks(text: str) -> list[str]:
    blocks = [b.strip() for b in re.split(r"\n{2,}", text.strip()) if b.strip()]
    if len(blocks) <= 1 and "\n" in text:
        blocks = [b.strip() for b in text.splitlines() if b.strip()]
    return blocks


def _word_diff_tokens(old_text: str, new_text: str) -> list[dict[str, str]]:
    old_toks = re.findall(r"\S+|\s+", old_text)
    new_toks = re.findall(r"\S+|\s+", new_text)
    sm = difflib.SequenceMatcher(None, old_toks, new_toks)
    out: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            out.append({"op": "equal", "text": "".join(old_toks[i1:i2])})
        elif tag == "delete":
            out.append({"op": "delete", "text": "".join(old_toks[i1:i2])})
        elif tag == "insert":
            out.append({"op": "insert", "text": "".join(new_toks[j1:j2])})
        elif tag == "replace":
            out.append({"op": "delete", "text": "".join(old_toks[i1:i2])})
            out.append({"op": "insert", "text": "".join(new_toks[j1:j2])})
    return out


def _assess_heuristic_risk(old_text: str, new_text: str, change_type: str) -> tuple[str, list[str]]:
    reasons: list[str] = []
    old_nums = [re.sub(r"\s+", "", m.group(0).lower()) for m in _NUMBER_RE.finditer(old_text)]
    new_nums = [re.sub(r"\s+", "", m.group(0).lower()) for m in _NUMBER_RE.finditer(new_text)]
    if old_nums != new_nums:
        reasons.append("Изменены числовые значения, суммы, проценты или сроки")

    old_months = [m.group(0).lower() for m in _MONTH_RE.finditer(old_text)]
    new_months = [m.group(0).lower() for m in _MONTH_RE.finditer(new_text)]
    if old_months != new_months:
        reasons.append("Изменена дата или месяц исполнения обязательства (сроки)")

    old_negs = sorted(m.group(0).lower() for m in _NEGATION_RE.finditer(old_text))
    new_negs = sorted(m.group(0).lower() for m in _NEGATION_RE.finditer(new_text))
    if old_negs != new_negs:
        reasons.append("Изменено отрицание или исключение («не», «без», «кроме» — смысловая инверсия)")

    old_modals = sorted(m.group(0).lower() for m in _MODAL_RE.finditer(old_text))
    new_modals = sorted(m.group(0).lower() for m in _MODAL_RE.finditer(new_text))
    if old_modals != new_modals:
        reasons.append("Изменена правовая модальность («вправе»/«обязан», «может»/«должен», односторонний порядок)")

    old_jur = sorted(m.group(0).lower() for m in _JURISDICTION_RE.finditer(old_text))
    new_jur = sorted(m.group(0).lower() for m in _JURISDICTION_RE.finditer(new_text))
    if old_jur != new_jur or (change_type in ("added", "removed") and (old_jur or new_jur)):
        reasons.append("Затронуты положения о неустойке, ответственности, расторжении или подсудности")

    if len(reasons) >= 2 or (reasons and change_type in ("replaced", "removed")):
        return "high", reasons
    if reasons or change_type in ("added", "removed"):
        return "medium", reasons or ["Добавлен или удалён целый абзац договора"]
    return "low", ["Редакционная правка без выявленных числовых/смысловых триггеров"]


def compute_revision_diff(
    text_v1: str,
    text_v2: str,
    *,
    ocr_warning: bool = False,
) -> dict[str, Any]:
    """Deterministic cross-format paragraph & word diff with hidden-change risk heuristics."""
    blocks1 = _split_blocks(text_v1)
    blocks2 = _split_blocks(text_v2)
    sm = difflib.SequenceMatcher(None, blocks1, blocks2)

    changes: list[dict[str, Any]] = []
    change_id = 0
    unchanged_count = 0

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            unchanged_count += i2 - i1
            continue
        if tag == "replace":
            max_len = max(i2 - i1, j2 - j1)
            for k in range(max_len):
                old_b = blocks1[i1 + k] if (i1 + k) < i2 else ""
                new_b = blocks2[j1 + k] if (j1 + k) < j2 else ""
                ctype = "replaced" if (old_b and new_b) else ("removed" if old_b else "added")
                risk, reasons = _assess_heuristic_risk(old_b, new_b, ctype)
                change_id += 1
                changes.append(
                    {
                        "id": f"D{change_id}",
                        "block_v1": (i1 + k + 1) if old_b else None,
                        "block_v2": (j1 + k + 1) if new_b else None,
                        "change_type": ctype,
                        "old_text": old_b,
                        "new_text": new_b,
                        "word_diff": _word_diff_tokens(old_b, new_b),
                        "heuristic_risk": risk,
                        "risk_reasons": reasons,
                    }
                )
        elif tag == "delete":
            for idx in range(i1, i2):
                old_b = blocks1[idx]
                risk, reasons = _assess_heuristic_risk(old_b, "", "removed")
                change_id += 1
                changes.append(
                    {
                        "id": f"D{change_id}",
                        "block_v1": idx + 1,
                        "block_v2": None,
                        "change_type": "removed",
                        "old_text": old_b,
                        "new_text": "",
                        "word_diff": [{"op": "delete", "text": old_b}],
                        "heuristic_risk": risk,
                        "risk_reasons": reasons,
                    }
                )
        elif tag == "insert":
            for idx in range(j1, j2):
                new_b = blocks2[idx]
                risk, reasons = _assess_heuristic_risk("", new_b, "added")
                change_id += 1
                changes.append(
                    {
                        "id": f"D{change_id}",
                        "block_v1": None,
                        "block_v2": idx + 1,
                        "change_type": "added",
                        "old_text": "",
                        "new_text": new_b,
                        "word_diff": [{"op": "insert", "text": new_b}],
                        "heuristic_risk": risk,
                        "risk_reasons": reasons,
                    }
                )

    high_cnt = sum(1 for c in changes if c["heuristic_risk"] == "high")
    med_cnt = sum(1 for c in changes if c["heuristic_risk"] == "medium")
    low_cnt = sum(1 for c in changes if c["heuristic_risk"] == "low")
    warnings = []
    if ocr_warning:
        warnings.append(
            "Одна из редакций распознана через OCR — возможны ложные отличия из-за ошибок сканирования."
        )

    return {
        "summary": {
            "total_blocks_v1": len(blocks1),
            "total_blocks_v2": len(blocks2),
            "unchanged_blocks": unchanged_count,
            "changed_blocks": len(changes),
            "high_risk_changes": high_cnt,
            "medium_risk_changes": med_cnt,
            "low_risk_changes": low_cnt,
        },
        "warnings": warnings,
        "changes": changes,
    }
