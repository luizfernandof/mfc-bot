from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Header, HTTPException, Request

from app import __version__
from app.config import Settings, get_settings
from app.interpreter import Interpreter
from app.mfc_client import MFCClient
from app.ollama_client import OllamaClient
from app.schemas import ChatRequest, ChatResponse
from app.storage import Storage

logger = logging.getLogger("mfc_bot.api")


def create_app(
    settings: Settings | None = None,
    interpreter: Interpreter | None = None,
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if interpreter is not None:
            app.state.interpreter = interpreter
            app.state.storage = getattr(interpreter, "storage", None)
            yield
            return

        storage = Storage(settings.database_path)
        mfc = MFCClient(
            base_url=settings.mfc_base_url,
            email=settings.mfc_email,
            password=settings.mfc_password,
            storage=storage,
            timeout=settings.mfc_timeout,
        )
        ollama = OllamaClient(
            base_url=settings.ollama_base_url,
            model=settings.ollama_model,
            timeout=settings.ollama_timeout,
            num_ctx=settings.ollama_num_ctx,
            num_predict=settings.ollama_num_predict,
            keep_alive=settings.ollama_keep_alive,
        )
        app.state.interpreter = Interpreter(settings, mfc, ollama, storage)
        app.state.storage = storage
        try:
            yield
        finally:
            await mfc.aclose()
            await ollama.aclose()
            storage.close()

    app = FastAPI(
        title="MFC Bot API",
        description="API intermediária entre Telegram, Ollama e My Finance Control",
        version=__version__,
        lifespan=lifespan,
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.post("/api/v1/chat", response_model=ChatResponse)
    async def chat(
        payload: ChatRequest,
        request: Request,
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    ) -> ChatResponse:
        if settings.bot_api_key and x_api_key != settings.bot_api_key:
            raise HTTPException(status_code=401, detail="API key inválida.")

        storage = getattr(request.app.state, "storage", None)
        if payload.update_id is not None and storage is not None:
            cached = storage.get_processed_response(payload.update_id)
            if cached:
                try:
                    return ChatResponse.model_validate_json(cached)
                except Exception:
                    pass

        try:
            response = await request.app.state.interpreter.handle_message(
                payload.text, payload.chat_id, payload.update_id
            )
        except Exception:
            logger.exception("Erro inesperado ao processar mensagem")
            raise HTTPException(
                status_code=500, detail="Erro interno ao processar a mensagem."
            )

        if payload.update_id is not None and storage is not None:
            storage.save_processed_response(
                payload.update_id, response.model_dump_json()
            )
        return response

    return app


app = create_app()
