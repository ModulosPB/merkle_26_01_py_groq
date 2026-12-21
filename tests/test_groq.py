"""Particularidades de Groq: formato chat/completions, retry-after y razonamiento."""
import time

import httpx

from app.config import Settings
from app.errors import GroqError
from app.groq_client import ClienteGroq
from tests import fake_groq
from tests.conftest import ADMIN, USER
from tests.test_api import esperar_estado, importar


async def _procesar(cliente, csv):
    t = (await importar(cliente, csv)).json()
    await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)
    await esperar_estado(cliente, t["id"])
    prompts = (await cliente.get(f"/trabajos/{t['id']}/prompts", auth=USER)).json()
    resp = (await cliente.get(f"/trabajos/{t['id']}/respuestas", auth=USER)).json()
    return t, prompts, resp


def test_valores_por_defecto_son_los_de_groq(monkeypatch):
    for v in ("GROQ_MODEL", "GROQ_URL", "GROQ_INTERVALO_MS", "GROQ_REASONING_EFFORT",
              "GROQ_MAX_REINTENTOS", "GROQ_MAX_TOKENS"):
        monkeypatch.delenv(v, raising=False)
    s = Settings(_env_file=None)
    assert s.groq_url == "https://api.groq.com/openai/v1/chat/completions"
    assert s.groq_model == "openai/gpt-oss-120b"
    assert s.groq_intervalo_ms == 8000  # 7,5 peticiones/min (plan gratuito: 10)
    assert s.groq_max_tokens == 1024
    assert s.groq_max_reintentos == 5
    assert s.groq_reasoning_effort == "low"
    assert s.groq_espera_maxima_segundos == 60


async def test_la_peticion_usa_el_formato_chat_completions(cliente, fake):
    await _procesar(cliente, "pregunta\n¿Hola Groq?\n")
    cuerpo = fake.CUERPOS[0]
    assert cuerpo["messages"] == [{"role": "user", "content": "¿Hola Groq?"}]
    assert cuerpo["model"] == "openai/gpt-oss-120b"
    assert "input" not in cuerpo


async def test_se_guarda_el_contenido_del_primer_choice(cliente):
    _, _, resp = await _procesar(cliente, "pregunta\nuna\n")
    assert resp[0]["texto"] == "Respuesta a: una"


async def test_el_razonamiento_think_no_se_guarda(cliente):
    _, _, resp = await _procesar(cliente, "pregunta\ncon razonamiento [pensando]\n")
    assert resp[0]["texto"] == "Respuesta a: con razonamiento [pensando]"
    assert "think" not in resp[0]["texto"]


async def test_429_respeta_retry_after(cliente, fake):
    t0 = time.monotonic()
    _, prompts, resp = await _procesar(cliente, "pregunta\nlimitada [429-espera-2]\n")
    assert prompts[0]["estado"] == "COMPLETADO" and len(resp) == 1
    assert len(fake.RECIBIDAS) == 2  # 429 + reintento
    # retry-after 0.05 s (mayor que el intervalo de 30 ms): el reintento no sale antes
    ts = [r["t"] for r in fake.RECIBIDAS]
    assert ts[1] - ts[0] >= 0.05 * 0.9
    assert time.monotonic() - t0 < 5


async def test_429_con_espera_mayor_que_el_maximo_no_se_reintenta(cliente, fake):
    _, prompts, resp = await _procesar(cliente, "pregunta\nagotada [429-espera-larga]\n")
    assert len(fake.RECIBIDAS) == 1          # ni un reintento: esperar 1 h no tiene sentido
    assert prompts[0]["estado"] == "ERROR" and resp == []
    assert prompts[0]["mensajeError"].startswith(
        "OpenAI HTTP 429 (rate_limit_exceeded): Rate limit reached for tokens per day")


async def test_cliente_expone_retry_after_en_la_excepcion():
    transporte = httpx.ASGITransport(app=fake_groq.app)
    c = ClienteGroq("k", "m", "http://t/openai/v1/chat/completions", transport=transporte)
    try:
        try:
            await c.enviar_prompt("x [429-espera-larga]")
            raise AssertionError("debía fallar")
        except GroqError as e:
            assert e.codigo_http == 429 and e.retry_after == 3600
        try:
            await c.enviar_prompt("y [429-siempre]")
            raise AssertionError("debía fallar")
        except GroqError as e:
            assert e.retry_after is None  # sin cabecera
    finally:
        await c.cerrar()


