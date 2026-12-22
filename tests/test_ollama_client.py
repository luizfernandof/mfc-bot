import asyncio
import json
from datetime import date

import httpx
import pytest

from app.ollama_client import (
    OllamaClient,
    OllamaError,
    clean_description,
    normalize_schedule,
)
from app.schemas import ParsedIntent


def test_ollama_client_sends_schema_and_parses_json():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content)
        content = json.dumps(
            {
                "action": "create_transaction",
                "description": "Gasolina - Inter",
                "amount": 50,
                "date": "2026-12-21",
                "type": "EXPENSE",
                "category": "Transporte",
            }
        )
        return httpx.Response(200, json={"message": {"content": content}})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ollama = OllamaClient(
                "http://ollama:11434",
                "qwen2.5:7b-instruct",
                http_client=client,
            )
            return await ollama.parse_intent(
                "Gastei 50 reais com gasolina no Inter",
                today=date(2026, 12, 21),
                weekday="segunda-feira",
                timezone="America/Sao_Paulo",
                categories=[
                    {"id": 2, "name": "Transporte", "type": "EXPENSE"}
                ],
            )

    intent = asyncio.run(scenario())

    assert isinstance(intent, ParsedIntent)
    assert intent.action == "create_transaction"
    assert float(intent.amount) == 50.0
    assert intent.category == "Transporte"
    assert captured["path"] == "/api/chat"
    body = captured["body"]
    assert body["model"] == "qwen2.5:7b-instruct"
    assert body["stream"] is False
    assert body["format"]["required"] == ["action"]
    assert body["keep_alive"] == "5m"
    assert body["options"]["temperature"] == 0.1
    assert body["options"]["num_ctx"] == 4096
    assert body["options"]["num_predict"] == 256
    system_prompt = body["messages"][0]["content"]
    assert "2026-12-21" in system_prompt
    assert "Ontem: 2026-12-20" in system_prompt
    assert "Amanhã: 2026-12-22" in system_prompt
    assert "Transporte (EXPENSE)" in system_prompt
    assert "America/Sao_Paulo" in system_prompt
    assert "Não suponha informações" in system_prompt
    assert '"description":"Gasolina"' in system_prompt
    assert "no cartão do Inter" in system_prompt
    assert "Gasolina - Posto Shell" in system_prompt


def test_prompt_treats_cards_as_categories_when_account_uses_payment_methods():
    from app.ollama_client import build_system_prompt

    prompt = build_system_prompt(
        today=date(2026, 12, 22),
        weekday="terça-feira",
        timezone="America/Sao_Paulo",
        categories=[
            {"id": 15, "name": "Alimentação", "type": "INCOME"},
            {"id": 6, "name": "Cartão Caixa", "type": "EXPENSE"},
            {"id": 2, "name": "Cartão Inter", "type": "EXPENSE"},
            {"id": 13, "name": "Pix", "type": "EXPENSE"},
            {"id": 4, "name": "Salário", "type": "INCOME"},
        ],
    )

    assert "representam principalmente a forma de pagamento/conta/cartão" in prompt
    assert (
        '"adicionar uma despesa de 50 reais no cartão caixa referente a gasolina"'
        in prompt
    )
    assert '"description":"Gasolina"' in prompt
    assert '"category":"Cartão Caixa"' in prompt
    assert '"category":"Pix"' in prompt
    assert "NUNCA use o item como categoria" in prompt


def test_ollama_http_error_raises_friendly_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="model not found")

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ollama = OllamaClient("http://ollama:11434", "missing", http_client=client)
            with pytest.raises(OllamaError) as exc_info:
                await ollama.parse_intent(
                    "oi",
                    today=date(2026, 12, 21),
                    weekday="segunda-feira",
                    timezone="America/Sao_Paulo",
                    categories=[],
                )
            return exc_info.value

    error = asyncio.run(scenario())
    assert "missing" in str(error)


def test_ollama_invalid_json_raises_friendly_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"content": "não é json"}})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ollama = OllamaClient("http://ollama:11434", "model", http_client=client)
            with pytest.raises(OllamaError):
                await ollama.parse_intent(
                    "oi",
                    today=date(2026, 12, 21),
                    weekday="segunda-feira",
                    timezone="America/Sao_Paulo",
                    categories=[],
                )

    asyncio.run(scenario())


