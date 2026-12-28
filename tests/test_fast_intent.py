from datetime import date

from app.fast_intent import parse_fast_intent


TODAY = date(2026, 12, 28)


def test_fast_summary_defaults_to_current_month():
    intent = parse_fast_intent("RESUMO", TODAY)
    assert intent is not None
    assert intent.action == "summary"
    assert intent.month == 12
    assert intent.year == 2026


def test_fast_summary_month_name_current_year():
    intent = parse_fast_intent("RESUMO DE DEZEMBRO", TODAY)
    assert intent is not None
    assert intent.action == "summary"
    assert intent.month == 12
    assert intent.year == 2026

    intent = parse_fast_intent("resumo de dezembro (ano atual)", TODAY)
    assert intent is not None
    assert intent.month == 12
    assert intent.year == 2026


def test_fast_summary_month_and_explicit_year():
    for text in (
        "RESUMO DEZEMBRO 2027",
        "Resumo Janeiro/2027",
        "resumo de dezembro de 2027",
        "resumo dezembro/2027",
        "resumo 12/2027",
        "resumo do mês de dezembro de 2027",
    ):
        intent = parse_fast_intent(text, TODAY)
        assert intent is not None, text
        assert intent.action == "summary", text
        if text == "Resumo Janeiro/2027":
            assert intent.month == 1, text
        else:
            assert intent.month == 12, text
        assert intent.year == 2027, text


def test_fast_summary_previous_month():
    intent = parse_fast_intent("resumo do mês passado", TODAY)
    assert intent is not None
    assert intent.month == 11
    assert intent.year == 2026

    january = parse_fast_intent("resumo do mês passado", date(2027, 1, 10))
    assert january is not None
    assert january.month == 12
    assert january.year == 2026


def test_fast_expenses_current_month():
    for text in (
        "QUAIS FORAM AS DESPESAS DESSE MES",
        "quais foram as despesas desse mês",
        "quais as despesas do mês",
        "despesas deste mês",
    ):
        intent = parse_fast_intent(text, TODAY)
        assert intent is not None, text
        assert intent.action == "list_transactions", text
        assert intent.type == "EXPENSE", text
        assert intent.month == 12, text
        assert intent.year == 2026, text


def test_fast_expenses_specific_period_and_income():
    intent = parse_fast_intent(
        "quais foram as despesas de janeiro de 2027", TODAY
    )
    assert intent is not None
    assert intent.month == 1
    assert intent.year == 2027
    assert intent.type == "EXPENSE"

    intent = parse_fast_intent("quais foram as receitas desse mês", TODAY)
    assert intent is not None
    assert intent.type == "INCOME"
    assert intent.month == 12
    assert intent.year == 2026

    intent = parse_fast_intent("quais foram as transações de dezembro", TODAY)
    assert intent is not None
    assert intent.type is None
    assert intent.month == 12


def test_fast_parser_rejects_unrecognized_queries():
    for text in (
        "resumo da gasolina",
        "quais foram as despesas de gasolina",
        "quais foram as despesas de 2027",
        "mostra o resumo do cartão caixa",
        "gastei 50 reais de gasolina",
    ):
        assert parse_fast_intent(text, TODAY) is None, text
