from __future__ import annotations

from datetime import date as DateType
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


Action = Literal[
    "create_transaction",
    "update_transaction",
    "delete_transaction",
    "list_transactions",
    "summary",
    "create_category",
    "help",
    "unknown",
]

VALID_ACTIONS = {
    "create_transaction",
    "update_transaction",
    "delete_transaction",
    "list_transactions",
    "summary",
    "create_category",
    "help",
    "unknown",
}


class ParsedIntent(BaseModel):
    """Intent returned by the LLM (validated before touching the MFC)."""

    action: Action = "unknown"
    description: str | None = None
    search: str | None = None
    amount: Decimal | None = None
    date: DateType | None = None
    type: Literal["INCOME", "EXPENSE"] | None = None
    category: str | None = None
    installments: int | None = None
    recurring: bool | None = None
    occurrences: int | None = None
    month: int | None = None
    year: int | None = None
    transaction_id: int | None = None
    scope: Literal["single", "group", "group_forward"] | None = None
    reply: str | None = None

    @field_validator("action", mode="before")
    @classmethod
    def _normalize_action(cls, value: Any) -> str:
        if isinstance(value, str):
            clean = value.strip().lower()
            if clean in VALID_ACTIONS:
                return clean
        return "unknown"

    @field_validator("type", mode="before")
    @classmethod
    def _normalize_type(cls, value: Any) -> str | None:
        if value is None:
            return None
        clean = str(value).strip().upper()
        if clean in {"INCOME", "EXPENSE"}:
            return clean
        if clean in {"RECEITA", "ENTRADA"}:
            return "INCOME"
        if clean in {"DESPESA", "SAIDA", "SAÍDA", "GASTO"}:
            return "EXPENSE"
        return None

    @field_validator("scope", mode="before")
    @classmethod
    def _normalize_scope(cls, value: Any) -> str | None:
        if value is None:
            return None
        clean = str(value).strip().lower()
        if clean in {"single", "group", "group_forward"}:
            return clean
        return None

    @field_validator("amount", mode="before")
    @classmethod
    def _parse_amount(cls, value: Any) -> Decimal | None:
        if value is None or value == "":
            return None
        if isinstance(value, (int, float, Decimal)):
            return Decimal(str(value))
        if isinstance(value, str):
            raw = value.strip().replace("R$", "").replace(" ", "")
            if not raw:
                return None
            # Accept both 1234.56 and pt-BR 1.234,56
            if "," in raw and "." in raw:
                raw = raw.replace(".", "").replace(",", ".")
            elif "," in raw:
                raw = raw.replace(",", ".")
            try:
                return Decimal(raw)
            except InvalidOperation:
                return None
        return None

    @field_validator("date", mode="before")
    @classmethod
    def _parse_date(cls, value: Any) -> Any:
        if value is None or value == "":
            return None
        return value

    @field_validator(
        "description",
        "search",
        "category",
        "reply",
        mode="before",
    )
    @classmethod
    def _strip_strings(cls, value: Any) -> str | None:
        if value is None:
            return None
        clean = str(value).strip()
        return clean or None


class ChatRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    chat_id: str = Field(min_length=1, max_length=64)
    update_id: int | None = None


class ChatResponse(BaseModel):
    reply: str
    action: str | None = None
    ok: bool = True
