from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

import httpx

from app.categories import is_payment_category
from app.formatting import normalize_text
from app.schemas import ParsedIntent


class OllamaError(Exception):
    pass


INTENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": [
                "create_transaction",
                "update_transaction",
                "delete_transaction",
                "list_transactions",
                "summary",
                "create_category",
                "help",
                "unknown",
            ],
        },
        "description": {"type": "string"},
        "search": {"type": "string"},
        "amount": {"type": "number"},
        "date": {"type": "string", "description": "Data no formato YYYY-MM-DD"},
        "type": {"type": "string", "enum": ["INCOME", "EXPENSE"]},
        "category": {"type": "string"},
        "installments": {"type": "integer"},
        "recurring": {"type": "boolean"},
        "occurrences": {"type": "integer"},
        "month": {"type": "integer"},
        "year": {"type": "integer"},
        "transaction_id": {"type": "integer"},
        "scope": {"type": "string", "enum": ["single", "group", "group_forward"]},
        "reply": {"type": "string"},
    },
    "required": ["action"],
}

WEEKDAYS_PT = [
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
]

# "em 3 vezes", "em 10x", "3 parcelas", "12 x"
INSTALLMENT_RE = re.compile(
    r"\b(\d{1,3})\s*(?:x|vezes|parcelas?)\b",
    re.IGNORECASE,
)

# Sinais de recorrência ("todo mês", "mensal", "fixo", "assinatura"...)
RECURRING_RE = re.compile(
    r"\b("
    r"todo\s+m[êe]s|todos\s+os\s+meses|a\s+cada\s+m[êe]s|"
    r"mensal(?:mente)?|mensais|"
    r"fix[oa]|assinatura|recorrente|recorr[êe]ncia|"
    r"toda\s+semana|semanal(?:mente)?|"
    r"anual(?:mente)?|por\s+ano|a\s+cada\s+ano"
    r")\b",
    re.IGNORECASE,
)

# "por 12 meses", "durante 6 meses", "12 ocorrências"
OCCURRENCES_RE = re.compile(
    r"\b(?:por|durante)\s+(\d{1,3})\s+(?:meses|m[êe]s|ocorr[êe]ncias)\b",
    re.IGNORECASE,
)


def normalize_schedule(intent: ParsedIntent, text: str) -> ParsedIntent:
    """Corrige parcelamento/recorrência com base no texto original.

    Modelos pequenos tendem a marcar ``recurring=true`` e ``occurrences=N``
    quando o usuário fala "em N vezes". Aqui o texto do usuário manda:
    parcelamento e recorrência nunca são combinados.
    """
    if intent.action != "create_transaction":
        return intent

    installment_match = INSTALLMENT_RE.search(text)
    explicit_installments = (
        int(installment_match.group(1)) if installment_match else None
    )
    occurrences_match = OCCURRENCES_RE.search(text)
    explicit_occurrences = (
        int(occurrences_match.group(1)) if occurrences_match else None
    )
    has_recurring_signal = bool(
        RECURRING_RE.search(text) or explicit_occurrences is not None
    )

    if explicit_installments is not None and explicit_installments > 1:
        # "em 3 vezes", "em 10x", "3 parcelas" => parcelamento, nunca recorrência.
        intent.installments = explicit_installments
        intent.recurring = False
        intent.occurrences = None
        return intent

    if has_recurring_signal:
        intent.recurring = True
        if intent.installments and intent.installments > 1:
            intent.installments = 1
        if explicit_occurrences is not None:
            intent.occurrences = explicit_occurrences
        elif intent.occurrences is not None and intent.occurrences < 2:
            intent.occurrences = None
        return intent

    # Sem sinal de recorrência no texto: descarta alucinação do modelo.
    intent.recurring = False
    intent.occurrences = None
    if explicit_installments is not None:
        intent.installments = explicit_installments
    return intent


