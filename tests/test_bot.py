import asyncio
import json

import httpx

from app.bot import TelegramBot
from tests.fakes import make_settings


def test_unauthorized_chat_is_rejected_and_sees_chat_id():
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "result": {}})
        return httpx.Response(200, json={"ok": True, "result": []})

    async def scenario():
        settings = make_settings(
            telegram_bot_token="123:token",
            telegram_allowed_chat_ids="999",
            bot_api_url="http://api",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            bot = TelegramBot(settings, http_client=client)
            await bot.handle_update(
                {
                    "update_id": 1,
                    "message": {
                        "chat": {"id": 555},
                        "text": "Gastei 50 reais",
                    },
                }
            )

    asyncio.run(scenario())
    assert len(sent) == 1
    assert sent[0]["chat_id"] == 555
    assert "555" in sent[0]["text"]
    assert "não autorizado" in sent[0]["text"]


def test_allowed_chat_text_is_forwarded_to_api():
    sent: list[dict] = []
    edits: list[dict] = []
    api_calls: list[dict] = []
    events: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/chat":
            api_calls.append(json.loads(request.content))
            events.append("api")
            return httpx.Response(
                200, json={"reply": "✅ Despesa inserida", "ok": True}
            )
        if request.url.path.endswith("/sendMessage"):
            sent.append(json.loads(request.content))
            events.append("sendMessage")
            return httpx.Response(
                200, json={"ok": True, "result": {"message_id": 42}}
            )
        if request.url.path.endswith("/editMessageText"):
            edits.append(json.loads(request.content))
            events.append("editMessageText")
            return httpx.Response(200, json={"ok": True, "result": {}})
        if request.url.path.endswith("/sendChatAction"):
            events.append("sendChatAction")
            return httpx.Response(200, json={"ok": True, "result": True})
        return httpx.Response(200, json={"ok": True, "result": []})

    async def scenario():
        settings = make_settings(
            telegram_bot_token="123:token",
            telegram_allowed_chat_ids="999",
            bot_api_url="http://api",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            bot = TelegramBot(settings, http_client=client)
            await bot.handle_update(
                {
                    "update_id": 7,
                    "message": {
                        "chat": {"id": 999},
                        "text": "Gastei 50 reais com gasolina",
                    },
                }
            )

    asyncio.run(scenario())
    assert api_calls == [
        {
            "text": "Gastei 50 reais com gasolina",
            "chat_id": "999",
            "update_id": 7,
        }
    ]
    assert sent == [
        {
            "chat_id": 999,
            "text": "⏳ Processando, aguarde...",
            "disable_web_page_preview": True,
        }
    ]
    assert edits == [
        {
            "chat_id": 999,
            "message_id": 42,
            "text": "✅ Despesa inserida",
            "disable_web_page_preview": True,
        }
    ]
    assert events.index("sendMessage") < events.index("api") < events.index(
        "editMessageText"
    )


def test_processing_message_falls_back_to_new_message_when_edit_fails():
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/chat":
            return httpx.Response(
                200, json={"reply": "✅ Despesa inserida", "ok": True}
            )
        if request.url.path.endswith("/sendMessage"):
            sent.append(json.loads(request.content))
            return httpx.Response(
                200, json={"ok": True, "result": {"message_id": 42}}
            )
        if request.url.path.endswith("/editMessageText"):
            return httpx.Response(400, json={"ok": False, "description": "erro"})
        return httpx.Response(200, json={"ok": True, "result": True})

    async def scenario():
        settings = make_settings(
            telegram_bot_token="123:token",
            telegram_allowed_chat_ids="999",
            bot_api_url="http://api",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            bot = TelegramBot(settings, http_client=client)
            await bot.handle_update(
                {
                    "update_id": 9,
                    "message": {
                        "chat": {"id": 999},
                        "text": "Gastei 50 reais com gasolina",
                    },
                }
            )

    asyncio.run(scenario())
    assert [item["text"] for item in sent] == [
        "⏳ Processando, aguarde...",
        "✅ Despesa inserida",
    ]


def test_table_message_is_sent_as_html_preformatted():
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendMessage"):
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
        if request.url.path.endswith("/editMessageText"):
            return httpx.Response(400, json={"ok": False})
        return httpx.Response(200, json={"ok": True, "result": True})

    async def scenario():
        settings = make_settings(
            telegram_bot_token="123:token",
            telegram_allowed_chat_ids="999",
            bot_api_url="http://api",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            bot = TelegramBot(settings, http_client=client)
            await bot.send_message(999, "<pre>Data  Valor\n22/12  R$ 3,00</pre>")

    asyncio.run(scenario())
    assert sent[0]["parse_mode"] == "HTML"
    assert sent[0]["text"].startswith("<pre>")


def test_bot_help_command_does_not_call_api():
    sent: list[dict] = []
    api_called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal api_called
        if request.url.path == "/api/v1/chat":
            api_called = True
        if request.url.path.endswith("/sendMessage"):
            sent.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": {}})

    async def scenario():
        settings = make_settings(
            telegram_bot_token="123:token",
            telegram_allowed_chat_ids="999",
            bot_api_url="http://api",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            bot = TelegramBot(settings, http_client=client)
            await bot.handle_update(
                {
                    "update_id": 8,
                    "message": {"chat": {"id": 999}, "text": "/help"},
                }
            )

    asyncio.run(scenario())
    assert api_called is False
    assert "Gastei 50 reais" in sent[0]["text"]
