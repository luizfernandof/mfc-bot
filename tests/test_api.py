from app.schemas import ChatResponse
from app.storage import Storage
from fastapi.testclient import TestClient

from app.main import create_app
from tests.fakes import make_settings


class FakeInterpreter:
    def __init__(self) -> None:
        self.storage = Storage(":memory:")
        self.calls: list[tuple[str, str, int | None]] = []

    async def handle_message(
        self, text: str, chat_id: str, update_id: int | None = None
    ) -> ChatResponse:
        self.calls.append((text, chat_id, update_id))
        return ChatResponse(
            reply=f"ok: {text}", action="create_transaction", ok=True
        )


def test_chat_is_idempotent_by_update_id():
    interpreter = FakeInterpreter()
    settings = make_settings(bot_api_key="secret")
    app = create_app(settings=settings, interpreter=interpreter)
    headers = {"X-API-Key": "secret"}

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        body = {"text": "Gastei 50", "chat_id": "123", "update_id": 42}
        first = client.post("/api/v1/chat", json=body, headers=headers)
        second = client.post("/api/v1/chat", json=body, headers=headers)

    assert first.status_code == 200
    assert first.json()["reply"] == "ok: Gastei 50"
    assert second.json() == first.json()
    assert len(interpreter.calls) == 1


def test_chat_requires_api_key_when_configured():
    interpreter = FakeInterpreter()
    app = create_app(settings=make_settings(bot_api_key="secret"), interpreter=interpreter)

    with TestClient(app) as client:
        unauthorized = client.post(
            "/api/v1/chat",
            json={"text": "oi", "chat_id": "123"},
        )
        allowed = client.post(
            "/api/v1/chat",
            json={"text": "oi", "chat_id": "123"},
            headers={"X-API-Key": "secret"},
        )

    assert unauthorized.status_code == 401
    assert allowed.status_code == 200
