import asyncio

from tests.fakes import make_interpreter, make_settings


def test_create_transaction_happy_path():
    interpreter, mfc, ollama, _ = make_interpreter(
        intents=[
            {
                "action": "create_transaction",
                "description": "Gasolina - Inter",
                "amount": "50.00",
                "type": "EXPENSE",
                "category": "Transporte",
            }
        ]
    )

    response = asyncio.run(
        interpreter.handle_message(
            "Gastei 50 reais com gasolina no Inter", "chat-1", update_id=1
        )
    )

    assert response.ok
    assert response.action == "create_transaction"
    assert "inserida" in response.reply
    assert "Gasolina - Inter" in response.reply
    assert len(mfc.created) == 1
    payload = mfc.created[0]
    assert payload["description"] == "Gasolina - Inter"
    assert payload["amount"] == 50.0
    assert payload["date"] == "2026-12-21"
    assert payload["categoryId"] == 2
    assert payload["type"] == "EXPENSE"
    assert payload["installments"] == 1
    assert payload["recurring"] is False
    assert payload["occurrences"] is None
    assert ollama.calls[0]["today"].isoformat() == "2026-12-21"


def test_create_transaction_installment_expense():
    interpreter, mfc, _, _ = make_interpreter(
        intents=[
            {
                "action": "create_transaction",
                "description": "TV - Cartão",
                "amount": 1200,
                "type": "EXPENSE",
                "category": "Transporte",
                "installments": 10,
            }
        ]
    )
    response = asyncio.run(
        interpreter.handle_message("Comprei uma TV de 1200 em 10x", "chat-1")
    )

    assert response.ok
    assert "parcelada" in response.reply
    assert mfc.created[0]["installments"] == 10
    assert mfc.created[0]["amount"] == 1200.0


def test_create_transaction_missing_amount_asks_clarification():
    interpreter, mfc, _, _ = make_interpreter(
        intents=[
            {
                "action": "create_transaction",
                "description": "Gasolina",
                "type": "EXPENSE",
                "category": "Transporte",
            }
        ]
    )
    response = asyncio.run(
        interpreter.handle_message("Abasteci o carro hoje", "chat-1")
    )

    assert response.ok
    assert response.action == "clarify"
    assert mfc.created == []


def test_recurring_without_occurrences_asks_clarification():
    interpreter, mfc, _, _ = make_interpreter(
        intents=[
            {
                "action": "create_transaction",
                "description": "Aluguel",
                "amount": 1500,
                "type": "EXPENSE",
                "category": "Transporte",
                "recurring": True,
            }
        ]
    )
    response = asyncio.run(
        interpreter.handle_message("Aluguel 1500 todo mês", "chat-1")
    )

    assert response.action == "clarify"
    assert "ocorrências" in response.reply
    assert mfc.created == []


def test_installment_on_income_is_rejected():
    interpreter, mfc, _, _ = make_interpreter(
        intents=[
            {
                "action": "create_transaction",
                "description": "Salário",
                "amount": 3000,
                "type": "INCOME",
                "category": "Salário",
                "installments": 2,
            }
        ]
    )
    response = asyncio.run(
        interpreter.handle_message("Recebi 3000 em 2x", "chat-1")
    )

    assert response.action == "clarify"
    assert mfc.created == []


def test_unknown_category_flows_through_choice_and_creates_transaction():
    interpreter, mfc, _, storage = make_interpreter(
        intents=[
            {
                "action": "create_transaction",
                "description": "Gasolina - Inter",
                "amount": 50,
                "type": "EXPENSE",
                "category": "Gasolina",
            }
        ]
    )
    first = asyncio.run(
        interpreter.handle_message("Gastei 50 reais com gasolina no Inter", "chat-1")
    )

    assert first.action == "choose_category"
    assert "Transporte" in first.reply
    assert mfc.created == []
    assert storage.get_json("pending:chat-1")["kind"] == "choose_category"

    second = asyncio.run(interpreter.handle_message("transporte", "chat-1"))

    assert second.ok
    assert second.action == "create_transaction"
    assert len(mfc.created) == 1
    assert mfc.created[0]["categoryId"] == 2
    assert storage.get_json("pending:chat-1") is None


