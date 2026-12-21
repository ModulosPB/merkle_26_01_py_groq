"""Aplicación FastAPI. Arranque:  uvicorn app.main:app --workers N"""
import asyncio
import logging
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.db import close_db, init_db
from app.demo import cargar_datos_demo
from app.errors import registrar_manejadores
from app.limitador import LimitadorTurnos
from app.groq_client import ClienteGroq
from app.procesador import Procesador
from app.routers import auth, trabajos
from app.security import sembrar_usuarios

log = logging.getLogger("procesamientoia")


def create_app(groq_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    """`groq_transport` solo se usa en las pruebas (Groq simulado)."""
    s = get_settings()

    if not log.handlers and not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s [pid %(process)d] %(message)s",
        )
    log.setLevel(logging.INFO)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_db(s.database_url, s.db_pool_size, s.db_max_overflow)
        await sembrar_usuarios(s.admin_password, s.user_password)
        if s.cargar_datos_demo:
            # El trabajo "en curso" de ejemplo solo se crea si nadie va a reanudarlo.
            if await cargar_datos_demo(incluir_en_curso=not s.adopcion_activa):
                log.info("Datos de ejemplo cargados")

        groq = ClienteGroq(
            s.groq_api_key,
            s.groq_model,
            s.groq_url,
            timeout=s.groq_timeout_segundos,
            transport=groq_transport,
            reasoning_effort=s.groq_reasoning_effort,
            max_tokens=s.groq_max_tokens,
        )
        procesador = Procesador(s, groq, LimitadorTurnos(s.groq_intervalo_ms))
        app.state.procesador = procesador
        vigilante = (
            asyncio.create_task(procesador.vigilar(), name="vigilante")
            if s.adopcion_activa
            else None
        )
        app.state.vigilante = vigilante
        log.info("Proceso %s listo", os.getpid())
        try:
            yield
        finally:
            if vigilante is not None:
                vigilante.cancel()
                await asyncio.gather(vigilante, return_exceptions=True)
            await procesador.detener()
            await groq.cerrar()
            await close_db()

    app = FastAPI(
        title="Procesamiento masivo de consultas a IA",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/docs" if s.habilitar_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if s.habilitar_docs else None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.origenes,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        max_age=3600,
    )
    registrar_manejadores(app)
    app.include_router(auth.router)
    app.include_router(trabajos.router)
    return app


app = create_app()
