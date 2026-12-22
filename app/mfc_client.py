from __future__ import annotations

import asyncio
from typing import Any

import httpx


class MFCError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class MFCClient:
    """Async client for the MFC REST API with automatic JWT login/refresh."""

    ACCESS_KEY = "mfc.access_token"
    REFRESH_KEY = "mfc.refresh_token"

    def __init__(
        self,
        base_url: str,
        email: str,
        password: str,
        storage: Any,
        timeout: float = 15.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.email = email
        self.password = password
        self.storage = storage
        self.timeout = timeout
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=timeout)
        self._token_lock = asyncio.Lock()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # --- auth ----------------------------------------------------------
    def _save_tokens(self, access_token: str, refresh_token: str) -> None:
        self.storage.set(self.ACCESS_KEY, access_token)
        self.storage.set(self.REFRESH_KEY, refresh_token)

    def _clear_tokens(self) -> None:
        self.storage.delete(self.ACCESS_KEY)
        self.storage.delete(self.REFRESH_KEY)

    async def _login_locked(self) -> str:
        if not self.email or not self.password:
            raise MFCError(
                "Credenciais do MFC não configuradas (MFC_EMAIL / MFC_PASSWORD)."
            )
        try:
            response = await self._client.post(
                f"{self.base_url}/auth/login",
                json={"email": self.email, "password": self.password},
            )
        except httpx.HTTPError as exc:
            raise MFCError(
                "Não foi possível conectar ao MFC. Verifique MFC_BASE_URL e a rede."
            ) from exc

        if response.status_code >= 400:
            self._clear_tokens()
            if response.status_code in {400, 401}:
                raise MFCError(
                    "Falha no login do MFC. Verifique MFC_EMAIL e MFC_PASSWORD.",
                    status_code=response.status_code,
                    code="INVALID_CREDENTIALS",
                )
            raise self._error_from_response(response)

        data = response.json()
        access_token = data.get("accessToken")
        refresh_token = data.get("refreshToken")
        if not access_token or not refresh_token:
            raise MFCError("Resposta de login do MFC sem tokens.")
        self._save_tokens(access_token, refresh_token)
        return access_token

    async def _get_access_token(self) -> str:
        token = self.storage.get(self.ACCESS_KEY)
        if token:
            return token
        async with self._token_lock:
            token = self.storage.get(self.ACCESS_KEY)
            if token:
                return token
            return await self._login_locked()

    async def _refresh_access_token(self, failed_token: str) -> str:
        async with self._token_lock:
            current = self.storage.get(self.ACCESS_KEY)
            if current and current != failed_token:
                return current

            refresh_token = self.storage.get(self.REFRESH_KEY)
            if refresh_token:
                try:
                    response = await self._client.post(
                        f"{self.base_url}/auth/refresh",
                        json={"refreshToken": refresh_token},
                    )
                except httpx.HTTPError as exc:
                    raise MFCError(
                        "Não foi possível conectar ao MFC durante a renovação do token."
                    ) from exc

                if response.status_code == 200:
                    data = response.json()
                    new_access = data.get("accessToken")
                    new_refresh = data.get("refreshToken")
                    if new_access and new_refresh:
                        # Refresh tokens rotate on every use: persist the new pair.
                        self._save_tokens(new_access, new_refresh)
                        return new_access

            self._clear_tokens()
            return await self._login_locked()

    # --- HTTP helpers --------------------------------------------------
    def _error_from_response(self, response: httpx.Response) -> MFCError:
        code = None
        message = f"Erro HTTP {response.status_code} do MFC."
        try:
            data = response.json()
        except ValueError:
            data = None

        if isinstance(data, dict):
            code = data.get("code")
            detail = data.get("detail") or data.get("message") or data.get("title")
            if detail:
                message = str(detail)
            fields = data.get("fields")
            if isinstance(fields, dict) and fields:
                field_text = "; ".join(
                    f"{key}: {value}" for key, value in fields.items()
                )
                message = f"{message} ({field_text})"

        return MFCError(message, status_code=response.status_code, code=code)

    def _parse_response(self, response: httpx.Response) -> Any:
        if response.status_code >= 400:
            raise self._error_from_response(response)
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise MFCError("Resposta inválida do MFC.") from exc

    async def _send(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        try:
            return await self._client.request(
                method,
                f"{self.base_url}{path}",
                headers=headers,
                **kwargs,
            )
        except httpx.HTTPError as exc:
            raise MFCError(
                "Não foi possível conectar ao MFC. Verifique a rede e MFC_BASE_URL."
            ) from exc

    async def _request(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        **kwargs: Any,
    ) -> Any:
        if not auth:
            response = await self._send(method, path, **kwargs)
            return self._parse_response(response)

        token = await self._get_access_token()
        response = await self._send(
            method,
            path,
            headers={"Authorization": f"Bearer {token}"},
            **kwargs,
        )
        if response.status_code == 401:
            token = await self._refresh_access_token(token)
            response = await self._send(
                method,
                path,
                headers={"Authorization": f"Bearer {token}"},
                **kwargs,
            )
        return self._parse_response(response)

    # --- public API ----------------------------------------------------
    async def list_categories_options(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/categories/options")
        return data if isinstance(data, list) else []

    async def create_category(self, name: str, category_type: str) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/categories",
            json={"name": name, "type": category_type},
        )

    async def update_category(
        self, category_id: int, name: str, category_type: str
    ) -> dict[str, Any]:
        return await self._request(
            "PUT",
            f"/categories/{category_id}",
            json={"name": name, "type": category_type},
        )

    async def create_transaction(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/transactions", json=payload)

    async def list_transactions(self, **params: Any) -> dict[str, Any]:
        clean = {key: value for key, value in params.items() if value is not None}
        data = await self._request("GET", "/transactions", params=clean)
        return data if isinstance(data, dict) else {}

    async def get_transaction(self, transaction_id: int) -> dict[str, Any]:
        return await self._request("GET", f"/transactions/{transaction_id}")

    async def update_transaction(
        self, transaction_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        return await self._request(
            "PUT", f"/transactions/{transaction_id}", json=payload
        )

    async def delete_transaction(
        self, transaction_id: int, scope: str | None = "single"
    ) -> None:
        scope = scope or "single"
        if scope == "group":
            path = f"/transactions/{transaction_id}/group"
        elif scope == "group_forward":
            path = f"/transactions/{transaction_id}/group-forward"
        else:
            path = f"/transactions/{transaction_id}"
        await self._request("DELETE", path)

    async def dashboard_summary(self, month: int, year: int) -> dict[str, Any]:
        return await self._request(
            "GET",
            "/dashboard/summary",
            params={"month": month, "year": year},
        )
