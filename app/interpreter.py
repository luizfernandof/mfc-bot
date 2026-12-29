from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable
from zoneinfo import ZoneInfo

from app.categories import (
    categories_use_payment_methods,
    dominant_mentioned_category,
    is_payment_category,
)
from app.config import Settings
from app.fast_intent import parse_fast_intent
from app.formatting import (
    SEPARATOR,
    brl,
    fmt_date,
    format_transaction_card,
    format_transaction_line,
    format_transactions_table,
    normalize_text,
    transaction_amount,
    type_icon,
    type_label,
)
from app.mfc_client import MFCClient, MFCError
from app.ollama_client import OllamaClient, OllamaError
from app.schemas import ChatResponse, ParsedIntent
from app.storage import Storage

HELP_TEXT = (
    "🤖 Posso registrar e consultar suas finanças no MFC. Exemplos:\n"
    "💸 Gastei 50 reais com gasolina no cartão Inter\n"
    "💳 Comprei uma TV de 1200 em 10x no cartão Caixa\n"
    "💰 Recebi 3500 de salário\n"
    "🔁 Aluguel 1500 todo mês por 12 meses\n"
    "📄 Quais foram as despesas desse mês\n"
    "📊 Resumo\n"
    "📊 Resumo de dezembro\n"
    "✏️ Altere a transação #12 para 60 reais\n"
    "🗑️ Exclua a transação #12\n"
    "🏷️ Crie a categoria Gasolina (despesa)"
)

YES_WORDS = {"sim", "s", "confirmar", "confirmo", "pode", "ok", "isso", "yes", "y"}
NO_WORDS = {"nao", "n", "cancelar", "cancela", "no", "deixa", "desistir"}