def test_unknown_category_can_be_created_in_pending_flow():
    interpreter, mfc, _, _ = make_interpreter(
        intents=[
            {
                "action": "create_transaction",
                "description": "Gasolina",
                "amount": 50,
                "type": "EXPENSE",
                "category": "Gasolina",
            }
        ]
    )
    asyncio.run(interpreter.handle_message("Gastei 50 com gasolina", "chat-1"))
    response = asyncio.run(
        interpreter.handle_message("criar Gasolina", "chat-1")
    )

    assert response.ok
    assert mfc.created_categories == [("Gasolina", "EXPENSE")]
    assert mfc.created[0]["categoryId"] == 4


def test_auto_create_category_setting():
    settings = make_settings(auto_create_category=True)
    interpreter, mfc, _, _ = make_interpreter(
        intents=[
            {
                "action": "create_transaction",
                "description": "Gasolina - Posto Ipiranga",
                "amount": 50,
                "type": "EXPENSE",
                "category": "Gasolina",
            }
        ],
        settings=settings,
    )
    response = asyncio.run(
        interpreter.handle_message(
            "Gastei 50 reais de gasolina no Posto Ipiranga", "chat-1"
        )
    )

    assert response.action == "create_transaction"
    assert mfc.created_categories == [("Gasolina", "EXPENSE")]
    assert mfc.created[0]["categoryId"] == 4
    assert mfc.created[0]["description"] == "Gasolina - Posto Ipiranga"


def test_auto_create_category_uses_item_name_without_category_hint():
    settings = make_settings(auto_create_category=True)
    interpreter, mfc, _, _ = make_interpreter(
        intents=[
            {
                "action": "create_transaction",
                "description": "Gasolina - Posto Ipiranga",
                "amount": 50,
                "type": "EXPENSE",
            }
        ],
        settings=settings,
    )
    response = asyncio.run(
        interpreter.handle_message(
            "Gastei 50 reais de gasolina no Posto Ipiranga", "chat-1"
        )
    )

    assert response.action == "create_transaction"
    assert mfc.created_categories == [("Gasolina", "EXPENSE")]


def test_mentioned_payment_category_overrides_item_guess():
    settings = make_settings(auto_create_category=True)
    categories = [
        {"id": 15, "name": "Alimentação", "type": "INCOME"},
        {"id": 6, "name": "Cartão Caixa", "type": "EXPENSE"},
        {"id": 2, "name": "Cartão Inter", "type": "EXPENSE"},
        {"id": 13, "name": "Pix", "type": "EXPENSE"},
        {"id": 16, "name": "Gasolina", "type": "EXPENSE"},
        {"id": 4, "name": "Salário", "type": "INCOME"},
    ]
    interpreter, mfc, _, _ = make_interpreter(
        categories=categories,
        settings=settings,
        intents=[
            {
                "action": "create_transaction",
                "description": "Gasolina",
                "amount": 50,
                "type": "EXPENSE",
                "category": "Gasolina",
            }
        ],
    )
    response = asyncio.run(
        interpreter.handle_message(
            "adicionar uma despesa de 50 reais no cartão caixa referente a gasolina",
            "chat-1",
        )
    )

    assert response.action == "create_transaction"
    assert mfc.created_categories == []
    assert len(mfc.created) == 1
    assert mfc.created[0]["description"] == "Gasolina"
    assert mfc.created[0]["categoryId"] == 6
    assert "Cartão Caixa" in response.reply


