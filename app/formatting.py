from __future__ import annotations

import html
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


def transaction_amount(tx: dict[str, Any]) -> Decimal:
    try:
        return Decimal(str(tx.get("amount") if tx.get("amount") is not None else 0))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _short_date(value: Any) -> str:
    if not value:
        return "-"
    try:
        if isinstance(value, date):
            parsed = value
        else:
            parsed = date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value)
    return parsed.strftime("%d/%m")


def _fit_cell(value: Any, width: int, align: str = "left") -> str:
    text = " ".join(str(value if value is not None else "-").split())
    if len(text) > width:
        text = text[: max(0, width - 1)] + "…"
    return text.ljust(width) if align == "left" else text.rjust(width)


def _short_category(value: Any) -> str:
    text = " ".join(str(value if value is not None else "-").split())
    if text.lower().startswith("cartão "):
        return text[7:]
    return text


def format_transactions_table(transactions: list[dict[str, Any]]) -> str:
    """Monta tabela monoespaçada ordenada do menor para o maior valor."""
    ordered = sorted(transactions, key=transaction_amount)
    widths = (4, 5, 18, 12, 11)
    lines = [
        " ".join(
            (
                "#".ljust(widths[0]),
                "Data".ljust(widths[1]),
                "Descrição".ljust(widths[2]),
                "Categoria".ljust(widths[3]),
                "Valor".rjust(widths[4]),
            )
        ),
        " ".join("-" * width for width in widths),
    ]
    for tx in ordered:
        cells = (
            _fit_cell(tx.get("id", "?"), widths[0]),
            _fit_cell(_short_date(tx.get("date")), widths[1]),
            _fit_cell(tx.get("description") or "-", widths[2]),
            _fit_cell(
                _short_category(
                    tx.get("categoryName") or tx.get("category") or "-"
                ),
                widths[3],
            ),
            _fit_cell(brl(tx.get("amount")), widths[4], align="right"),
        )
        lines.append(html.escape(" ".join(cells), quote=False))
    return "\n".join(lines)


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
