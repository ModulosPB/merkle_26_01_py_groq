"""Ajustes opcionales para clase: límite de preguntas, datos demo, adopción y /docs."""
import asyncio
import re
from types import SimpleNamespace

import httpx
import pytest

from app.config import get_settings
from app.csv_import import extraer_preguntas
from app.demo import cargar_datos_demo
from app.errors import CsvInvalido
from tests.conftest import ADMIN, USER

FORMATO_ERROR = re.compile(r"^OpenAI HTTP (\d{3}) \(([^)]+)\): .+")


# ------------------------------------------------------- límite de preguntas
def test_limite_de_preguntas_unitario():
    csv = b"pregunta\na\nb\nc\n"
    assert extraer_preguntas(csv) == ["a", "b", "c"]            # 0 = sin límite
    assert extraer_preguntas(csv, maximo=3) == ["a", "b", "c"]  # justo en el límite
    with pytest.raises(CsvInvalido, match="tiene 3 preguntas y el máximo permitido es 2"):
        extraer_preguntas(csv, maximo=2)


async def test_limite_de_preguntas_en_la_api(cliente, monkeypatch):
    monkeypatch.setattr("app.routers.trabajos.get_settings",
                        lambda: SimpleNamespace(max_preguntas_csv=2))

    async def importar(csv):
        return await cliente.post(
            "/trabajos/importar", data={"nombre": "x"},
            files={"fichero": ("a.csv", csv)}, auth=ADMIN)

    r = await importar(b"pregunta\na\nb\nc\n")
    assert r.status_code == 400 and r.json()["error"] == "CSV INVALIDO"
    assert "máximo permitido es 2" in r.json()["mensaje"]
    assert (await cliente.get("/trabajos", auth=USER)).json() == []   # no guarda nada
    assert (await importar(b"pregunta\na\nb\n")).status_code == 201


# ---------------------------------------------------------------- datos demo
async def _trabajos(cliente):
    return {t["nombre"]: t for t in (await cliente.get("/trabajos", auth=USER)).json()}


async def test_demo_cubre_todos_los_estados(cliente):
    assert await cargar_datos_demo(incluir_en_curso=True) is True
    t = await _trabajos(cliente)
    assert {n: x["estado"] for n, x in t.items()} == {
        "Demo · AutoNova en España": "FINALIZADO",
        "Demo · Con errores de Groq": "FINALIZADO_CON_ERRORES",
        "Demo · En curso": "PROCESANDO",
        "Demo · Listo para procesar": "PENDIENTE",
    }

    async def progreso(nombre):
        return (await cliente.get(f"/trabajos/{t[nombre]['id']}/progreso", auth=USER)).json()

    assert await progreso("Demo · AutoNova en España") == {
        "total": 4, "pendientes": 0, "procesando": 0, "completados": 4, "errores": 0}
    assert await progreso("Demo · Con errores de Groq") == {
        "total": 5, "pendientes": 0, "procesando": 0, "completados": 3, "errores": 2}
    assert await progreso("Demo · En curso") == {
        "total": 6, "pendientes": 3, "procesando": 1, "completados": 2, "errores": 0}
    assert await progreso("Demo · Listo para procesar") == {
        "total": 3, "pendientes": 3, "procesando": 0, "completados": 0, "errores": 0}


async def test_demo_respuestas_y_errores_con_el_formato_real(cliente):
    await cargar_datos_demo(incluir_en_curso=True)
    t = await _trabajos(cliente)

    id1 = t["Demo · AutoNova en España"]["id"]
    prompts = (await cliente.get(f"/trabajos/{id1}/prompts", auth=USER)).json()
    resp = (await cliente.get(f"/trabajos/{id1}/respuestas", auth=USER)).json()
    assert [r["promptId"] for r in resp] == [p["id"] for p in prompts]
    assert any("| Aspecto |" in r["texto"] for r in resp)       # tabla Markdown
    assert all("no lo ha generado Groq" in r["texto"] for r in resp)

    id2 = t["Demo · Con errores de Groq"]["id"]
    errores = [p for p in (await cliente.get(f"/trabajos/{id2}/prompts", auth=USER)).json()
               if p["estado"] == "ERROR"]
    assert len(errores) == 2
    codigos = set()
    for p in errores:
        m = FORMATO_ERROR.match(p["mensajeError"])
        assert m, p["mensajeError"]            # el cliente web lo interpreta con esta regex
        codigos.add(m.group(1))
    assert codigos == {"429", "401"}