def test_mentioned_card_variants_map_to_existing_categories():
    settings = make_settings(auto_create_category=True)
    categories = [
        {"id": 6, "name": "Cartão Caixa", "type": "EXPENSE"},
        {"id": 2, "name": "Cartão Inter", "type": "EXPENSE"},
        {"id": 13, "name": "Pix", "type": "EXPENSE"},
        {"id": 4, "name": "Salário", "type": "INCOME"},
    ]
    interpreter, mfc, _, _ = make_interpreter(
        categories=categories,
        settings=settings,
        intents=[
            {
                "action": "create_transaction",
                "description": "Gasolina",
                "amount": 50,
                "type": "EXPENSE",
                "category": "Gasolina",
            },
            {
                "action": "create_transaction",
                "description": "Mercado",
                "amount": 40,
                "type": "EXPENSE",
                "category": "Mercado",
            },
            {
                "action": "create_transaction",
                "description": "Salário",
                "amount": 3500,
                "type": "INCOME",
                "category": "Salário",
            },
        ],
    )
    first = asyncio.run(
        interpreter.handle_message(
            "Gastei 50 reais de gasolina no cartão do Inter", "chat-1"
        )
    )
    second = asyncio.run(
        interpreter.handle_message("Gastei 40 reais no mercado no pix", "chat-1")
    )
    third = asyncio.run(
        interpreter.handle_message("Recebi 3500 de salário", "chat-1")
    )

    assert first.action == "create_transaction"
    assert second.action == "create_transaction"
    assert third.action == "create_transaction"
    assert [tx["categoryId"] for tx in mfc.created] == [2, 13, 4]
    assert mfc.created_categories == []


def test_item_category_is_not_auto_created_when_account_uses_payment_categories():
    settings = make_settings(auto_create_category=True)
    categories = [
        {"id": 6, "name": "Cartão Caixa", "type": "EXPENSE"},
        {"id": 13, "name": "Pix", "type": "EXPENSE"},
    ]
    interpreter, mfc, _, storage = make_interpreter(
        categories=categories,
        settings=settings,
        intents=[
            {
                "action": "create_transaction",
                "description": "Gasolina",
                "amount": 50,
                "type": "EXPENSE",
                "category": "Gasolina",
            }
        ],
    )
    response = asyncio.run(
        interpreter.handle_message("Gastei 50 reais de gasolina", "chat-1")
    )

    assert response.action == "choose_category"
    assert "Cartão Caixa" in response.reply
    assert mfc.created_categories == []
    assert mfc.created == []
    assert storage.get_json("pending:chat-1")["kind"] == "choose_category"


def test_new_payment_category_can_still_be_auto_created():
    settings = make_settings(auto_create_category=True)
    categories = [
        {"id": 6, "name": "Cartão Caixa", "type": "EXPENSE"},
        {"id": 13, "name": "Pix", "type": "EXPENSE"},
    ]
    interpreter, mfc, _, _ = make_interpreter(
        categories=categories,
        settings=settings,
        intents=[
            {
                "action": "create_transaction",
                "description": "Gasolina",
                "amount": 50,
                "type": "EXPENSE",
                "category": "Cartão Itaú",
            }
        ],
    )
    response = asyncio.run(
        interpreter.handle_message(
            "Gastei 50 reais de gasolina no cartão Itaú", "chat-1"
        )
    )

    assert response.action == "create_transaction"
    assert mfc.created_categories == [("Cartão Itaú", "EXPENSE")]
    assert mfc.created[0]["categoryId"] == 14


def test_category_with_same_name_and_other_type_asks_before_creating():
    settings = make_settings(auto_create_category=True)
    categories = [
        {"id": 1, "name": "Alimentação", "type": "INCOME"},
        {"id": 2, "name": "Transporte", "type": "EXPENSE"},
    ]
    interpreter, mfc, _, storage = make_interpreter(
        categories=categories,
        settings=settings,
        intents=[
            {
                "action": "create_transaction",
                "description": "Pão",
                "amount": 10,
                "type": "EXPENSE",
                "category": "Alimentação",
            }
        ],
    )
    first = asyncio.run(
        interpreter.handle_message("comprei pão no cartão da caixa 10 reais", "chat-1")
    )

    assert first.action == "category_conflict"
    assert "já existe" in first.reply
    assert "receita" in first.reply and "despesa" in first.reply
    assert mfc.created_categories == []
    assert mfc.created == []
    assert mfc.updated_categories == []
    assert storage.get_json("pending:chat-1")["kind"] == "category_conflict"

    done = asyncio.run(interpreter.handle_message("sim", "chat-1"))

    assert done.action == "create_transaction"
    assert "inserida" in done.reply
    assert mfc.updated_categories == [(1, "Alimentação", "EXPENSE")]
    assert mfc.created_categories == []
    assert mfc.created[0]["categoryId"] == 1
    assert mfc.created[0]["type"] == "EXPENSE"
    assert mfc.categories[0]["type"] == "EXPENSE"
    assert storage.get_json("pending:chat-1") is None