# ----------------------------------------------------------- reasoning_effort
async def test_la_peticion_incluye_reasoning_effort_low_por_defecto(cliente, fake):
    await _procesar(cliente, "pregunta\nuna\n")
    assert fake.CUERPOS[0]["reasoning_effort"] == "low"


async def test_reasoning_effort_vacio_no_se_envia():
    for esfuerzo, esperado in (("", None), ("high", "high")):
        c = ClienteGroq("k", "m", "http://t/openai/v1/chat/completions",
                        transport=httpx.ASGITransport(app=fake_groq.app),
                        reasoning_effort=esfuerzo)
        fake_groq.CUERPOS.clear()
        try:
            await c.enviar_prompt("hola")
        finally:
            await c.cerrar()
        assert fake_groq.CUERPOS[0].get("reasoning_effort") == esperado
        assert ("reasoning_effort" in fake_groq.CUERPOS[0]) is (esperado is not None)


def test_reasoning_effort_se_normaliza_y_se_valida(monkeypatch):
    import pytest
    from pydantic import ValidationError

    monkeypatch.setenv("GROQ_REASONING_EFFORT", "  Medium ")
    assert Settings(_env_file=None).groq_reasoning_effort == "medium"
    monkeypatch.setenv("GROQ_REASONING_EFFORT", "")
    assert Settings(_env_file=None).groq_reasoning_effort == ""
    monkeypatch.setenv("GROQ_REASONING_EFFORT", "muchisimo")
    with pytest.raises(ValidationError, match="GROQ_REASONING_EFFORT"):
        Settings(_env_file=None)


# ------------------------------------------------- max_completion_tokens / 429
async def test_la_peticion_lleva_max_completion_tokens_por_defecto(cliente, fake):
    await _procesar(cliente, "pregunta\nuna\n")
    assert fake.CUERPOS[0]["max_completion_tokens"] == 1024


async def test_max_tokens_cero_no_se_envia():
    c = ClienteGroq("k", "m", "http://t/openai/v1/chat/completions",
                    transport=httpx.ASGITransport(app=fake_groq.app), max_tokens=0)
    fake_groq.CUERPOS.clear()
    try:
        await c.enviar_prompt("hola")
    finally:
        await c.cerrar()
    assert "max_completion_tokens" not in fake_groq.CUERPOS[0]


async def test_respuesta_cortada_se_guarda_con_aviso(cliente):
    _, prompts, resp = await _procesar(cliente, "pregunta\nlarga [cortada]\n")
    assert prompts[0]["estado"] == "COMPLETADO"
    assert resp[0]["texto"].startswith("Respuesta a medias")
    assert "cortada por el límite de tokens" in resp[0]["texto"]


async def test_respuesta_cortada_sin_texto_es_error_claro(cliente):
    _, prompts, _ = await _procesar(cliente, "pregunta\nvacía [cortada-sin-texto]\n")
    assert prompts[0]["estado"] == "ERROR"
    assert "GROQ_MAX_TOKENS" in prompts[0]["mensajeError"]


async def test_penalizar_retrasa_el_siguiente_turno_de_todos(cliente):
    from app.limitador import LimitadorTurnos

    a, b = LimitadorTurnos(30), LimitadorTurnos(30)  # dos "procesos" con el mismo estado en BD
    await a.reservar()                                # normaliza la fila
    await a.penalizar(0.6)
    espera = await b.reservar()
    assert 0.4 < espera <= 0.65


async def test_un_429_pausa_a_las_demas_tareas(cliente, fake):
    """Con 3 tareas, mientras una espera su retry-after ninguna otra envía."""
    csv = "pregunta\nlimitada [429-espera-larga-2]\n" + "\n".join(f"otra {i}" for i in range(6))
    t, prompts, _ = await _procesar(cliente, csv)
    ts = sorted(r["t"] for r in fake.RECIBIDAS)
    envio_429 = next(r["t"] for r in fake.RECIBIDAS if "[429-espera-larga-2]" in r["input"])
    posteriores = [x for x in ts if x > envio_429 + 0.0005]
    # Las peticiones que otras tareas YA tenían reservadas antes del 429 salen enseguida
    # (como mucho una por cada tarea restante: 3 tareas - 1); el resto espera el retry-after.
    inmediatas = [x for x in posteriores if x < envio_429 + 0.7]
    assert len(inmediatas) <= 2
    assert max(posteriores) - envio_429 >= 0.8 * 0.9
    assert all(p["estado"] == "COMPLETADO" for p in prompts)