async def test_demo_es_idempotente(cliente):
    assert await cargar_datos_demo(True) is True
    assert await cargar_datos_demo(True) is False
    assert len(await _trabajos(cliente)) == 4


async def test_demo_con_arranque_simultaneo_no_duplica(cliente):
    resultados = await asyncio.gather(*[cargar_datos_demo(True) for _ in range(6)])
    assert resultados.count(True) == 1
    assert len(await _trabajos(cliente)) == 4


async def test_demo_no_carga_si_ya_hay_trabajos(cliente):
    await cliente.post("/trabajos/importar", data={"nombre": "mio"},
                       files={"fichero": ("a.csv", b"pregunta\nuna\n")}, auth=ADMIN)
    assert await cargar_datos_demo(True) is False
    assert list(await _trabajos(cliente)) == ["mio"]


async def test_demo_sin_trabajo_en_curso(cliente):
    await cargar_datos_demo(incluir_en_curso=False)
    estados = {t["estado"] for t in (await _trabajos(cliente)).values()}
    assert "PROCESANDO" not in estados and len(estados) == 3


async def test_demo_pendiente_se_puede_procesar(cliente, fake):
    await cargar_datos_demo(True)
    tid = (await _trabajos(cliente))["Demo · Listo para procesar"]["id"]
    assert (await cliente.post(f"/trabajos/{tid}/procesar", auth=ADMIN)).status_code == 200
    for _ in range(100):
        if (await cliente.get(f"/trabajos/{tid}", auth=USER)).json()["estado"] == "FINALIZADO":
            break
        await asyncio.sleep(0.1)
    assert len(fake.RECIBIDAS) == 3


# --------------------------------------------- configuración de la aplicación
def _app_con(monkeypatch, fake, **cambios):
    from app.main import create_app

    ajustes = get_settings().model_copy(update=cambios)
    monkeypatch.setattr("app.main.get_settings", lambda: ajustes)
    return create_app(groq_transport=httpx.ASGITransport(app=fake.app))


async def _nombres(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as c:
        return [t["nombre"] for t in (await c.get("/trabajos", auth=USER)).json()]


async def test_con_adopcion_desactivada_no_hay_vigilante_y_si_hay_trabajo_en_curso(monkeypatch, fake):
    # Sin vigilante nadie reanuda el trabajo PROCESANDO: es un dato estático seguro.
    app = _app_con(monkeypatch, fake, adopcion_activa=False, cargar_datos_demo=True)
    async with app.router.lifespan_context(app):
        assert app.state.vigilante is None
        nombres = await _nombres(app)
    assert len(nombres) == 4 and "Demo · En curso" in nombres


async def test_con_adopcion_activa_hay_vigilante_y_no_se_crea_trabajo_en_curso(monkeypatch, fake):
    # Con vigilante, un trabajo PROCESANDO sin actividad se adoptaría y gastaría Groq.
    app = _app_con(monkeypatch, fake, adopcion_activa=True, cargar_datos_demo=True)
    async with app.router.lifespan_context(app):
        assert app.state.vigilante is not None
        nombres = await _nombres(app)
    assert len(nombres) == 3 and "Demo · En curso" not in nombres
    assert fake.RECIBIDAS == []


async def test_sin_cargar_demo_la_base_queda_vacia(cliente):
    assert (await cliente.get("/trabajos", auth=USER)).json() == []


async def test_swagger_desactivado_por_defecto(cliente):
    for ruta in ("/docs", "/openapi.json"):
        assert (await cliente.get(ruta)).status_code == 404


async def test_swagger_activado_ofrece_login_basic(monkeypatch, fake):
    app = _app_con(monkeypatch, fake, habilitar_docs=True)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as c:
            assert (await c.get("/docs")).status_code == 200
            esquema = (await c.get("/openapi.json")).json()
    seguridad = esquema["components"]["securitySchemes"]
    assert any(v.get("type") == "http" and v.get("scheme") == "basic" for v in seguridad.values())
    # y las rutas protegidas declaran que lo necesitan (aparece el candado en /docs)
    assert esquema["paths"]["/trabajos"]["get"]["security"]