def test_category_conflict_can_be_cancelled():
    settings = make_settings(auto_create_category=True)
    categories = [{"id": 1, "name": "Alimentação", "type": "INCOME"}]
    interpreter, mfc, _, storage = make_interpreter(
        categories=categories,
        settings=settings,
        intents=[
            {
                "action": "create_transaction",
                "description": "Pão",
                "amount": 10,
                "type": "EXPENSE",
                "category": "Alimentação",
            }
        ],
    )
    asyncio.run(interpreter.handle_message("comprei pão 10 reais", "chat-1"))
    response = asyncio.run(interpreter.handle_message("não", "chat-1"))

    assert response.action == "cancel"
    assert mfc.updated_categories == []
    assert mfc.created_categories == []
    assert mfc.created == []
    assert mfc.categories[0]["type"] == "INCOME"
    assert storage.get_json("pending:chat-1") is None


def test_existing_category_matches_ignoring_accents_and_case():
    settings = make_settings(auto_create_category=True)
    categories = [{"id": 1, "name": "Alimentação", "type": "EXPENSE"}]
    interpreter, mfc, _, _ = make_interpreter(
        categories=categories,
        settings=settings,
        intents=[
            {
                "action": "create_transaction",
                "description": "Pão",
                "amount": 10,
                "type": "EXPENSE",
                "category": "alimentacao",
            }
        ],
    )
    response = asyncio.run(
        interpreter.handle_message("comprei pão 10 reais", "chat-1")
    )

    assert response.action == "create_transaction"
    assert mfc.created_categories == []
    assert mfc.created[0]["categoryId"] == 1


def test_pending_category_can_be_cancelled():
    interpreter, mfc, _, storage = make_interpreter(
        intents=[
            {
                "action": "create_transaction",
                "description": "Gasolina",
                "amount": 50,
                "type": "EXPENSE",
                "category": "Gasolina",
            }
        ]
    )
    asyncio.run(interpreter.handle_message("Gastei 50 com gasolina", "chat-1"))
    response = asyncio.run(interpreter.handle_message("cancelar", "chat-1"))

    assert response.action == "cancel"
    assert storage.get_json("pending:chat-1") is None
    assert mfc.created == []


def test_delete_single_transaction_requires_confirmation():
    transactions = [
        {
            "id": 12,
            "description": "Gasolina - Inter",
            "amount": 50,
            "date": "2026-12-20",
            "type": "EXPENSE",
            "categoryName": "Transporte",
        }
    ]
    interpreter, mfc, _, storage = make_interpreter(
        transactions=transactions,
        intents=[{"action": "delete_transaction", "search": "gasolina"}],
    )

    preview = asyncio.run(
        interpreter.handle_message("Exclua a gasolina de ontem", "chat-1")
    )

    assert preview.action == "pending_confirm"
    assert "#12" in preview.reply
    assert mfc.deleted == []
    assert storage.get_json("pending:chat-1")["kind"] == "confirm"

    done = asyncio.run(interpreter.handle_message("sim", "chat-1"))

    assert done.ok
    assert "excluída" in done.reply
    assert mfc.deleted == [(12, "single")]
    assert storage.get_json("pending:chat-1") is None


def test_delete_confirmation_can_be_denied():
    transactions = [
        {
            "id": 12,
            "description": "Gasolina",
            "amount": 50,
            "date": "2026-12-20",
            "type": "EXPENSE",
            "categoryName": "Transporte",
        }
    ]
    interpreter, mfc, _, _ = make_interpreter(
        transactions=transactions,
        intents=[{"action": "delete_transaction", "search": "gasolina"}],
    )
    asyncio.run(interpreter.handle_message("Exclua a gasolina", "chat-1"))
    response = asyncio.run(interpreter.handle_message("não", "chat-1"))

    assert response.action == "cancel"
    assert mfc.deleted == []


