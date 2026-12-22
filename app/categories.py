from __future__ import annotations

import re
from typing import Any

from app.formatting import normalize_text

# Palavras funcionais que não ajudam a identificar uma categoria.
STOPWORDS = {
    "a",
    "as",
    "o",
    "os",
    "um",
    "uma",
    "uns",
    "umas",
    "de",
    "da",
    "do",
    "das",
    "dos",
    "em",
    "no",
    "na",
    "nos",
    "nas",
    "ao",
    "aos",
    "com",
    "para",
    "por",
    "e",
    "ou",
    "que",
    "meu",
    "minha",
    "meus",
    "minhas",
    "referente",
    "sobre",
}

# Tokens genéricos de categorias de cartão (ex.: "Cartão Caixa").
GENERIC_CATEGORY_TOKENS = {"cartao", "cartoes"}

# Categorias de uma palavra só que são ambíguas sem o contexto de "cartão".
AMBIGUOUS_SOLO_TOKENS = {"caixa"}

PAYMENT_MARKERS = (
    "cartao",
    "pix",
    "conta",
    "banco",
    "dinheiro",
    "debito",
    "credito",
    "carteira",
)


def category_tokens(value: str | None) -> tuple[str, ...]:
    normalized = normalize_text(value)
    cleaned = re.sub(r"[^a-z0-9\s]", " ", normalized)
    tokens = [
        "cartao" if token == "cartoes" else token
        for token in cleaned.split()
        if len(token) >= 2 and token not in STOPWORDS
    ]
    return tuple(tokens)


def is_payment_category(name: str | None) -> bool:
    normalized = normalize_text(name)
    return any(marker in normalized for marker in PAYMENT_MARKERS)


def categories_use_payment_methods(categories: list[dict[str, Any]]) -> bool:
    return any(is_payment_category(str(item.get("name") or "")) for item in categories)


def rank_mentioned_categories(
    text: str,
    categories: list[dict[str, Any]],
    tx_type: str | None = None,
) -> list[dict[str, Any]]:
    """Categorias existentes citadas explicitamente no texto do usuário.

    Considera o nome completo (ignorando acentos, maiúsculas e conectivos como
    "de/da/do") e também o núcleo do nome de categorias de cartão/conta
    (ex.: "no Inter" -> "Cartão Inter"). Categorias de pagamento têm prioridade
    sobre categorias que coincidem apenas com o item da compra.
    """
    message_tokens = set(category_tokens(text))
    if not message_tokens:
        return []

    scored: list[tuple[int, int, str, dict[str, Any]]] = []
    for item in categories:
        if tx_type and item.get("type") != tx_type:
            continue
        name = str(item.get("name") or "")
        tokens = set(category_tokens(name))
        if not tokens:
            continue

        full_match = tokens.issubset(message_tokens)
        core_tokens = tokens - GENERIC_CATEGORY_TOKENS
        core_match = bool(core_tokens) and core_tokens.issubset(message_tokens)
        if not full_match and not core_match:
            continue
        # "paguei no caixa" não deve virar "Cartão Caixa" sem a palavra cartão.
        if (
            not full_match
            and core_tokens
            and core_tokens.issubset(AMBIGUOUS_SOLO_TOKENS)
        ):
            continue

        score = 0
        if is_payment_category(name):
            score += 100
        if full_match:
            score += 30
        score += len(tokens) * 5 + len(core_tokens) * 3
        scored.append((score, len(name), normalize_text(name), item))

    scored.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
    return [row[3] for row in scored]


def dominant_mentioned_category(
    text: str,
    categories: list[dict[str, Any]],
    tx_type: str | None = None,
) -> dict[str, Any] | None:
    ranked = rank_mentioned_categories(text, categories, tx_type)
    return ranked[0] if ranked else None
