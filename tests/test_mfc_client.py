import asyncio
from decimal import Decimal

import httpx
import pytest

from app.mfc_client import MFCClient, MFCError
from app.storage import Storage


def test_login_refresh_rotation_and_retry_on_401():
    calls: list[tuple[str, str, str | None, dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = None
        if request.content:
            import json

            body = json.loads(request.content)
        calls.append(
            (request.method, request.url.path, request.headers.get("authorization"), body)
        )

        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"accessToken": "a1", "refreshToken": "r1"})
        if request.url.path == "/api/categories/options":
            if request.headers.get("authorization") == "Bearer a1":
                return httpx.Response(401, json={"detail": "expirado"})
            if request.headers.get("authorization") == "Bearer a2":
                return httpx.Response(
                    200,
                    json=[{"id": 1, "name": "Transporte", "type": "EXPENSE"}],
                )
        if request.url.path == "/api/auth/refresh":
            assert body == {"refreshToken": "r1"}
            return httpx.Response(200, json={"accessToken": "a2", "refreshToken": "r2"})
        return httpx.Response(500, json={"detail": "rota inesperada"})

    async def scenario():
        storage = Storage(":memory:")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            mfc = MFCClient(
                "http://mfc/api",
                "bot@example.com",
                "secret",
                storage,
                http_client=client,
            )
            categories = await mfc.list_categories_options()
            return categories, storage

    categories, storage = asyncio.run(scenario())

    assert categories == [{"id": 1, "name": "Transporte", "type": "EXPENSE"}]
    # Refresh token rotated: new pair persisted.
    assert storage.get("mfc.access_token") == "a2"
    assert storage.get("mfc.refresh_token") == "r2"
    assert sum(1 for c in calls if c[1] == "/api/auth/login") == 1
    assert sum(1 for c in calls if c[1] == "/api/auth/refresh") == 1
    retries = [c for c in calls if c[1] == "/api/categories/options"]
    assert [c[2] for c in retries] == ["Bearer a1", "Bearer a2"]


def test_falls_back_to_login_when_refresh_fails():
    login_count = 0
    refresh_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal login_count, refresh_count
        if request.url.path == "/api/auth/login":
            login_count += 1
            return httpx.Response(
                200,
                json={"accessToken": f"a{login_count}", "refreshToken": f"r{login_count}"},
            )
        if request.url.path == "/api/auth/refresh":
            refresh_count += 1
            return httpx.Response(401, json={"detail": "refresh inválido"})
        if request.url.path == "/api/dashboard/summary":
            if request.headers.get("authorization") == "Bearer a0":
                return httpx.Response(401, json={"detail": "expirado"})
            if request.headers.get("authorization") == "Bearer a1":
                return httpx.Response(200, json={"totalIncome": 0})
        return httpx.Response(500, json={"detail": "rota inesperada"})

    async def scenario():
        storage = Storage(":memory:")
        storage.set("mfc.access_token", "a0")
        storage.set("mfc.refresh_token", "r-old")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            mfc = MFCClient(
                "http://mfc/api", "e", "p", storage, http_client=client
            )
            data = await mfc.dashboard_summary(12, 2026)
            return data, storage

    data, storage = asyncio.run(scenario())

    assert data == {"totalIncome": 0}
    assert login_count == 1
    assert refresh_count == 1
    assert storage.get("mfc.access_token") == "a1"
    assert storage.get("mfc.refresh_token") == "r1"


def test_problem_detail_error_is_parsed():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"accessToken": "a", "refreshToken": "r"})
        if request.url.path == "/api/transactions":
            return httpx.Response(
                400,
                json={
                    "title": "Dados inválidos",
                    "detail": "Revise os campos informados.",
                    "code": "VALIDATION_ERROR",
                    "fields": {"amount": "O valor deve ser maior que zero"},
                },
            )
        return httpx.Response(500)

    async def scenario():
        storage = Storage(":memory:")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            mfc = MFCClient(
                "http://mfc/api", "e", "p", storage, http_client=client
            )
            with pytest.raises(MFCError) as exc_info:
                await mfc.create_transaction({"amount": 0})
            return exc_info.value

    error = asyncio.run(scenario())
    assert error.status_code == 400
    assert error.code == "VALIDATION_ERROR"
    assert "Revise os campos informados." in error.message
    assert "amount: O valor deve ser maior que zero" in error.message


def test_connection_error_becomes_mfc_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    async def scenario():
        storage = Storage(":memory:")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            mfc = MFCClient(
                "http://mfc/api", "e", "p", storage, http_client=client
            )
            with pytest.raises(MFCError):
                await mfc.list_categories_options()

    asyncio.run(scenario())


def test_update_category_uses_put():
    captured: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"accessToken": "a", "refreshToken": "r"})
        if request.url.path == "/api/categories/7":
            import json

            captured.append(
                (
                    request.method,
                    request.url.path,
                    json.loads(request.content) if request.content else {},
                )
            )
            return httpx.Response(
                200, json={"id": 7, "name": "Alimentação", "type": "EXPENSE"}
            )
        return httpx.Response(500)

    async def scenario():
        storage = Storage(":memory:")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            mfc = MFCClient(
                "http://mfc/api", "e", "p", storage, http_client=client
            )
            return await mfc.update_category(7, "Alimentação", "EXPENSE")

    result = asyncio.run(scenario())
    assert result["type"] == "EXPENSE"
    assert captured == [
        ("PUT", "/api/categories/7", {"name": "Alimentação", "type": "EXPENSE"})
    ]


def test_delete_scopes_build_correct_paths():
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"accessToken": "a", "refreshToken": "r"})
        paths.append(f"{request.method} {request.url.path}")
        return httpx.Response(204)

    async def scenario():
        storage = Storage(":memory:")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            mfc = MFCClient(
                "http://mfc/api", "e", "p", storage, http_client=client
            )
            await mfc.delete_transaction(5, "single")
            await mfc.delete_transaction(5, "group_forward")
            await mfc.delete_transaction(5, "group")

    asyncio.run(scenario())
    assert paths == [
        "DELETE /api/transactions/5",
        "DELETE /api/transactions/5/group-forward",
        "DELETE /api/transactions/5/group",
    ]