def test_delete_ambiguous_asks_for_more_detail():
    transactions = [
        {
            "id": 12,
            "description": "Gasolina - Inter",
            "amount": 50,
            "date": "2026-12-20",
            "type": "EXPENSE",
            "categoryName": "Transporte",
        },
        {
            "id": 13,
            "description": "Gasolina - Posto Shell",
            "amount": 80,
            "date": "2026-12-10",
            "type": "EXPENSE",
            "categoryName": "Transporte",
        },
    ]
    interpreter, mfc, _, storage = make_interpreter(
        transactions=transactions,
        intents=[{"action": "delete_transaction", "search": "gasolina"}],
    )
    response = asyncio.run(
        interpreter.handle_message("Exclua a gasolina", "chat-1")
    )

    assert response.action == "ambiguous"
    assert "#12" in response.reply and "#13" in response.reply
    assert storage.get_json("pending:chat-1") is None
    assert mfc.deleted == []


def test_delete_with_explicit_id_skips_search():
    transactions = [
        {
            "id": 12,
            "description": "Gasolina - Inter",
            "amount": 50,
            "date": "2026-12-20",
            "type": "EXPENSE",
            "categoryName": "Transporte",
        }
    ]
    interpreter, mfc, _, _ = make_interpreter(
        transactions=transactions,
        intents=[{"action": "delete_transaction", "transaction_id": 12}],
    )
    preview = asyncio.run(interpreter.handle_message("Exclua #12", "chat-1"))
    assert preview.action == "pending_confirm"

    asyncio.run(interpreter.handle_message("sim", "chat-1"))
    assert mfc.deleted == [(12, "single")]


def test_delete_with_numeric_search_resolves_id():
    transactions = [
        {
            "id": 41,
            "description": "Remédio na farmácia",
            "amount": 25,
            "date": "2026-12-21",
            "type": "EXPENSE",
            "categoryName": "Alimentação",
        }
    ]
    interpreter, mfc, _, _ = make_interpreter(
        transactions=transactions,
        intents=[{"action": "delete_transaction", "search": "41"}],
    )
    preview = asyncio.run(interpreter.handle_message("Exclua a transação #41", "chat-1"))
    assert preview.action == "pending_confirm"
    assert "#41" in preview.reply

    asyncio.run(interpreter.handle_message("sim", "chat-1"))
    assert mfc.deleted == [(41, "single")]


def test_update_transaction_confirmation():
    transactions = [
        {
            "id": 10,
            "description": "Gasolina - Inter",
            "amount": 50,
            "date": "2026-12-20",
            "type": "EXPENSE",
            "categoryName": "Transporte",
        }
    ]
    interpreter, mfc, _, _ = make_interpreter(
        transactions=transactions,
        intents=[
            {
                "action": "update_transaction",
                "transaction_id": 10,
                "amount": 60,
            }
        ],
    )
    preview = asyncio.run(
        interpreter.handle_message("Altere a transação #10 para 60 reais", "chat-1")
    )

    assert preview.action == "pending_confirm"
    assert "R$ 60,00" in preview.reply
    assert mfc.updated == []

    done = asyncio.run(interpreter.handle_message("sim", "chat-1"))

    assert done.action == "update_transaction"
    assert len(mfc.updated) == 1
    tx_id, payload = mfc.updated[0]
    assert tx_id == 10
    assert payload["amount"] == 60.0
    assert payload["categoryId"] == 2
    assert payload["type"] == "EXPENSE"
    assert payload["description"] == "Gasolina - Inter"
    assert payload["date"] == "2026-12-20"


def test_list_transactions():
    transactions = [
        {
            "id": 1,
            "description": "Mercado",
            "amount": 200,
            "date": "2026-12-05",
            "type": "EXPENSE",
            "categoryName": "Alimentação",
        }
    ]
    interpreter, _, _, _ = make_interpreter(
        transactions=transactions,
        intents=[
            {
                "action": "list_transactions",
                "month": 12,
                "year": 2026,
                "type": "EXPENSE",
            }
        ],
    )
    response = asyncio.run(
        interpreter.handle_message("Liste meus gastos de dezembro", "chat-1")
    )

    assert response.action == "list_transactions"
    assert "Mercado" in response.reply
    assert "R$ 200,00" in response.reply
    assert "1" in response.reply