class Interpreter:
    def __init__(
        self,
        settings: Settings,
        mfc: MFCClient,
        ollama: OllamaClient,
        storage: Storage,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings
        self.mfc = mfc
        self.ollama = ollama
        self.storage = storage
        self._now = now or (lambda: datetime.now(ZoneInfo(settings.timezone)))

    # --- entry point ---------------------------------------------------
    async def handle_message(
        self, text: str, chat_id: str, update_id: int | None = None
    ) -> ChatResponse:
        text = (text or "").strip()
        if not text:
            return ChatResponse(
                reply="Envie uma mensagem de texto com o lançamento.",
                action="unknown",
            )

        try:
            pending = self.storage.get_json(self._pending_key(chat_id))
            if pending:
                pending_response = await self._handle_pending(pending, text, chat_id)
                if pending_response is not None:
                    return pending_response

            today = self._now().date()
            fast_intent = parse_fast_intent(text, today)
            if fast_intent is not None:
                if fast_intent.action == "summary":
                    return await self._summary(fast_intent, today)
                if fast_intent.action == "list_transactions":
                    return await self._list_transactions(fast_intent, today)

            return await self._interpret(text, chat_id)
        except MFCError as exc:
            return ChatResponse(
                reply=f"❌ Erro no MFC: {exc.message}",
                action="error",
                ok=False,
            )
        except OllamaError as exc:
            return ChatResponse(
                reply=f"⚠️ {exc}",
                action="error",
                ok=False,
            )

    # --- pending actions ----------------------------------------------
    @staticmethod
    def _pending_key(chat_id: str) -> str:
        return f"pending:{chat_id}"

    def _set_pending(self, chat_id: str, payload: dict[str, Any]) -> None:
        self.storage.set_json(self._pending_key(chat_id), payload)

    def _clear_pending(self, chat_id: str) -> None:
        self.storage.delete(self._pending_key(chat_id))

    async def _handle_pending(
        self, pending: dict[str, Any], text: str, chat_id: str
    ) -> ChatResponse | None:
        kind = pending.get("kind")
        normalized = normalize_text(text)

        if kind == "confirm":
            if normalized in YES_WORDS:
                self._clear_pending(chat_id)
                return await self._execute_confirmed(pending)
            if normalized in NO_WORDS:
                self._clear_pending(chat_id)
                return ChatResponse(reply="Operação cancelada.", action="cancel")
            return ChatResponse(
                reply=(
                    "Há uma operação aguardando confirmação. "
                    "Responda SIM para confirmar ou NÃO para cancelar."
                ),
                action="pending_confirm",
            )

        if kind == "category_conflict":
            if normalized in YES_WORDS:
                self._clear_pending(chat_id)
                category = await self.mfc.update_category(
                    int(pending["category_id"]),
                    str(pending["category_name"]),
                    str(pending["type"]),
                )
                if not isinstance(category, dict) or not category.get("id"):
                    category = {
                        "id": int(pending["category_id"]),
                        "name": str(pending["category_name"]),
                        "type": pending["type"],
                    }
                return await self._create_with_category(
                    self._pending_payload(pending, category), category
                )
            if normalized in NO_WORDS:
                self._clear_pending(chat_id)
                return ChatResponse(
                    reply="Operação cancelada. Nenhuma categoria foi alterada.",
                    action="cancel",
                )
            return ChatResponse(
                reply=(
                    "Há uma categoria com o tipo diferente aguardando confirmação. "
                    "Responda SIM para alterar o tipo da categoria e lançar, "
                    "ou NÃO para cancelar."
                ),
                action="category_conflict",
            )

        if kind == "choose_category":
            if normalized in NO_WORDS:
                self._clear_pending(chat_id)
                return ChatResponse(reply="Operação cancelada.", action="cancel")

            tx_type = pending.get("type") or "EXPENSE"
            if normalized.startswith("criar"):
                new_name = text.strip()[5:].strip()
                if not new_name:
                    new_name = pending.get("suggested") or pending.get("description") or "Outros"
                new_name = new_name[:80]
                self._clear_pending(chat_id)
                category = await self.mfc.create_category(new_name, tx_type)
                return await self._create_with_category(
                    self._pending_payload(pending, category), category
                )

            categories = await self.mfc.list_categories_options()
            candidates = [
                item for item in categories if item.get("type") == tx_type
            ]
            matches = [
                item
                for item in candidates
                if normalize_text(item.get("name")) == normalized
            ]
            if not matches:
                matches = [
                    item
                    for item in candidates
                    if normalized
                    and (
                        normalized in normalize_text(item.get("name"))
                        or normalize_text(item.get("name")) in normalized
                    )
                ]
            if len(matches) == 1:
                self._clear_pending(chat_id)
                return await self._create_with_category(
                    self._pending_payload(pending, matches[0]), matches[0]
                )

            return ChatResponse(
                reply=self._category_prompt(
                    tx_type, pending.get("suggested"), candidates, invalid=True
                ),
                action="choose_category",
            )

        self._clear_pending(chat_id)
        return None

    async def _execute_confirmed(self, pending: dict[str, Any]) -> ChatResponse:
        action = pending.get("action")
        tx_id = pending.get("transaction_id")

        if action == "delete_transaction":
            scope = pending.get("scope") or "single"
            await self.mfc.delete_transaction(int(tx_id), scope)
            if scope == "group":
                message = "🗑️ Grupo de transações excluído."
            elif scope == "group_forward":
                message = "🗑️ Transação e próximas do grupo excluídas."
            else:
                message = "🗑️ Transação excluída."
            return ChatResponse(reply=message, action="delete_transaction")

        if action == "update_transaction":
            tx = await self.mfc.update_transaction(int(tx_id), pending["payload"])
            reply = (
                "✅ Transação atualizada!\n"
                f"{SEPARATOR}\n"
                f"{format_transaction_line(tx)}"
            )
            return ChatResponse(reply=reply, action="update_transaction")

        return ChatResponse(
            reply="Não consegui executar a ação pendente.",
            action="error",
            ok=False,
        )

    # --- LLM interpretation -------------------------------------------
    async def _interpret(self, text: str, chat_id: str) -> ChatResponse:
        now = self._now()
        today = now.date()
        weekday_pt = [
            "segunda-feira",
            "terça-feira",
            "quarta-feira",
            "quinta-feira",
            "sexta-feira",
            "sábado",
            "domingo",
        ][today.weekday()]

        categories = await self.mfc.list_categories_options()
        intent = await self.ollama.parse_intent(
            text,
            today=today,
            weekday=weekday_pt,
            timezone=self.settings.timezone,
            categories=categories,
        )
        intent = self._apply_mentioned_category(intent, text, categories)

        action = intent.action
        if action == "create_transaction":
            return await self._create_transaction(intent, chat_id, categories, today)
        if action == "update_transaction":
            return await self._update_transaction(intent, chat_id, categories, today)
        if action == "delete_transaction":
            return await self._delete_transaction(intent, chat_id, today)
        if action == "list_transactions":
            return await self._list_transactions(intent, today)
        if action == "summary":
            return await self._summary(intent, today)
        if action == "create_category":
            return await self._create_category(intent)
        if action == "help":
            return ChatResponse(reply=HELP_TEXT, action="help")

        reply = intent.reply or HELP_TEXT
        return ChatResponse(reply=reply, action="unknown")

    @staticmethod
    def _apply_mentioned_category(
        intent: ParsedIntent,
        text: str,
        categories: list[dict[str, Any]],
    ) -> ParsedIntent:
        """Prioriza a categoria de pagamento/categoria citada pelo usuário.

        Modelos pequenos às vezes escolhem o item ("Gasolina") como categoria
        mesmo quando o usuário disse "no cartão caixa". O texto do usuário
        manda: se ele citou uma categoria existente (ex.: "Cartão Caixa",
        "Pix", "Cartão Inter"), ela prevalece.
        """
        if intent.action != "create_transaction":
            return intent
        mention = dominant_mentioned_category(text, categories, intent.type)
        if mention is None:
            return intent
        if intent.type is None:
            intent.type = mention.get("type")
        intent.category = str(mention.get("name"))
        return intent

    # --- create --------------------------------------------------------
    async def _create_transaction(
        self,
        intent: ParsedIntent,
        chat_id: str,
        categories: list[dict[str, Any]],
        today: date,
    ) -> ChatResponse:
        if intent.amount is None:
            return ChatResponse(
                reply=intent.reply
                or "Qual foi o valor? Ex.: 'Gastei 50 reais com gasolina'.",
                action="clarify",
            )

        amount = self._normalize_amount(intent.amount)
        if amount is None or amount <= 0:
            return ChatResponse(
                reply=intent.reply or "O valor precisa ser maior que zero.",
                action="clarify",
            )

        tx_type = intent.type
        if tx_type is None:
            inferred = self._infer_type_from_category(categories, intent.category)
            if inferred:
                tx_type = inferred
        if tx_type is None:
            return ChatResponse(
                reply=intent.reply or "Isso foi uma despesa ou uma receita?",
                action="clarify",
            )

        description = (
            intent.description
            or intent.category
            or ("Receita" if tx_type == "INCOME" else "Despesa")
        )[:200]

        tx_date = intent.date or today
        installments = intent.installments or 1
        occurrences = intent.occurrences
        recurring = bool(intent.recurring) or (occurrences is not None)

        if installments < 1 or installments > 120:
            return ChatResponse(
                reply="O parcelamento deve ter entre 1 e 120 parcelas.",
                action="clarify",
            )
        if installments > 1 and tx_type != "EXPENSE":
            return ChatResponse(
                reply="Somente despesas podem ser parceladas.",
                action="clarify",
            )
        if recurring and installments > 1:
            return ChatResponse(
                reply="Uma transação não pode ser parcelada e recorrente ao mesmo tempo.",
                action="clarify",
            )
        if recurring and occurrences is None:
            return ChatResponse(
                reply=(
                    "Entendi que é recorrente, mas por quantas ocorrências? "
                    "Ex.: 'todo mês por 12 meses'."
                ),
                action="clarify",
            )
        if recurring and (occurrences is not None and (occurrences < 2 or occurrences > 120)):
            return ChatResponse(
                reply="A recorrência deve ter entre 2 e 120 ocorrências.",
                action="clarify",
            )
        if not recurring:
            occurrences = None

        category = self._resolve_category(
            categories, intent.category, tx_type, description
        )
        if category is None:
            conflict = self._find_category_conflict(
                categories, intent.category, tx_type, description
            )
            if conflict is not None:
                self._set_pending(
                    chat_id,
                    {
                        "kind": "category_conflict",
                        "description": description,
                        "amount": str(amount),
                        "date": tx_date.isoformat(),
                        "type": tx_type,
                        "installments": installments if installments > 1 else 1,
                        "recurring": recurring,
                        "occurrences": occurrences,
                        "category_id": int(conflict["id"]),
                        "category_name": str(conflict["name"]),
                        "suggested": intent.category,
                    },
                )
                current_type = conflict.get("type")
                return ChatResponse(
                    reply=(
                        f"⚠️ A categoria '{conflict.get('name')}' já existe no MFC, "
                        f"mas está cadastrada como {type_label(current_type)}.\n"
                        f"Para lançar esta {type_label(tx_type)} usando essa "
                        f"categoria, preciso alterar o tipo dela para "
                        f"{type_label(tx_type)}.\n"
                        "Responda SIM para alterar o tipo da categoria e lançar, "
                        "ou NÃO para cancelar."
                    ),
                    action="category_conflict",
                )
            if self.settings.auto_create_category:
                name = (intent.category or "").strip()
                if not name:
                    name = (description or "").split(" - ")[0].strip()
                name = name.strip(" .,;:-")[:80] or "Outros"
                # Em contas cujas categorias são cartões/contas/pix, não criar
                # categoria a partir do item (ex.: "Gasolina"): pedir ao usuário
                # que escolha uma categoria existente ou mande criar explicitamente.
                if is_payment_category(name) or not categories_use_payment_methods(
                    categories
                ):
                    category = await self.mfc.create_category(name, tx_type)
            if category is None:
                pending = {
                    "kind": "choose_category",
                    "description": description,
                    "amount": str(amount),
                    "date": tx_date.isoformat(),
                    "type": tx_type,
                    "installments": installments if installments > 1 else 1,
                    "recurring": recurring,
                    "occurrences": occurrences,
                    "suggested": intent.category,
                }
                self._set_pending(chat_id, pending)
                candidates = [
                    item for item in categories if item.get("type") == tx_type
                ]
                return ChatResponse(
                    reply=self._category_prompt(
                        tx_type, intent.category, candidates
                    ),
                    action="choose_category",
                )

        payload = {
            "description": description,
            "amount": float(amount),
            "date": tx_date.isoformat(),
            "categoryId": int(category["id"]),
            "type": tx_type,
            "installments": installments if installments > 1 else 1,
            "recurring": recurring,
            "occurrences": occurrences if recurring else None,
        }
        return await self._create_with_category(payload, category)

    async def _create_with_category(
        self, payload: dict[str, Any], category: dict[str, Any]
    ) -> ChatResponse:
        tx = await self.mfc.create_transaction(payload)
        tx_type = payload["type"]
        label = "Despesa" if tx_type == "EXPENSE" else "Receita"
        icon = type_icon(tx_type)
        installments = payload.get("installments") or 1
        recurring = payload.get("recurring")
        occurrences = payload.get("occurrences")
        category_name = tx.get("categoryName") or category.get("name") or "-"
        description = tx.get("description") or payload.get("description") or "-"

        if installments > 1:
            header = f"✅ {label} parcelada inserida #{tx.get('id')}"
            details = (
                f"📝 Descrição: {description}\n"
                f"🏷️ Categoria: {category_name}\n"
                f"{icon} Total: {brl(payload['amount'])}\n"
                f"💳 Parcelas: {installments}x "
                f"(1ª de {brl(tx.get('amount'))})\n"
                f"📅 1ª parcela: {fmt_date(tx.get('date'))}"
            )
        elif recurring:
            header = f"✅ {label} recorrente inserida #{tx.get('id')}"
            details = (
                f"📝 Descrição: {description}\n"
                f"🏷️ Categoria: {category_name}\n"
                f"{icon} Valor: {brl(payload['amount'])}\n"
                f"🔁 Ocorrências: {occurrences}\n"
                f"📅 Início: {fmt_date(tx.get('date'))}"
            )
        else:
            header = f"✅ {label} inserida #{tx.get('id')}"
            details = (
                f"📝 Descrição: {description}\n"
                f"🏷️ Categoria: {category_name}\n"
                f"{icon} Valor: {brl(tx.get('amount'))}\n"
                f"📅 Data: {fmt_date(tx.get('date'))}"
            )
        reply = f"{header}\n{SEPARATOR}\n{details}"
        return ChatResponse(reply=reply, action="create_transaction")

    def _category_prompt(
        self,
        tx_type: str,
        suggested: str | None,
        candidates: list[dict[str, Any]],
        *,
        invalid: bool = False,
    ) -> str:
        kind = "despesa" if tx_type == "EXPENSE" else "receita"
        names = [str(item.get("name")) for item in candidates]
        if names:
            shown_items = names[:25]
            options_text = f"🏷️ Categorias de {kind} disponíveis:\n" + "\n".join(
                f"• {name}" for name in shown_items
            )
            if len(names) > 25:
                options_text += "\n• ..."
        else:
            options_text = f"🏷️ Não há categorias de {kind} cadastradas."

        if invalid:
            header = "⚠️ Não encontrei essa categoria."
        elif suggested:
            header = f"⚠️ Não encontrei a categoria '{suggested}'."
        else:
            header = "⚠️ Não consegui identificar a categoria."

        return (
            f"{header}\n{options_text}\n\n"
            "✍️ Responda com o nome de uma categoria existente ou "
            "'criar <nome>' para criar uma nova (ou 'cancelar')."
        )

    # --- update / delete ----------------------------------------------
    async def _update_transaction(
        self,
        intent: ParsedIntent,
        chat_id: str,
        categories: list[dict[str, Any]],
        today: date,
    ) -> ChatResponse:
        found = await self._locate_transaction(intent, today)
        if isinstance(found, ChatResponse):
            return found
        tx = found

        existing_type = tx.get("type") or "EXPENSE"
        new_type = intent.type or existing_type

        category = self._find_category_by_name(
            categories, tx.get("categoryName"), existing_type
        )
        if intent.category:
            category = self._resolve_category(
                categories, intent.category, new_type, tx.get("description") or ""
            )
            if category is None:
                conflict = self._find_category_conflict(
                    categories,
                    intent.category,
                    new_type,
                    tx.get("description") or "",
                )
                if conflict is not None:
                    return ChatResponse(
                        reply=(
                            f"A categoria '{conflict.get('name')}' já existe no MFC, "
                            f"mas está cadastrada como "
                            f"{type_label(conflict.get('type'))} e a transação é "
                            f"{type_label(new_type)}. Altere o tipo da categoria "
                            "no MFC ou escolha outra categoria."
                        ),
                        action="clarify",
                    )
                candidates = [
                    item for item in categories if item.get("type") == new_type
                ]
                return ChatResponse(
                    reply=self._category_prompt(
                        new_type, intent.category, candidates
                    ),
                    action="clarify",
                )
        elif new_type != existing_type:
            category = self._find_category_by_name(
                categories, tx.get("categoryName"), new_type
            )
            if category is None:
                conflict = self._find_category_conflict(
                    categories,
                    tx.get("categoryName"),
                    new_type,
                    tx.get("description") or "",
                )
                if conflict is not None:
                    return ChatResponse(
                        reply=(
                            f"Ao mudar o tipo da transação, a categoria "
                            f"'{conflict.get('name')}' já existe como "
                            f"{type_label(conflict.get('type'))}. Altere o tipo "
                            "dela no MFC ou escolha outra categoria."
                        ),
                        action="clarify",
                    )
                candidates = [
                    item for item in categories if item.get("type") == new_type
                ]
                return ChatResponse(
                    reply=(
                        "Ao mudar o tipo da transação preciso de uma categoria "
                        f"de {type_label(new_type)}.\n"
                        + self._category_prompt(new_type, None, candidates)
                    ),
                    action="clarify",
                )

        if category is None:
            return ChatResponse(
                reply=(
                    f"Não encontrei a categoria atual "
                    f"'{tx.get('categoryName')}' no MFC."
                ),
                action="error",
                ok=False,
            )

        new_amount = intent.amount if intent.amount is not None else tx.get("amount")
        normalized_amount = self._normalize_amount(new_amount)
        if normalized_amount is None or normalized_amount <= 0:
            return ChatResponse(
                reply="O valor precisa ser maior que zero.",
                action="clarify",
            )

        new_description = (intent.description or tx.get("description") or "")[:200]
        new_date = intent.date or date.fromisoformat(str(tx.get("date"))[:10])

        payload = {
            "description": new_description,
            "amount": float(normalized_amount),
            "date": new_date.isoformat(),
            "categoryId": int(category["id"]),
            "type": new_type,
            "installments": 1,
            "recurring": False,
            "occurrences": None,
        }

        after_tx = {
            "id": tx.get("id"),
            "date": new_date,
            "description": new_description,
            "amount": normalized_amount,
            "categoryName": category.get("name"),
            "type": new_type,
        }
        preview = (
            f"✏️ Confirma a alteração da transação #{tx.get('id')}?\n"
            f"{SEPARATOR}\n"
            f"🔴 Antes:\n{format_transaction_line(tx)}\n\n"
            f"🟢 Depois:\n{format_transaction_line(after_tx)}\n\n"
            "✅ Responda SIM para confirmar ou ❌ NÃO para cancelar."
        )
        self._set_pending(
            chat_id,
            {
                "kind": "confirm",
                "action": "update_transaction",
                "transaction_id": tx.get("id"),
                "payload": payload,
            },
        )
        return ChatResponse(reply=preview, action="pending_confirm")

    async def _delete_transaction(
        self, intent: ParsedIntent, chat_id: str, today: date
    ) -> ChatResponse:
        found = await self._locate_transaction(intent, today)
        if isinstance(found, ChatResponse):
            return found
        tx = found

        scope = intent.scope or "single"
        if scope == "group":
            what = "TODO o grupo (todas as parcelas/ocorrências)"
        elif scope == "group_forward":
            what = "esta transação e as próximas do grupo"
        else:
            what = "esta transação"

        preview = (
            f"🗑️ Confirma a exclusão de {what}?\n"
            f"{SEPARATOR}\n"
            f"{format_transaction_line(tx)}\n\n"
            "✅ Responda SIM para confirmar ou ❌ NÃO para cancelar."
        )
        self._set_pending(
            chat_id,
            {
                "kind": "confirm",
                "action": "delete_transaction",
                "transaction_id": tx.get("id"),
                "scope": scope,
            },
        )
        return ChatResponse(reply=preview, action="pending_confirm")

    async def _locate_transaction(
        self, intent: ParsedIntent, today: date
    ) -> dict[str, Any] | ChatResponse:
        if intent.transaction_id is not None:
            try:
                return await self.mfc.get_transaction(intent.transaction_id)
            except MFCError as exc:
                if exc.status_code == 404:
                    return ChatResponse(
                        reply=f"🔍 Transação #{intent.transaction_id} não encontrada.",
                        action="not_found",
                        ok=False,
                    )
                raise

        search = intent.search or intent.description
        # Modelos pequenos às vezes devolvem o ID numérico em "search"
        # (ex.: "Exclua a transação #41" -> search="41"). Tenta o ID primeiro.
        if search:
            digits = search.strip().lstrip("#").strip()
            if digits.isdigit():
                try:
                    return await self.mfc.get_transaction(int(digits))
                except MFCError as exc:
                    if exc.status_code != 404:
                        raise
        params: dict[str, Any] = {"size": 20, "sort": "date,desc"}
        if search:
            params["search"] = search
        if intent.date:
            params["startDate"] = intent.date.isoformat()
            params["endDate"] = intent.date.isoformat()
        elif intent.month and intent.year:
            params["month"] = intent.month
            params["year"] = intent.year
        elif intent.month:
            params["month"] = intent.month
            params["year"] = today.year
        elif intent.year:
            params["startDate"] = f"{intent.year}-01-01"
            params["endDate"] = f"{intent.year}-12-31"
        if intent.type:
            params["type"] = intent.type

        page = await self.mfc.list_transactions(**params)
        content = page.get("content") or []
        total = int(page.get("totalElements") or len(content))

        if total == 0:
            return ChatResponse(
                reply=(
                    "🔍 Não encontrei nenhuma transação com esses dados. "
                    "Informe o ID (#) ou mais detalhes."
                ),
                action="not_found",
                ok=False,
            )
        if total > 1:
            lines = [format_transaction_card(tx) for tx in content[:5]]
            extra = (
                f"\n\n📌 ... e mais {total - len(lines)}."
                if total > len(lines)
                else ""
            )
            return ChatResponse(
                reply=(
                    "⚠️ Encontrei mais de uma transação. Informe o ID (#) ou "
                    "detalhe melhor:\n"
                    f"{SEPARATOR}\n"
                    + "\n\n".join(lines)
                    + extra
                ),
                action="ambiguous",
                ok=False,
            )
        return content[0]

    # --- list / summary / category ------------------------------------
    async def _list_transactions(
        self, intent: ParsedIntent, today: date
    ) -> ChatResponse:
        page_size = max(1, int(self.settings.max_list_results))
        params: dict[str, Any] = {
            "size": page_size,
            "sort": "date,desc",
        }
        if intent.search:
            params["search"] = intent.search
        if intent.type:
            params["type"] = intent.type

        month, year = intent.month, intent.year
        if month and not year:
            year = today.year
        if month and year:
            params["month"] = month
            params["year"] = year
        elif year:
            params["startDate"] = f"{year}-01-01"
            params["endDate"] = f"{year}-12-31"

        content: list[dict[str, Any]] = []
        total = 0
        page_number = 0
        # Percorre todas as páginas da API para não cortar a lista no tamanho
        # de uma página (ex.: 22 despesas em dezembro com páginas de 10).
        while page_number < 100:
            page = await self.mfc.list_transactions(**params, page=page_number)
            chunk = page.get("content") or []
            content.extend(chunk)
            total = int(page.get("totalElements") or len(content))
            page_info = page.get("page") or {}
            total_pages = page_info.get("totalPages")
            if total_pages is not None:
                if not chunk or page_number + 1 >= int(total_pages):
                    break
            elif not chunk or len(content) >= total:
                break
            page_number += 1

        if not content:
            return ChatResponse(
                reply="🔍 Nenhuma transação encontrada para esse período/filtro.",
                action="list_transactions",
            )

        if intent.type == "EXPENSE":
            title = "💸 Despesas"
        elif intent.type == "INCOME":
            title = "💰 Receitas"
        else:
            title = "📄 Transações"
        month, year = intent.month, intent.year
        if month and not year:
            year = today.year
        if month and year:
            title += f" — {month:02d}/{year}"
        elif year:
            title += f" — {year}"

        qty_label = "transação encontrada" if total == 1 else "transações encontradas"
        table = format_transactions_table(content)
        footer = ""
        if total > len(content):
            footer = f"\n📌 Mostrando {len(content)} de {total}."

        if intent.type == "EXPENSE":
            total_amount = sum(
                (transaction_amount(tx) for tx in content), Decimal("0")
            )
            totalizer = (
                f"{SEPARATOR}\n"
                f"<b>💸 TOTAL DE DESPESAS ({len(content)}): "
                f"{brl(total_amount)}</b>"
            )
        elif intent.type == "INCOME":
            total_amount = sum(
                (transaction_amount(tx) for tx in content), Decimal("0")
            )
            totalizer = (
                f"{SEPARATOR}\n"
                f"<b>💰 TOTAL DE RECEITAS ({len(content)}): "
                f"{brl(total_amount)}</b>"
            )
        else:
            income = sum(
                (
                    transaction_amount(tx)
                    for tx in content
                    if tx.get("type") == "INCOME"
                ),
                Decimal("0"),
            )
            expense = sum(
                (
                    transaction_amount(tx)
                    for tx in content
                    if tx.get("type") != "INCOME"
                ),
                Decimal("0"),
            )
            totalizer = (
                f"{SEPARATOR}\n"
                f"<b>💰 Receitas: {brl(income)}\n"
                f"💸 Despesas: {brl(expense)}\n"
                f"⚖️ Saldo: {brl(income - expense)}</b>"
            )

        reply = (
            f"{title}\n{SEPARATOR}\n🔎 {total} {qty_label}\n\n"
            f"<pre>{table}</pre>\n{totalizer}{footer}"
        )
        return ChatResponse(reply=reply, action="list_transactions")

    async def _summary(self, intent: ParsedIntent, today: date) -> ChatResponse:
        month = intent.month or today.month
        year = intent.year or today.year
        data = await self.mfc.dashboard_summary(month, year)
        lines = [
            f"📊 Resumo {month:02d}/{year}",
            SEPARATOR,
            f"💰 Entradas: {brl(data.get('totalIncome'))}",
            f"💸 Saídas: {brl(data.get('totalExpense'))}",
            f"⚖️ Saldo: {brl(data.get('balance'))}",
        ]
        categories = data.get("expenseByCategory") or []
        if categories:
            def category_total(item: dict[str, Any]) -> Decimal:
                try:
                    return Decimal(str(item.get("total") or 0))
                except (InvalidOperation, ValueError):
                    return Decimal("0")

            ranked = sorted(categories, key=category_total, reverse=True)
            lines.append("")
            lines.append("🏷️ Maiores gastos:")
            medals = ["🥇", "🥈", "🥉"]
            for index, item in enumerate(ranked[:5]):
                icon = medals[index] if index < len(medals) else "•"
                lines.append(
                    f"{icon} {item.get('category') or item.get('categoryName')}: "
                    f"{brl(item.get('total'))}"
                )
        return ChatResponse(reply="\n".join(lines), action="summary")

    async def _create_category(self, intent: ParsedIntent) -> ChatResponse:
        name = (intent.category or intent.description or "").strip()[:80]
        if not name:
            return ChatResponse(
                reply="Qual o nome da nova categoria? Ex.: 'Crie a categoria Gasolina (despesa)'.",
                action="clarify",
            )
        tx_type = intent.type or "EXPENSE"
        category = await self.mfc.create_category(name, tx_type)
        return ChatResponse(
            reply=(
                "✅ Categoria criada!\n"
                f"{SEPARATOR}\n"
                f"🏷️ Nome: {category.get('name')}\n"
                f"🔖 Tipo: {type_label(category.get('type') or tx_type)}"
            ),
            action="create_category",
        )

    # --- helpers -------------------------------------------------------
    @staticmethod
    def _pending_payload(
        pending: dict[str, Any], category: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "description": pending.get("description") or "Despesa",
            "amount": float(pending.get("amount") or 0),
            "date": pending.get("date"),
            "categoryId": int(category["id"]),
            "type": pending.get("type") or "EXPENSE",
            "installments": pending.get("installments") or 1,
            "recurring": bool(pending.get("recurring")),
            "occurrences": pending.get("occurrences"),
        }

    @staticmethod
    def _normalize_amount(value: Any) -> Decimal | None:
        if value is None:
            return None
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
        if not amount.is_finite():
            return None
        amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if abs(amount) >= Decimal("10000000000000"):
            return None
        return amount

    @staticmethod
    def _find_category_by_name(
        categories: list[dict[str, Any]], name: str | None, tx_type: str
    ) -> dict[str, Any] | None:
        target = normalize_text(name)
        if not target:
            return None
        for item in categories:
            if item.get("type") != tx_type:
                continue
            if normalize_text(item.get("name")) == target:
                return item
        return None

    def _infer_type_from_category(
        self, categories: list[dict[str, Any]], hint: str | None
    ) -> str | None:
        target = normalize_text(hint)
        if not target:
            return None
        matches = [
            item
            for item in categories
            if normalize_text(item.get("name")) == target
        ]
        if len(matches) == 1:
            return matches[0].get("type")
        return None

    @staticmethod
    def _resolve_category(
        categories: list[dict[str, Any]],
        hint: str | None,
        tx_type: str,
        description: str,
    ) -> dict[str, Any] | None:
        # Nome exato tem prioridade: se existir com o mesmo tipo, usa;
        # se existir apenas com outro tipo, o chamador trata o conflito
        # em vez de criar uma categoria duplicada.
        normalized_hint = normalize_text(hint)
        if normalized_hint:
            exact = [
                item
                for item in categories
                if normalize_text(item.get("name")) == normalized_hint
            ]
            if exact:
                return next(
                    (item for item in exact if item.get("type") == tx_type),
                    None,
                )

        candidates = [
            item for item in categories if item.get("type") == tx_type
        ]

        if normalized_hint:
            for item in candidates:
                name = normalize_text(item.get("name"))
                if len(name) >= 3 and (
                    name in normalized_hint or normalized_hint in name
                ):
                    return item

        normalized_description = normalize_text(description)
        if normalized_description:
            matches = [
                item
                for item in candidates
                if len(normalize_text(item.get("name"))) >= 3
                and normalize_text(item.get("name")) in normalized_description
            ]
            if matches:
                return max(
                    matches, key=lambda item: len(normalize_text(item.get("name")))
                )
        return None

    @staticmethod
    def _find_category_conflict(
        categories: list[dict[str, Any]],
        hint: str | None,
        tx_type: str,
        description: str,
    ) -> dict[str, Any] | None:
        """Categoria existente com o mesmo nome, porém de outro tipo."""
        others = [
            item for item in categories if item.get("type") != tx_type
        ]
        normalized_hint = normalize_text(hint)
        if normalized_hint:
            exact = [
                item
                for item in others
                if normalize_text(item.get("name")) == normalized_hint
            ]
            if exact:
                return exact[0]
            fuzzy = [
                item
                for item in others
                if len(normalize_text(item.get("name"))) >= 3
                and (
                    normalize_text(item.get("name")) in normalized_hint
                    or normalized_hint in normalize_text(item.get("name"))
                )
            ]
            if fuzzy:
                return max(
                    fuzzy, key=lambda item: len(normalize_text(item.get("name")))
                )

        normalized_description = normalize_text(description)
        if normalized_description:
            matches = [
                item
                for item in others
                if len(normalize_text(item.get("name"))) >= 3
                and normalize_text(item.get("name")) in normalized_description
            ]
            if matches:
                return max(
                    matches, key=lambda item: len(normalize_text(item.get("name")))
                )
        return None
