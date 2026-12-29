from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from app.config import Settings
from app.interpreter import Interpreter
from app.mfc_client import MFCError
from app.schemas import ParsedIntent
from app.storage import Storage

DEFAULT_CATEGORIES = [
    {"id": 1, "name": "Alimentação", "type": "EXPENSE"},
    {"id": 2, "name": "Transporte", "type": "EXPENSE"},
    {"id": 3, "name": "Salário", "type": "INCOME"},
]


class FakeMFC:
    def __init__(
        self,
        categories: list[dict[str, Any]] | None = None,
        transactions: list[dict[str, Any]] | None = None,
    ) -> None:
        self.categories = deepcopy(categories or DEFAULT_CATEGORIES)
        self.transactions = deepcopy(transactions or [])
        self.created: list[dict[str, Any]] = []
        self.updated: list[tuple[int, dict[str, Any]]] = []
        self.deleted: list[tuple[int, str | None]] = []
        self.created_categories: list[tuple[str, str]] = []
        self.updated_categories: list[tuple[int, str, str]] = []
        self.list_calls: list[dict[str, Any]] = []
        self.summary_calls: list[tuple[int, int]] = []
        self._next_tx_id = max(
            (int(tx.get("id", 0)) for tx in self.transactions), default=0
        ) + 1
        self._next_category_id = max(
            (int(cat.get("id", 0)) for cat in self.categories), default=0
        ) + 1

    async def list_categories_options(self) -> list[dict[str, Any]]:
        return deepcopy(self.categories)

    async def create_category(self, name: str, category_type: str) -> dict[str, Any]:
        self.created_categories.append((name, category_type))
        category = {"id": self._next_category_id, "name": name, "type": category_type}
        self._next_category_id += 1
        self.categories.append(category)
        return deepcopy(category)

    async def update_category(
        self, category_id: int, name: str, category_type: str
    ) -> dict[str, Any]:
        self.updated_categories.append((category_id, name, category_type))
        for category in self.categories:
            if int(category["id"]) == int(category_id):
                category["name"] = name
                category["type"] = category_type
                return deepcopy(category)
        raise MFCError("Categoria não encontrada", status_code=404)

    async def create_transaction(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.created.append(deepcopy(payload))
        category = next(
            (c for c in self.categories if c["id"] == payload["categoryId"]), None
        )
        tx = {
            "id": self._next_tx_id,
            "description": payload["description"],
            "amount": payload["amount"],
            "date": payload["date"],
            "type": payload["type"],
            "categoryName": category["name"] if category else "?",
            "groupId": None,
            "groupType": None,
        }
        self._next_tx_id += 1
        self.transactions.append(tx)
        return deepcopy(tx)

    async def list_transactions(self, **params: Any) -> dict[str, Any]:
        self.list_calls.append(deepcopy(params))
        content = list(self.transactions)
        search = params.get("search")
        if search:
            needle = str(search).lower()
            content = [
                tx for tx in content if needle in str(tx.get("description", "")).lower()
            ]
        if params.get("type"):
            content = [tx for tx in content if tx.get("type") == params["type"]]
        if params.get("month") and params.get("year"):
            prefix = f"{int(params['year']):04d}-{int(params['month']):02d}"
            content = [tx for tx in content if str(tx.get("date", "")).startswith(prefix)]
        if params.get("startDate"):
            content = [
                tx for tx in content if str(tx.get("date", "")) >= params["startDate"]
            ]
        if params.get("endDate"):
            content = [
                tx for tx in content if str(tx.get("date", "")) <= params["endDate"]
            ]
        content.sort(key=lambda tx: tx.get("date", ""), reverse=True)
        total = len(content)
        size = int(params.get("size") or total or 10)
        page_number = int(params.get("page") or 0)
        start = page_number * size
        total_pages = (total + size - 1) // size if total else 0
        return {
            "content": deepcopy(content[start : start + size]),
            "totalElements": total,
            "page": {
                "size": size,
                "number": page_number,
                "totalElements": total,
                "totalPages": total_pages,
            },
        }

    async def get_transaction(self, transaction_id: int) -> dict[str, Any]:
        for tx in self.transactions:
            if int(tx["id"]) == int(transaction_id):
                return deepcopy(tx)
        raise MFCError("Transação não encontrada", status_code=404)

    async def update_transaction(
        self, transaction_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        self.updated.append((transaction_id, deepcopy(payload)))
        for tx in self.transactions:
            if int(tx["id"]) == int(transaction_id):
                category = next(
                    (c for c in self.categories if c["id"] == payload["categoryId"]),
                    None,
                )
                tx.update(
                    {
                        "description": payload["description"],
                        "amount": payload["amount"],
                        "date": payload["date"],
                        "type": payload["type"],
                        "categoryName": category["name"] if category else "?",
                    }
                )
                return deepcopy(tx)
        raise MFCError("Transação não encontrada", status_code=404)

    async def delete_transaction(
        self, transaction_id: int, scope: str | None = "single"
    ) -> None:
        self.deleted.append((transaction_id, scope))
        if scope == "single":
            self.transactions = [
                tx for tx in self.transactions if int(tx["id"]) != int(transaction_id)
            ]

    async def dashboard_summary(self, month: int, year: int) -> dict[str, Any]:
        self.summary_calls.append((month, year))
        return {
            "totalIncome": Decimal("3500.00"),
            "totalExpense": Decimal("1200.50"),
            "balance": Decimal("2299.50"),
            "expenseByCategory": [
                {"category": "Transporte", "total": Decimal("300.00")}
            ],
            "previousIncome": Decimal("0"),
            "previousExpense": Decimal("0"),
            "previousBalance": Decimal("0"),
        }


class FakeOllama:
    def __init__(self, intents: list[Any] | None = None) -> None:
        self.intents = list(intents or [])
        self.calls: list[dict[str, Any]] = []

    async def parse_intent(self, text: str, **kwargs: Any) -> ParsedIntent:
        self.calls.append({"text": text, **kwargs})
        if not self.intents:
            raise AssertionError("FakeOllama: nenhum intent configurado")
        intent = self.intents.pop(0)
        if isinstance(intent, ParsedIntent):
            return intent
        return ParsedIntent.model_validate(intent)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "database_path": ":memory:",
        "mfc_email": "bot@example.com",
        "mfc_password": "secret",
        "telegram_allowed_chat_ids": "123",
        "timezone": "America/Sao_Paulo",
        "auto_create_category": False,
        "max_list_results": 10,
    }
    values.update(overrides)
    return Settings(**values)


def make_interpreter(
    *,
    intents: list[Any] | None = None,
    categories: list[dict[str, Any]] | None = None,
    transactions: list[dict[str, Any]] | None = None,
    settings: Settings | None = None,
) -> tuple[Interpreter, FakeMFC, FakeOllama, Storage]:
    storage = Storage(":memory:")
    mfc = FakeMFC(categories=categories, transactions=transactions)
    ollama = FakeOllama(intents)
    now = datetime(2026, 12, 21, 12, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
    interpreter = Interpreter(
        settings or make_settings(), mfc, ollama, storage, now=lambda: now
    )
    return interpreter, mfc, ollama, storage