def test_summary():
    interpreter, _, _, _ = make_interpreter(
        intents=[{"action": "summary", "month": 12, "year": 2026}]
    )
    response = asyncio.run(
        interpreter.handle_message("Resumo do mês", "chat-1")
    )

    assert response.action == "summary"
    assert "Resumo 12/2026" in response.reply
    assert "R$ 3.500,00" in response.reply
    assert "R$ 1.200,50" in response.reply
    assert "Transporte" in response.reply


def test_fast_summary_does_not_call_llm():
    interpreter, mfc, ollama, _ = make_interpreter()
    response = asyncio.run(interpreter.handle_message("RESUMO", "chat-1"))

    assert response.action == "summary"
    assert "Resumo 12/2026" in response.reply
    assert "━━━━━━━━━━━━━━━━━━━━" in response.reply
    assert "💰 Entradas:" in response.reply
    assert "💸 Saídas:" in response.reply
    assert "⚖️ Saldo:" in response.reply
    assert "🏷️ Maiores gastos:" in response.reply
    assert ollama.calls == []


def test_fast_summary_with_month_and_year_does_not_call_llm():
    interpreter, mfc, ollama, _ = make_interpreter()
    response = asyncio.run(
        interpreter.handle_message("RESUMO DEZEMBRO 2027", "chat-1")
    )

    assert response.action == "summary"
    assert "Resumo 12/2027" in response.reply
    assert mfc.summary_calls == [(12, 2027)]
    assert ollama.calls == []

    response = asyncio.run(
        interpreter.handle_message("Resumo Janeiro/2027", "chat-1")
    )
    assert response.action == "summary"
    assert "Resumo 01/2027" in response.reply
    assert mfc.summary_calls[-1] == (1, 2027)
    assert ollama.calls == []


def test_fast_monthly_expenses_does_not_call_llm():
    transactions = [
        {
            "id": 1,
            "description": "Mercado",
            "amount": 200,
            "date": "2026-12-05",
            "type": "EXPENSE",
            "categoryName": "Cartão Caixa",
        },
        {
            "id": 2,
            "description": "Salário",
            "amount": 3500,
            "date": "2026-12-05",
            "type": "INCOME",
            "categoryName": "Salário",
        },
        {
            "id": 3,
            "description": "Gasolina",
            "amount": 50,
            "date": "2026-11-20",
            "type": "EXPENSE",
            "categoryName": "Cartão Inter",
        },
    ]
    interpreter, mfc, ollama, _ = make_interpreter(transactions=transactions)
    response = asyncio.run(
        interpreter.handle_message(
            "QUAIS FORAM AS DESPESAS DESSE MES", "chat-1"
        )
    )

    assert response.action == "list_transactions"
    assert "💸 Despesas — 12/2026" in response.reply
    assert "🔎 1 transação encontrada" in response.reply
    assert "<pre>" in response.reply and "</pre>" in response.reply
    assert "Data  Descrição" in response.reply
    assert "Categoria" in response.reply and "Valor" in response.reply
    assert "Mercado" in response.reply
    assert "💸 TOTAL DE DESPESAS (1): R$ 200,00" in response.reply
    assert "Salário" not in response.reply
    assert "Gasolina" not in response.reply
    assert mfc.list_calls == [
        {
            "size": 10,
            "sort": "date,desc",
            "type": "EXPENSE",
            "month": 12,
            "year": 2026,
            "page": 0,
        }
    ]
    assert ollama.calls == []


def test_list_transactions_fetches_all_pages():
    transactions = [
        {
            "id": index,
            "description": f"Despesa {index}",
            "amount": 10,
            "date": f"2026-12-{index:02d}",
            "type": "EXPENSE",
            "categoryName": "Cartão Caixa",
        }
        for index in range(1, 23)
    ]
    interpreter, mfc, ollama, _ = make_interpreter(transactions=transactions)

    response = asyncio.run(
        interpreter.handle_message(
            "QUAIS FORAM AS DESPESAS DESSE MES", "chat-1"
        )
    )

    assert response.action == "list_transactions"
    assert "🔎 22 transações encontradas" in response.reply
    assert "Despesa 1" in response.reply
    assert "Despesa 22" in response.reply
    assert "Mostrando" not in response.reply
    assert [call["page"] for call in mfc.list_calls] == [0, 1, 2]
    assert ollama.calls == []