def test_mentioned_category_ranking_prefers_payment_category():
    from app.categories import rank_mentioned_categories

    categories = [
        {"id": 6, "name": "Cartão Caixa", "type": "EXPENSE"},
        {"id": 2, "name": "Cartão Inter", "type": "EXPENSE"},
        {"id": 13, "name": "Pix", "type": "EXPENSE"},
        {"id": 16, "name": "Gasolina", "type": "EXPENSE"},
    ]

    ranked = rank_mentioned_categories(
        "despesa de 50 reais no cartão caixa referente a gasolina",
        categories,
        "EXPENSE",
    )
    assert [item["name"] for item in ranked] == ["Cartão Caixa", "Gasolina"]

    ranked = rank_mentioned_categories(
        "gastei 50 no cartão do Inter", categories, "EXPENSE"
    )
    assert ranked[0]["name"] == "Cartão Inter"

    ranked = rank_mentioned_categories(
        "paguei 40 no pix", categories, "EXPENSE"
    )
    assert ranked[0]["name"] == "Pix"

    # "caixa" sozinho é ambíguo (caixa do mercado x Cartão Caixa).
    ranked = rank_mentioned_categories(
        "paguei 40 no caixa do mercado", categories, "EXPENSE"
    )
    assert all(item["name"] != "Cartão Caixa" for item in ranked)


def test_mentioned_category_ranking_requires_same_type():
    from app.categories import rank_mentioned_categories

    categories = [
        {"id": 15, "name": "Alimentação", "type": "INCOME"},
        {"id": 6, "name": "Cartão Caixa", "type": "EXPENSE"},
    ]

    assert rank_mentioned_categories(
        "recebi alimentação no cartão caixa", categories, "INCOME"
    ) == [{"id": 15, "name": "Alimentação", "type": "INCOME"}]


def test_creation_category_priority_helpers():
    from app.categories import categories_use_payment_methods, is_payment_category

    assert is_payment_category("Cartão Caixa")
    assert is_payment_category("Cartão Inter")
    assert is_payment_category("Pix")
    assert not is_payment_category("Gasolina")
    assert categories_use_payment_methods(
        [{"name": "Cartão Caixa"}, {"name": "Gasolina"}]
    )
    assert not categories_use_payment_methods(
        [{"name": "Alimentação"}, {"name": "Transporte"}]
    )


def test_parsed_intent_normalizes_user_friendly_values():
    intent = ParsedIntent.model_validate(
        {
            "action": "CREATE_TRANSACTION",
            "amount": "R$ 1.234,56",
            "type": "despesa",
            "date": "2026-12-21",
            "description": "  Mercado  ",
            "unknown_field": "ignored",
        }
    )

    assert intent.action == "create_transaction"
    assert intent.amount == ParsedIntent.model_validate({"amount": 1234.56}).amount
    assert intent.type == "EXPENSE"
    assert intent.date == date(2026, 12, 21)
    assert intent.description == "Mercado"


def test_schedule_prefers_installments_over_hallucinated_recurrence():
    intent = ParsedIntent.model_validate(
        {
            "action": "create_transaction",
            "description": "Tênis",
            "amount": 300,
            "type": "EXPENSE",
            "category": "Lazer",
            "installments": 3,
            "recurring": True,
            "occurrences": 3,
        }
    )
    result = normalize_schedule(
        intent, "comprei um tenis de 300 reais em 3 vezes no cartao inter"
    )
    assert result.installments == 3
    assert result.recurring is False
    assert result.occurrences is None


def test_schedule_extracts_recurring_occurrences_from_text():
    intent = ParsedIntent.model_validate(
        {
            "action": "create_transaction",
            "description": "Aluguel",
            "amount": 1500,
            "type": "EXPENSE",
            "category": "Moradia",
        }
    )
    result = normalize_schedule(intent, "Aluguel 1500 todo mês por 12 meses")
    assert result.recurring is True
    assert result.occurrences == 12
    assert result.installments is None


def test_schedule_drops_recurring_when_text_has_no_signal():
    intent = ParsedIntent.model_validate(
        {
            "action": "create_transaction",
            "description": "TV",
            "amount": 1200,
            "type": "EXPENSE",
            "category": "Lazer",
            "installments": 10,
            "recurring": True,
            "occurrences": 10,
        }
    )
    result = normalize_schedule(intent, "comprei uma tv de 1200 em 10x")
    assert result.installments == 10
    assert result.recurring is False
    assert result.occurrences is None


def test_clean_description_removes_payment_method_but_keeps_place():
    assert clean_description("Gasolina no cartão do Inter") == "Gasolina"
    assert clean_description("Gasolina - Cartão Inter") == "Gasolina"
    assert (
        clean_description("Gasolina - Posto Ipiranga no cartão Inter")
        == "Gasolina - Posto Ipiranga"
    )
    assert clean_description("Almoço no pix") == "Almoço"
    assert clean_description("Remédio na Farmácia") == "Remédio na Farmácia"
    assert clean_description("Gasolina - Posto Shell") == "Gasolina - Posto Shell"


def test_parsed_intent_invalid_action_becomes_unknown():
    intent = ParsedIntent.model_validate({"action": "fazer_pix"})
    assert intent.action == "unknown"

    invalid_amount = ParsedIntent.model_validate(
        {"action": "create_transaction", "amount": "muito", "type": "xyz"}
    )
    assert invalid_amount.amount is None
    assert invalid_amount.type is None
