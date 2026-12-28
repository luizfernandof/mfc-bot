from __future__ import annotations

import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

SEPARATOR = "━━━━━━━━━━━━━━━━━━━━"


def normalize_text(value: str | None) -> str:
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(without_accents.lower().split())


def brl(value: Any) -> str:
    try:
        number = Decimal(str(value if value is not None else 0))
    except (InvalidOperation, ValueError):
        number = Decimal("0")
    formatted = f"{number:,.2f}"
    return "R$ " + formatted.replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_date(value: Any) -> str:
    if not value:
        return "-"
    try:
        if isinstance(value, date):
            parsed = value
        else:
            parsed = date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value)
    return parsed.strftime("%d/%m/%Y")


def type_label(value: str | None) -> str:
    return "receita" if value == "INCOME" else "despesa"


def type_icon(value: str | None) -> str:
    return "💰" if value == "INCOME" else "💸"


def format_transaction_line(tx: dict[str, Any]) -> str:
    tx_id = tx.get("id", "?")
    tx_date = fmt_date(tx.get("date"))
    description = tx.get("description") or "-"
    amount = brl(tx.get("amount"))
    category = tx.get("categoryName") or tx.get("category") or "-"
    icon = type_icon(tx.get("type"))
    return (
        f"{icon} #{tx_id} | {tx_date} | {description} | {amount} | "
        f"🏷️ {category} ({type_label(tx.get('type'))})"
    )


def format_transaction_card(tx: dict[str, Any]) -> str:
    tx_id = tx.get("id", "?")
    tx_date = fmt_date(tx.get("date"))
    description = tx.get("description") or "-"
    amount = brl(tx.get("amount"))
    category = tx.get("categoryName") or tx.get("category") or "-"
    icon = type_icon(tx.get("type"))
    return (
        f"{icon} #{tx_id} • {tx_date} • {amount}\n"
        f"   📝 {description}\n"
        f"   🏷️ {category} • {type_label(tx.get('type'))}"
    )
