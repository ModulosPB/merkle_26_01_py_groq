"""Configuración de las pruebas.

Necesitan un PostgreSQL vacío. Por defecto:

    postgresql+psycopg://alumno:alumno@127.0.0.1:5433/procesamientoia

o el indicado en TEST_DATABASE_URL. ¡Las pruebas VACÍAN las tablas!
"""
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text

RAIZ = Path(__file__).resolve().parent.parent
URL_BD = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://alumno:alumno@127.0.0.1:5433/procesamientoia",
)

# Variables que necesita Settings ANTES de importar app.main
os.environ.update(
    {
        "DATABASE_URL": URL_BD,
        "GROQ_API_KEY": "sk-test",
        "ADMIN_PASSWORD": "admin-pass",
        "USER_PASSWORD": "user-pass",
        "GROQ_INTERVALO_MS": "30",
        "GROQ_ESPERA_REINTENTO_MS": "30",
        "GROQ_MAX_REINTENTOS": "3",
        "PROCESAMIENTO_NUMERO_TAREAS": "3",
        "CORS_ALLOWED_ORIGINS": "https://cliente.example,http://localhost:5173",
    }
)
sys.path.insert(0, str(RAIZ))

ADMIN = httpx.BasicAuth("admin", "admin-pass")
USER = httpx.BasicAuth("user", "user-pass")


@pytest.fixture(scope="session", autouse=True)
def esquema():
    env = {**os.environ, "DATABASE_URL": URL_BD}
    subprocess.run(["alembic", "upgrade", "head"], cwd=RAIZ, env=env, check=True)


def limpiar_bd_sync() -> None:
    from sqlalchemy import create_engine

    eng = create_engine(URL_BD)
    with eng.begin() as c:
        c.execute(text("TRUNCATE trabajo, prompt, respuesta RESTART IDENTITY CASCADE"))
        c.execute(text("UPDATE rate_limiter SET proximo_envio = now()"))
    eng.dispose()


@pytest.fixture(autouse=True)
def bd_limpia():
    limpiar_bd_sync()


@pytest_asyncio.fixture
async def fake():
    from tests import fake_groq

    fake_groq.RECIBIDAS.clear()
    fake_groq.CUERPOS.clear()
    fake_groq._vistas_429.clear()
    return fake_groq


@pytest_asyncio.fixture
async def cliente(fake):
    """Cliente HTTP en memoria contra la app real, con Groq simulado."""
    from app.main import create_app

    app = create_app(groq_transport=httpx.ASGITransport(app=fake.app))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            yield c
