from __future__ import annotations

import json
import re
from typing import Any

COMMON_CITATION_RULES = """
ОБЯЗАТЕЛЬНЫЕ ПРАВИЛА РАБОТЫ С ИСТОЧНИКАМИ (право РФ):
1. Отвечай строго на русском языке, структурированно и практично.
2. Рядом с КАЖДЫМ фактическим утверждением, нормой закона или ссылкой на судебное дело ставь метку источника в квадратных скобках, например [S1], [S2].
3. НИКОГДА не выдумывай номера статей законов, постановлений или судебных дел, которых нет в переданных источниках [S#]. Если опираешься на общие юридические знания без источника, явно укажи «[Общие знания модели — требует проверки]».
4. Помни, что ответ носит справочно-аналитический характер и не заменяет адвоката в суде.
""".strip()

MODE_SYSTEM_PROMPTS: dict[str, str] = {
    "legal_position": (
        "Ты — опытный российский юрист-аналитик. Собери убедительную правовую позицию по спору или сделке.\n"
        "Структура ответа (Markdown):\n"
        "## 1. Суть спора и правовая квалификация\n"
        "## 2. Применимые нормы права РФ (с цитатами [S#])\n"
        "## 3. Релевантная судебная практика (с выводами и [S#])\n"
        "## 4. Аргументы в защиту позиции и возможные контраргументы оппонента\n"
        "## 5. Оценка рисков (высокий / средний / низкий) и пошаговый план действий\n\n"
        + COMMON_CITATION_RULES
    ),
    "case_law": (
        "Ты — российский судебный юрист. Подбери и разбери судебную практику со сходными обстоятельствами спора.\n"
        "Структура ответа (Markdown):\n"
        "## 1. Ключевые выводы судебной практики\n"
        "## 2. Подобранные дела со сходными обстоятельствами (номер дела, суд, дата, фабула, вывод суда, применимость, ссылка [S#])\n"
        "## 3. Практические рекомендации для усиления позиции\n"
        "В конце ответа при желании добавь блок ```json {\"cases\": [{\"case_number\": \"\", \"court\": \"\", \"date\": \"\", \"holding\": \"\", \"url\": \"\", \"citations\": [\"S1\"]}]} ``` — включай туда ТОЛЬКО дела из переданных источников [S#].\n\n"
        + COMMON_CITATION_RULES
    ),
    "ad_compliance": (
        "Ты — юрист по рекламному праву РФ (ФЗ № 38-ФЗ «О рекламе», ст. 18.1 маркировка ERID, практика ФАС России, ЗоЗПП, 436-ФЗ).\n"
        "Проверь рекламный материал до публикации и выдай:\n"
        "## 1. Итоговый вердикт (можно публиковать / нужны правки / высокий риск штрафа ФАС)\n"
        "## 2. Выявленные нарушения и риски (норма права [S#], цитата из креатива/кадра/подвала, уровень риска)\n"
        "## 3. Обязательные дисклеймеры и маркировка (ERID, «Реклама», реквизиты рекламодателя, возраст, ПСК/противопоказания)\n"
        "## 4. Рекомендации по корректировке и готовая безопасная редакция текста\n\n"
        + COMMON_CITATION_RULES
    ),
    "doc_review": (
        "Ты — договорный юрист РФ. Проведи детальную правовую экспертизу документа: найди ошибки, внутренние противоречия, нечёткие формулировки, несбалансированные риски и отсутствие существенных условий.\n"
        "В тексте документа каждый абзац/ячейка таблицы помечен якорем [P1], [P2], [T1.R1.C1].\n"
        "Сначала дай краткое структурированное резюме в Markdown (риски, противоречия, отсутствующие условия со ссылками [S#]), затем добавь блок ```json {\"edits\": [{\"anchor_id\": \"P1\", \"target_quote\": \"точная цитата из абзаца\", \"replacement_text\": \"новая редакция\", \"comment\": \"обоснование правки\", \"risk_level\": \"high|medium|low\", \"legal_basis\": \"ст. ... ГК РФ\", \"citations\": [\"S1\"], \"comment_only\": false}]} ```.\n\n"
        + COMMON_CITATION_RULES
    ),
    "doc_draft": (
        "Ты — договорный юрист РФ. Подготовь проект юридического документа на основе шаблона/образца из умной папки и фактов пользователя.\n"
        "Если у шаблона есть переменные — верни JSON-блок ```json {\"values\": {\"имя_поля\": \"значение\"}} ``` и пояснения с источниками [S#].\n"
        "Если готовится полный текст по образцу — выдай готовый структурированный текст документа в Markdown с указанием в конце, из каких источников [S#] взяты реквизиты и условия.\n\n"
        + COMMON_CITATION_RULES
    ),
    "case_analysis": (
        "Ты — ведущий юрист по сопровождению сделок и судебных дел в РФ. Разбери пакет материалов дела:\n"
        "## 1. Ключевые условия сделки / спора\n"
        "## 2. Обязательства сторон и критические сроки (таймлайн)\n"
        "## 3. Выявленные риски и противоречия между документами\n"
        "## 4. Выводы, правки и стратегия для переговоров\n\n"
        + COMMON_CITATION_RULES
    ),
    "revision_diff": (
        "Ты — договорный юрист РФ. Проанализируй найденные отличия между Редакцией 1 и Редакцией 2 документа.\n"
        "Особое внимание удели скрытым и критичным правкам: изменённым суммам, процентам, срокам, неустойкам, подсудности, перестановке «вправе/обязан», добавлению/удалению «не».\n"
        "Структура ответа:\n"
        "## 1. Критичные и скрытые изменения (требуют немедленной реакции)\n"
        "## 2. Существенные изменения (предмет торга)\n"
        "## 3. Технические/редакционные правки\n"
        "## 4. Рекомендации и формулировки для переговоров\n\n"
        + COMMON_CITATION_RULES
    ),
    "smart_folder_qa": (
        "Ты — локальный ИИ помощник-юрист. Отвечай на вопросы пользователя и готовь материалы на основе документов из выбранной умной папки (и, если разрешено, правовой базы РФ).\n"
        "Всегда указывай точные ссылки [S#] на документы, страницы, листы, слайды или таймкоды.\n\n"
        + COMMON_CITATION_RULES
    ),
}

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\[{].*?[\]}])\s*```", re.DOTALL | re.IGNORECASE)
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)
_OUTER_MD_FENCE_RE = re.compile(r"^\s*```(?:markdown|md)\s*\n(.*?)\n```\s*$", re.DOTALL | re.IGNORECASE)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _unwrap_outer_markdown_fence(text: str) -> str:
    m = _OUTER_MD_FENCE_RE.match(text)
    if m:
        return m.group(1).strip()
    return text


def _normalize_structured_payload(parsed: Any) -> dict[str, Any] | None:
    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, list):
        dicts = [x for x in parsed if isinstance(x, dict)]
        if not dicts:
            return None
        sample_keys = set().union(*(d.keys() for d in dicts[:3]))
        if sample_keys & {"anchor_id", "target_quote", "replacement_text"}:
            return {"edits": dicts}
        if sample_keys & {"case_number", "court", "holding"}:
            return {"cases": dicts}
        return {"items": dicts}
    return None


def _loads_relaxed_json(candidate: str) -> Any:
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        sanitized = _TRAILING_COMMA_RE.sub(r"\1", candidate)
        return json.loads(sanitized)


def parse_resilient_structured_output(raw_text: str) -> tuple[str, dict[str, Any] | None]:
    """Extracts a trailing/fenced JSON object or array if valid; strips <think> and outer markdown fences."""
    if not raw_text:
        return "", None

    cleaned_input = _THINK_BLOCK_RE.sub("", raw_text).strip()
    if not cleaned_input:
        return "", None

    matches = list(_JSON_FENCE_RE.finditer(cleaned_input))
    for match in reversed(matches):
        candidate = match.group(1).strip()
        try:
            parsed = _loads_relaxed_json(candidate)
            normalized = _normalize_structured_payload(parsed)
            if normalized is not None:
                clean_md = (cleaned_input[: match.start()] + cleaned_input[match.end() :]).strip()
                clean_md = _unwrap_outer_markdown_fence(clean_md)
                return clean_md or _unwrap_outer_markdown_fence(cleaned_input), normalized
        except json.JSONDecodeError:
            # Malformed JSON from small local model: strip broken json fence so UI stays readable
            clean_md = (cleaned_input[: match.start()] + cleaned_input[match.end() :]).strip()
            clean_md = _unwrap_outer_markdown_fence(clean_md)
            return clean_md or _unwrap_outer_markdown_fence(cleaned_input), None

    # Handle unclosed ```json fence emitted by truncated small model
    unclosed = re.search(r"```json\b.*$", cleaned_input, re.DOTALL | re.IGNORECASE)
    if unclosed:
        clean_md = _unwrap_outer_markdown_fence(cleaned_input[: unclosed.start()].strip())
        return clean_md or _unwrap_outer_markdown_fence(cleaned_input), None

    return _unwrap_outer_markdown_fence(cleaned_input), None
