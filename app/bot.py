from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.interpreter import HELP_TEXT

logger = logging.getLogger("mfc_bot.telegram")

MAX_MESSAGE_LENGTH = 4000


class TelegramBot:
    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self.token = settings.telegram_bot_token
        self.allowed_chat_ids = settings.allowed_chat_ids
        self.base_url = f"https://api.telegram.org/bot{self.token}"
        self.api_url = settings.bot_api_url.rstrip("/")
        self.offset = self._load_offset()
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=max(settings.bot_poll_timeout + 15, 30)
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # --- offset persistence -------------------------------------------
    def _load_offset(self) -> int:
        path = self.settings.bot_offset_file
        try:
            return int(Path(path).read_text(encoding="utf-8").strip() or "0")
        except (OSError, ValueError):
            return 0

    def _save_offset(self) -> None:
        path = self.settings.bot_offset_file
        try:
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
            tmp = f"{path}.tmp"
            Path(tmp).write_text(str(self.offset), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            logger.warning("Não foi possível salvar o offset do Telegram: %s", exc)

    # --- Telegram HTTP API --------------------------------------------
    async def call(self, method: str, **params: Any) -> dict[str, Any]:
        response = await self._client.post(
            f"{self.base_url}/{method}",
            json=params,
        )
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400 or not data.get("ok"):
            description = data.get("description") or f"HTTP {response.status_code}"
            raise RuntimeError(f"Telegram {method} falhou: {description}")
        return data

    @staticmethod
    def _parse_mode(text: str) -> str | None:
        return "HTML" if "<pre>" in text or "<b>" in text else None

    @classmethod
    def _split_message(cls, text: str) -> list[str]:
        text = text or ""
        if len(text) <= MAX_MESSAGE_LENGTH:
            return [text]
        if "<pre>" not in text:
            return [
                text[i : i + MAX_MESSAGE_LENGTH]
                for i in range(0, max(len(text), 1), MAX_MESSAGE_LENGTH)
            ]

        chunks: list[str] = []
        current = ""
        inside_pre = False
        for line in text.splitlines(keepends=True):
            closing = "</pre>" if inside_pre else ""
            if len(current) + len(line) + len(closing) > MAX_MESSAGE_LENGTH:
                chunks.append(current + closing)
                current = ("<pre>" if inside_pre else "") + line
            else:
                current += line
            if "<pre>" in line:
                inside_pre = True
            if "</pre>" in line:
                inside_pre = False
        if current or not chunks:
            chunks.append(current)
        return chunks

    async def send_message(self, chat_id: int | str, text: str) -> int | None:
        first_message_id: int | None = None
        for chunk in self._split_message(text):
            params: dict[str, Any] = {
                "chat_id": chat_id,
                "text": chunk,
                "disable_web_page_preview": True,
            }
            parse_mode = self._parse_mode(chunk)
            if parse_mode:
                params["parse_mode"] = parse_mode
            try:
                data = await self.call("sendMessage", **params)
            except Exception as exc:
                logger.warning("Falha ao enviar mensagem para %s: %s", chat_id, exc)
                continue
            if first_message_id is None:
                result = data.get("result")
                if isinstance(result, dict):
                    message_id = result.get("message_id")
                    if isinstance(message_id, int):
                        first_message_id = message_id
        return first_message_id

    async def edit_message(
        self, chat_id: int | str, message_id: int, text: str
    ) -> bool:
        params: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        parse_mode = self._parse_mode(text)
        if parse_mode:
            params["parse_mode"] = parse_mode
        try:
            await self.call("editMessageText", **params)
            return True
        except Exception as exc:
            logger.warning(
                "Falha ao editar mensagem %s em %s: %s", message_id, chat_id, exc
            )
            return False

    async def deliver_reply(
        self, chat_id: int | str, status_message_id: int | None, reply: str
    ) -> None:
        chunks = self._split_message(reply)
        start = 0
        if status_message_id is not None:
            if await self.edit_message(chat_id, status_message_id, chunks[0]):
                start = 1
        for chunk in chunks[start:]:
            await self.send_message(chat_id, chunk)

    async def _typing(self, chat_id: int | str) -> None:
        try:
            await self.call("sendChatAction", chat_id=chat_id, action="typing")
        except Exception:
            pass

    # --- API intermediary ---------------------------------------------
    async def ask_api(
        self, text: str, chat_id: str, update_id: int
    ) -> str:
        headers: dict[str, str] = {}
        if self.settings.bot_api_key:
            headers["X-API-Key"] = self.settings.bot_api_key
        timeout = max(self.settings.ollama_timeout + 30, 60)
        try:
            response = await self._client.post(
                f"{self.api_url}/api/v1/chat",
                json={"text": text, "chat_id": chat_id, "update_id": update_id},
                headers=headers,
                timeout=timeout,
            )
        except httpx.HTTPError:
            return (
                "⚠️ Não consegui falar com a API intermediária. "
                "Verifique se o serviço mfc-api está rodando."
            )

        if response.status_code >= 400:
            logger.warning("API respondeu HTTP %s", response.status_code)
            return "⚠️ A API intermediária retornou um erro. Tente novamente."

        try:
            data = response.json()
        except ValueError:
            return "⚠️ Resposta inválida da API intermediária."
        reply = data.get("reply")
        if not isinstance(reply, str) or not reply.strip():
            return "⚠️ A API não retornou uma resposta."
        return reply

    # --- update handling ----------------------------------------------
    async def handle_update(self, update: dict[str, Any]) -> None:
        message = update.get("message")
        if not isinstance(message, dict):
            return

        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if chat_id is None:
            return
        chat_id_str = str(chat_id)

        if chat_id_str not in self.allowed_chat_ids:
            logger.warning("Mensagem ignorada de chat não autorizado %s", chat_id_str)
            await self.send_message(
                chat_id,
                "⛔ Chat não autorizado.\n"
                f"Seu chat_id é: {chat_id_str}\n"
                "Adicione-o em TELEGRAM_ALLOWED_CHAT_IDS no .env e reinicie o bot.",
            )
            return

        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            await self.send_message(chat_id, "Só entendo mensagens de texto.")
            return

        text = text.strip()
        command = text.split()[0].split("@")[0].lower()
        if command in {"/start", "/help"}:
            await self.send_message(chat_id, HELP_TEXT)
            return
        if command == "/id":
            await self.send_message(chat_id, f"Seu chat_id é: {chat_id_str}")
            return
        if command == "/ping":
            await self.send_message(chat_id, "pong")
            return

        await self._typing(chat_id)
        update_id = int(update.get("update_id") or 0)
        status_message_id = await self.send_message(
            chat_id, "⏳ Processando, aguarde..."
        )
        try:
            reply = await self.ask_api(text, chat_id_str, update_id)
        except Exception:
            logger.exception("Erro inesperado ao consultar a API")
            reply = "⚠️ Erro inesperado ao processar sua mensagem. Tente novamente."
        await self.deliver_reply(chat_id, status_message_id, reply)

    async def get_updates(self) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "timeout": self.settings.bot_poll_timeout,
            "allowed_updates": json.dumps(["message"]),
        }
        if self.offset:
            params["offset"] = self.offset
        data = await self.call("getUpdates", **params)
        result = data.get("result")
        return result if isinstance(result, list) else []

    async def run(self) -> None:
        if not self.token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN não configurado.")
        if not self.allowed_chat_ids:
            raise RuntimeError(
                "TELEGRAM_ALLOWED_CHAT_IDS não configurado. "
                "Informe ao menos um chat_id autorizado."
            )

        logger.info(
            "Bot iniciado (chats autorizados: %d)", len(self.allowed_chat_ids)
        )
        try:
            me = await self.call("getMe")
            username = (me.get("result") or {}).get("username")
            if username:
                logger.info("Conectado ao Telegram como @%s", username)
        except Exception as exc:
            raise RuntimeError(f"Falha ao autenticar no Telegram: {exc}") from exc
        while True:
            try:
                updates = await self.get_updates()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Erro no getUpdates: %s", exc)
                await asyncio.sleep(5)
                continue

            for update in updates:
                try:
                    await self.handle_update(update)
                except Exception:
                    logger.exception("Erro ao processar update do Telegram")
                finally:
                    update_id = int(update.get("update_id") or 0)
                    if update_id >= self.offset:
                        self.offset = update_id + 1
                        self._save_offset()


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Never log full Telegram URLs: they contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    settings = get_settings()
    bot = TelegramBot(settings)
    try:
        await bot.run()
    finally:
        await bot.aclose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, RuntimeError) as exc:
        logging.getLogger("mfc_bot.telegram").error("%s", exc)
        raise SystemExit(1)