PAYMENT_SUFFIX_RE = re.compile(
    r"\s*[-–—]\s*(?:"
    r"cart[ãa]o(?:\s+(?:de\s+(?:cr[ée]dito|d[ée]bito)))?"
    r"(?:\s+(?:(?:do|da|de|no|na)\s+)?(?:banco\s+)?[\w-]+)?"
    r"|pix|d[ée]bito|cr[ée]dito|dinheiro"
    r")\s*$",
    re.IGNORECASE,
)

PAYMENT_INLINE_RE = re.compile(
    r"\s+(?:no|na|em)\s+(?:"
    r"cart[ãa]o(?:\s+(?:de\s+(?:cr[ée]dito|d[ée]bito)))?"
    r"(?:\s+(?:(?:do|da|de|no|na)\s+)?(?:banco\s+)?[\w-]+)?"
    r"|pix|d[ée]bito|cr[ée]dito|dinheiro"
    r")\b",
    re.IGNORECASE,
)


def clean_description(description: str | None) -> str | None:
    """Remove forma de pagamento/banco da descrição.

    A descrição deve conter apenas o item e, se informado, o local.
    Ex.: "Gasolina no cartão do Inter" -> "Gasolina";
    "Gasolina - Posto Ipiranga no cartão Inter" -> "Gasolina - Posto Ipiranga".
    """
    if not description:
        return description
    original = description.strip()
    cleaned = PAYMENT_SUFFIX_RE.sub("", original)
    cleaned = PAYMENT_INLINE_RE.sub("", cleaned)
    cleaned = re.sub(r"\s*[-–—,;]\s*$", "", cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    return cleaned or original


def build_system_prompt(
    *,
    today: date,
    weekday: str,
    timezone: str,
    categories: list[dict[str, Any]],
) -> str:
    if categories:
        category_lines = "\n".join(
            f"- {item.get('name')} ({item.get('type')})" for item in categories
        )
    else:
        category_lines = "(nenhuma categoria cadastrada)"

    yesterday = today - timedelta(days=1)
    tomorrow = today + timedelta(days=1)
    today_iso = today.isoformat()

    def pick_category(names: list[str], tx_type: str, fallback: str) -> str:
        wanted = {normalize_text(name) for name in names}
        for item in categories:
            if (
                item.get("type") == tx_type
                and normalize_text(item.get("name")) in wanted
            ):
                return str(item["name"])
        return fallback

    payment_expenses = [
        item
        for item in categories
        if item.get("type") == "EXPENSE"
        and is_payment_category(str(item.get("name") or ""))
    ]
    income_categories = [
        item for item in categories if item.get("type") == "INCOME"
    ]

    if payment_expenses:
        cat_card = str(payment_expenses[0].get("name"))
        cat_card_2 = str(
            (payment_expenses[1] if len(payment_expenses) > 1 else payment_expenses[0]).get(
                "name"
            )
        )
        cat_pix = next(
            (
                str(item.get("name"))
                for item in payment_expenses
                if "pix" in normalize_text(item.get("name"))
            ),
            cat_card_2,
        )
        cat_income = next(
            (
                str(item.get("name"))
                for item in income_categories
                if "salario" in normalize_text(item.get("name"))
            ),
            str(income_categories[0].get("name"))
            if income_categories
            else "Salário",
        )
        card_phrase = cat_card.lower()
        card2_phrase = cat_card_2.lower()
        second_phrase = (
            "no cartão do Inter"
            if normalize_text(cat_card_2) == "cartao inter"
            else f"no {card2_phrase}"
        )
        category_context = (
            "- As categorias são definidas pelo usuário e, nesta conta, "
            "representam principalmente a forma de pagamento/conta/cartão "
            '(ex.: "Cartão Caixa", "Cartão Inter", "Pix"). Elas NÃO são o tipo do gasto.\n'
            '- Quando o usuário disser "no cartão caixa", "no Inter", "no Nubank", '
            '"no pix" etc., category DEVE ser a categoria existente correspondente '
            "e o item (gasolina, pão, mercado, almoço) vai em description.\n"
            "- Nunca use o nome do item como categoria quando houver cartão/conta/"
            "forma de pagamento citado."
        )
        examples = f"""Exemplos (responda apenas o JSON):
- "adicionar uma despesa de 50 reais no {card_phrase} referente a gasolina" -> {{"action":"create_transaction","description":"Gasolina","amount":50,"date":"{today_iso}","type":"EXPENSE","category":"{cat_card}"}}
- "Gastei 80 reais de gasolina no posto Shell {second_phrase}" -> {{"action":"create_transaction","description":"Gasolina - Posto Shell","amount":80,"date":"{today_iso}","type":"EXPENSE","category":"{cat_card_2}"}}
- "Gastei 60 reais no mercado no {cat_pix.lower()}" -> {{"action":"create_transaction","description":"Mercado","amount":60,"date":"{today_iso}","type":"EXPENSE","category":"{cat_pix}"}}
- "Paguei 25 reais de remédio na Farmácia {second_phrase}" -> {{"action":"create_transaction","description":"Remédio","amount":25,"date":"{today_iso}","type":"EXPENSE","category":"{cat_card_2}"}}
- "Comprei um tênis de 300 reais em 3 vezes no {card2_phrase}" -> {{"action":"create_transaction","description":"Tênis","amount":300,"date":"{today_iso}","type":"EXPENSE","category":"{cat_card_2}","installments":3}}
- "Comprei uma TV de 1200 em 10x no {card_phrase}" -> {{"action":"create_transaction","description":"TV","amount":1200,"date":"{today_iso}","type":"EXPENSE","category":"{cat_card}","installments":10}}
- "Aluguel 1500 todo mês por 12 meses no {cat_pix.lower()}" -> {{"action":"create_transaction","description":"Aluguel","amount":1500,"date":"{today_iso}","type":"EXPENSE","category":"{cat_pix}","recurring":true,"occurrences":12}}
- "Recebi 3500 de salário" -> {{"action":"create_transaction","description":"Salário","amount":3500,"date":"{today_iso}","type":"INCOME","category":"{cat_income}"}}
"""
    else:
        cat_gasolina = pick_category(
            ["Gasolina", "Combustível", "Combustivel"], "EXPENSE", "Gasolina"
        )
        cat_tenis = pick_category(
            ["Vestuário", "Vestuario", "Lazer"], "EXPENSE", "Vestuário"
        )
        cat_tv = pick_category(
            ["Eletrônicos", "Eletronicos", "Lazer"], "EXPENSE", "Eletrônicos"
        )
        cat_moradia = pick_category(
            ["Moradia", "Casa", "Aluguel"], "EXPENSE", "Moradia"
        )
        cat_mercado = pick_category(
            ["Alimentação", "Alimentacao", "Mercado", "Casa"], "EXPENSE", "Mercado"
        )
        cat_farmacia = pick_category(
            ["Farmácia", "Farmacia", "Saúde", "Saude"], "EXPENSE", "Farmácia"
        )
        cat_salario = pick_category(
            ["Salário", "Salario", "Freelance"], "INCOME", "Salário"
        )
        category_context = (
            "- As categorias são definidas pelo usuário e podem representar temas "
            "ou formas de pagamento. Se o usuário citar uma categoria existente ou "
            "forma de pagamento, use-a; caso contrário, procure a categoria "
            "existente que combine com o item."
        )
        examples = f"""Exemplos (responda apenas o JSON):
- "Gastei 50 reais de gasolina no cartão do Inter" -> {{"action":"create_transaction","description":"Gasolina","amount":50,"date":"{today_iso}","type":"EXPENSE","category":"{cat_gasolina}"}}
- "Gastei 80 reais de gasolina no posto Shell no cartão Inter" -> {{"action":"create_transaction","description":"Gasolina - Posto Shell","amount":80,"date":"{today_iso}","type":"EXPENSE","category":"{cat_gasolina}"}}
- "Gastei 60 reais no mercado no cartão Nubank" -> {{"action":"create_transaction","description":"Mercado","amount":60,"date":"{today_iso}","type":"EXPENSE","category":"{cat_mercado}"}}
- "Paguei 25 reais de remédio na Farmácia no pix" -> {{"action":"create_transaction","description":"Remédio","amount":25,"date":"{today_iso}","type":"EXPENSE","category":"{cat_farmacia}"}}
- "Comprei um tênis de 300 reais em 3 vezes no cartão Inter" -> {{"action":"create_transaction","description":"Tênis","amount":300,"date":"{today_iso}","type":"EXPENSE","category":"{cat_tenis}","installments":3}}
- "Comprei uma TV de 1200 em 10x" -> {{"action":"create_transaction","description":"TV","amount":1200,"date":"{today_iso}","type":"EXPENSE","category":"{cat_tv}","installments":10}}
- "Aluguel 1500 todo mês por 12 meses" -> {{"action":"create_transaction","description":"Aluguel","amount":1500,"date":"{today_iso}","type":"EXPENSE","category":"{cat_moradia}","recurring":true,"occurrences":12}}
- "Recebi 3500 de salário" -> {{"action":"create_transaction","description":"Salário","amount":3500,"date":"{today_iso}","type":"INCOME","category":"{cat_salario}"}}
"""

    return f"""Você é o intérprete de lançamentos financeiros do app MFC (My Finance Control).
Converta a mensagem do usuário em um único objeto JSON conforme o schema fornecido.
Não suponha informações que o usuário não disse: não invente local, forma de pagamento, banco nem categoria.

Contexto:
- Hoje: {today_iso} ({weekday}), fuso horário {timezone}
- Ontem: {yesterday.isoformat()}
- Amanhã: {tomorrow.isoformat()}
- Categorias existentes (nome e tipo):
{category_lines}
{category_context}

Ações possíveis:
- create_transaction: registrar uma despesa ou receita.
  Campos: description, amount, date, type, category, installments, recurring, occurrences.
- update_transaction: alterar uma transação existente.
  Campos: search (trecho da descrição atual) e/ou transaction_id; informe SOMENTE os campos que devem mudar (description = nova descrição, amount, date, type, category).
- delete_transaction: excluir uma transação existente.
  Campos: search e/ou transaction_id; scope = "single" (só ela), "group" (grupo inteiro), "group_forward" (esta e as próximas).
- list_transactions: listar transações.
  Campos opcionais: search, month, year, type.
- summary: resumo financeiro mensal.
  Campos opcionais: month, year.
- create_category: criar categoria. Campos: category (nome), type.
- help: pedido de ajuda.
- unknown: mensagem não relacionada a finanças.

{examples}
Regras:
1. type deve ser "EXPENSE" para gasto, paguei, comprei, despesa, aluguel, conta, boleto, fatura; e "INCOME" para recebi, ganhei, salário, entrada, freelance.
2. Valores monetários em reais: "50 reais" -> 50; "R$ 1.234,56" -> 1234.56; "50 pila" -> 50.
3. PARCELAMENTO: "em 10x", "em 3 vezes", "3 parcelas", "parcelado em 3x" -> installments=N (só o campo installments; NUNCA inclua recurring nem occurrences). Em "comprei uma TV de 1200 em 10x", amount é o valor TOTAL (1200) e installments=10. Em "3 parcelas de 100" -> amount=300, installments=3. Parcelamento só existe para EXPENSE.
4. RECORRÊNCIA: "todo mês", "mensal", "fixo", "assinatura" -> recurring=true e occurrences igual ao número de meses se informado (ex.: "por 12 meses" -> occurrences=12); se não informado, omita occurrences. NUNCA use recurring=true com installments>1.
5. date deve ser YYYY-MM-DD. Se não houver data, use Hoje. Use Ontem/Amanhã do contexto quando o usuário disser "ontem"/"amanhã".
6. category: escolha SEMPRE uma categoria existente da lista com o MESMO type da transação, usando o nome EXATO:
   - Se o usuário citou cartão, conta, pix, dinheiro ou outra forma de pagamento/categoria existente (ex.: "no cartão caixa" -> "Cartão Caixa", "no cartão do Inter" -> "Cartão Inter", "no pix" -> "Pix", "no Nubank" -> "Cartão NuBank"), use essa categoria; o item comprado vai em description.
   - Se citou uma forma de pagamento/categoria que não existe na lista, sugira um nome curto no mesmo padrão (ex.: "Cartão Itaú") para ser criada.
   - Só use o nome do item como categoria se NENHUMA forma de pagamento/categoria foi citada e existir uma categoria existente que combine claramente com o item. NUNCA use o item como categoria quando houver cartão/conta/pix citado. NUNCA invente um id.
7. description: coloque SOMENTE o item/produto/serviço e, apenas se o usuário informou, o estabelecimento/local, mantendo o nome como o usuário disse. Ex.: "gastei 50 reais de gasolina no cartão do Inter" -> "Gasolina" (forma de pagamento/banco NÃO entra); "gastei 80 reais de gasolina no posto Shell no cartão Inter" -> "Gasolina - Posto Shell"; "almoço no restaurante X" -> "Almoço - Restaurante X". NUNCA inclua cartão, banco, pix, débito/crédito, forma de pagamento, valor, parcelas ou verbos ("gastei", "comprei", "paguei"). Se o local não foi informado, não invente.
8. Se faltar informação essencial (valor, tipo, descrição etc.), use reply com uma pergunta curta e objetiva em português.
9. Para update_transaction/delete_transaction: se o usuário citar um ID (ex.: "#12", "transação 12", "número 12"), use transaction_id=12. Caso contrário, nunca invente transaction_id; use search com palavras da descrição e, se houver, date/month/year. Não use description para busca; search é para localizar, description é apenas a nova descrição ao renomear.
10. Se o usuário só quer conversar ou fugir do assunto, use action="unknown" e reply curta.
11. Retorne APENAS o JSON, sem markdown e sem campos não aplicáveis."""


class OllamaClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        timeout: float = 120.0,
        num_ctx: int = 4096,
        num_predict: int = 256,
        keep_alive: str = "5m",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.num_ctx = num_ctx
        self.num_predict = num_predict
        self.keep_alive = keep_alive
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def parse_intent(
        self,
        text: str,
        *,
        today: date,
        weekday: str,
        timezone: str,
        categories: list[dict[str, Any]],
    ) -> ParsedIntent:
        system_prompt = build_system_prompt(
            today=today,
            weekday=weekday,
            timezone=timezone,
            categories=categories,
        )
        payload = {
            "model": self.model,
            "stream": False,
            "format": INTENT_SCHEMA,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": 0.1,
                "num_ctx": self.num_ctx,
                "num_predict": self.num_predict,
            },
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": text},
            ],
        }

        try:
            response = await self._client.post(
                f"{self.base_url}/api/chat",
                json=payload,
                timeout=self.timeout,
            )
        except httpx.TimeoutException as exc:
            raise OllamaError(
                "O modelo do Ollama demorou demais para responder. Tente novamente."
            ) from exc
        except httpx.HTTPError as exc:
            raise OllamaError(
                "Não foi possível conectar ao Ollama. Verifique OLLAMA_BASE_URL."
            ) from exc

        if response.status_code >= 400:
            detail = response.text[:300]
            raise OllamaError(
                f"O Ollama retornou erro {response.status_code}. "
                f"Verifique se o modelo '{self.model}' está baixado. Detalhe: {detail}"
            )

        try:
            data = response.json()
            content = data["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise OllamaError("Resposta inesperada do Ollama.") from exc

        try:
            intent = ParsedIntent.model_validate_json(content)
        except Exception as exc:
            raise OllamaError(
                "O modelo retornou um JSON inválido. Tente reescrever a mensagem."
            ) from exc
        intent = normalize_schedule(intent, text)
        if intent.action in {"create_transaction", "update_transaction"}:
            intent.description = clean_description(intent.description)
        return intent
