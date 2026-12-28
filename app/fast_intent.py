from __future__ import annotations

import re
from datetime import date

from app.formatting import normalize_text
from app.schemas import ParsedIntent

MONTHS = {
    "janeiro": 1,
    "jan": 1,
    "fevereiro": 2,
    "fev": 2,
    "marco": 3,
    "mar": 3,
    "abril": 4,
    "abr": 4,
    "maio": 5,
    "mai": 5,
    "junho": 6,
    "jun": 6,
    "julho": 7,
    "jul": 7,
    "agosto": 8,
    "ago": 8,
    "setembro": 9,
    "set": 9,
    "outubro": 10,
    "out": 10,
    "novembro": 11,
    "nov": 11,
    "dezembro": 12,
    "dez": 12,
}

CONNECTORS = {
    "de",
    "do",
    "da",
    "no",
    "na",
    "em",
    "nesse",
    "neste",
    "desse",
    "deste",
    "para",
    "o",
    "a",
    "os",
    "as",
    "um",
    "uma",
}

PERIOD_FILLERS = {"mes", "ano", "atual", "corrente", "vigente"}

SUMMARY_RE = re.compile(
    r"^(?:(?:me\s+)?(?:faca|faz|mostra|mostre|manda|mande|envia|envie)\s+"
    r"|qual\s+(?:e\s+)?o\s+)?"
    r"(?:o\s+)?resumo(?:\s+financeiro)?(?:\s+(?P<period>.*))?$"
)

LIST_RE = re.compile(
    r"^(?:(?:quais(?:\s+(?:foram|sao|seriam))?"
    r"|(?:me\s+)?(?:mostra|mostre|lista|liste|exibe|exiba|manda|mande"
    r"|envia|envie|quero\s+ver|ver))\s+)*"
    r"(?:(?:as|os|minhas|meus|todas|todos)\s+)*"
    r"(?P<kind>despesas|gastos|saidas|receitas|entradas|transacoes|lancamentos)"
    r"(?:\s+(?P<period>.*))?$"
)

KIND_TO_TYPE = {
    "despesas": "EXPENSE",
    "gastos": "EXPENSE",
    "saidas": "EXPENSE",
    "receitas": "INCOME",
    "entradas": "INCOME",
    "transacoes": None,
    "lancamentos": None,
}


def _normalize(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9\s]", " ", normalize_text(value))
    return " ".join(normalized.split())


def _previous_month(today: date) -> tuple[int, int]:
    if today.month == 1:
        return 12, today.year - 1
    return today.month - 1, today.year


def _parse_period(period: str | None, today: date) -> tuple[int, int] | None:
    """Interpreta período relativo/mês por extenso.

    Retorna (mês, ano) ou None se o texto não for um período reconhecido.
    """
    if not period:
        return today.month, today.year

    normalized = _normalize(period)
    if not normalized:
        return today.month, today.year

    tokens = [
        token
        for token in normalized.split()
        if token not in CONNECTORS and token not in PERIOD_FILLERS
    ]

    if not tokens:
        return today.month, today.year

    if tokens == ["passado"]:
        return _previous_month(today)

    month: int | None = None
    year: int | None = None
    remaining: list[str] = []

    for token in tokens:
        if token in MONTHS and month is None:
            month = MONTHS[token]
            continue
        if token.isdigit():
            number = int(token)
            if 1 <= number <= 12 and month is None:
                month = number
                continue
            if 1900 <= number <= 2100 and year is None:
                year = number
                continue
        remaining.append(token)

    # Conectivo "de" já foi removido; tokens como "passado" junto com mês
    # não fazem parte dos formatos suportados.
    if remaining or month is None:
        return None

    return month, year if year is not None else today.year


def parse_fast_intent(text: str, today: date) -> ParsedIntent | None:
    """Interpreta consultas simples sem chamar o modelo de linguagem."""
    normalized = _normalize(text)
    if not normalized:
        return None

    summary_match = SUMMARY_RE.fullmatch(normalized)
    if summary_match:
        period = _parse_period(summary_match.group("period"), today)
        if period is None:
            return None
        month, year = period
        return ParsedIntent(action="summary", month=month, year=year)

    list_match = LIST_RE.fullmatch(normalized)
    if list_match:
        period = _parse_period(list_match.group("period"), today)
        if period is None:
            return None
        month, year = period
        return ParsedIntent(
            action="list_transactions",
            type=KIND_TO_TYPE[list_match.group("kind")],
            month=month,
            year=year,
        )

    return None