def test_list_transactions_table_sorts_ascending_and_totals():
    transactions = [
        {
            "id": 1,
            "description": "Maior",
            "amount": 300,
            "date": "2026-12-05",
            "type": "EXPENSE",
            "categoryName": "Cartão Caixa",
        },
        {
            "id": 2,
            "description": "Menor",
            "amount": 50,
            "date": "2026-12-06",
            "type": "EXPENSE",
            "categoryName": "Pix",
        },
        {
            "id": 3,
            "description": "Meio",
            "amount": 100,
            "date": "2026-12-07",
            "type": "EXPENSE",
            "categoryName": "Cartão Inter",
        },
    ]
    interpreter, _, _, _ = make_interpreter(transactions=transactions)
    response = asyncio.run(
        interpreter.handle_message(
            "QUAIS FORAM AS DESPESAS DESSE MES", "chat-1"
        )
    )

    reply = response.reply
    assert reply.index("50,00") < reply.index("100,00") < reply.index("300,00")
    assert reply.index("Menor") < reply.index("Meio") < reply.index("Maior")
    assert "💸 TOTAL DE DESPESAS (3): R$ 450,00" in reply


def test_list_income_table_sorts_ascending_and_totals():
    transactions = [
        {
            "id": 1,
            "description": "Bônus",
            "amount": 1500,
            "date": "2026-12-01",
            "type": "INCOME",
            "categoryName": "Salário",
        },
        {
            "id": 2,
            "description": "Salário",
            "amount": 3500,
            "date": "2026-12-05",
            "type": "INCOME",
            "categoryName": "Salário",
        },
        {
            "id": 3,
            "description": "Gasto",
            "amount": 100,
            "date": "2026-12-06",
            "type": "EXPENSE",
            "categoryName": "Pix",
        },
    ]
    interpreter, _, ollama, _ = make_interpreter(transactions=transactions)
    response = asyncio.run(
        interpreter.handle_message(
            "QUAIS FORAM AS RECEITAS DESSE MES", "chat-1"
        )
    )

    reply = response.reply
    assert "💰 Receitas — 12/2026" in reply
    assert reply.index("Bônus") < reply.index("Salário")
    assert "Gasto" not in reply
    assert "💰 TOTAL DE RECEITAS (2): R$ 5.000,00" in reply
    assert ollama.calls == []


def test_summary_lists_biggest_expenses_in_descending_order():
    interpreter, mfc, _, _ = make_interpreter()

    async def fake_summary(month: int, year: int) -> dict:
        return {
            "totalIncome": 0,
            "totalExpense": 1000,
            "balance": -1000,
            "expenseByCategory": [
                {"category": "Pequeno", "total": 100},
                {"category": "Maior", "total": 700},
                {"category": "Médio", "total": 200},
            ],
        }

    mfc.dashboard_summary = fake_summary  # type: ignore[method-assign]
    response = asyncio.run(interpreter.handle_message("RESUMO", "chat-1"))

    assert response.reply.index("🥇 Maior") < response.reply.index("🥈 Médio")
    assert response.reply.index("🥈 Médio") < response.reply.index("🥉 Pequeno")


def test_default_settings_auto_create_category():
    from app.config import Settings

    assert Settings(_env_file=None).auto_create_category is True


def test_create_category():
    interpreter, mfc, _, _ = make_interpreter(
        intents=[
            {
                "action": "create_category",
                "category": "Gasolina",
                "type": "EXPENSE",
            }
        ]
    )
    response = asyncio.run(
        interpreter.handle_message("Crie a categoria Gasolina (despesa)", "chat-1")
    )

    assert response.action == "create_category"
    assert mfc.created_categories == [("Gasolina", "EXPENSE")]


def test_help_and_unknown():
    interpreter, _, _, _ = make_interpreter(
        intents=[
            {"action": "help"},
            {"action": "unknown", "reply": "Só ajudo com finanças."},
        ]
    )
    help_response = asyncio.run(interpreter.handle_message("/help", "chat-1"))
    unknown_response = asyncio.run(
        interpreter.handle_message("Qual a capital da França?", "chat-1")
    )

    assert "Gastei 50 reais" in help_response.reply
    assert unknown_response.reply == "Só ajudo com finanças."
    assert unknown_response.action == "unknown"
