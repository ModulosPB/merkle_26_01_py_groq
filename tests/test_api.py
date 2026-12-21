"""Contrato REST: seguridad, importación, consulta y procesamiento."""
import asyncio
from pathlib import Path

import pytest

from tests.conftest import ADMIN, USER

RAIZ = Path(__file__).resolve().parent.parent
ESPANA = (RAIZ / "datos" / "espana.csv").read_bytes()


async def importar(c, csv: bytes | str, nombre="Dashboard España", auth=ADMIN):
    if isinstance(csv, str):
        csv = csv.encode("utf-8")
    return await c.post(
        "/trabajos/importar",
        data={"nombre": nombre},
        files={"fichero": ("preguntas.csv", csv, "text/csv")},
        auth=auth,
    )


async def esperar_estado(c, trabajo_id, estados=("FINALIZADO", "FINALIZADO_CON_ERRORES"), t=15):
    for _ in range(int(t / 0.1)):
        r = await c.get(f"/trabajos/{trabajo_id}", auth=USER)
        if r.json()["estado"] in estados:
            return r.json()
        await asyncio.sleep(0.1)
    raise AssertionError(f"El trabajo {trabajo_id} no llegó a {estados}: {r.json()}")


# ---------------------------------------------------------------- seguridad
async def test_sin_credenciales_401_json_y_sin_www_authenticate(cliente):
    for metodo, ruta in [("GET", "/trabajos"), ("POST", "/trabajos/importar"),
                         ("POST", "/trabajos/1/procesar"), ("GET", "/auth/me")]:
        r = await cliente.request(metodo, ruta)
        assert r.status_code == 401, (metodo, ruta)
        assert "www-authenticate" not in r.headers
        cuerpo = r.json()
        assert set(cuerpo) == {"fecha", "estado", "error", "mensaje", "ruta"}
        assert cuerpo["estado"] == 401 and cuerpo["error"] == "Unauthorized"
        assert cuerpo["ruta"] == ruta


async def test_credenciales_incorrectas_401(cliente):
    import httpx

    assert (await cliente.get("/trabajos", auth=httpx.BasicAuth("admin", "mala"))).status_code == 401
    assert (await cliente.get("/trabajos", auth=httpx.BasicAuth("nadie", "x"))).status_code == 401
    r = await cliente.get("/trabajos", headers={"Authorization": "Basic !!!no-base64"})
    assert r.status_code == 401


async def test_user_puede_consultar_pero_no_modificar(cliente):
    assert (await cliente.get("/trabajos", auth=USER)).status_code == 200
    r = await importar(cliente, ESPANA, auth=USER)
    assert r.status_code == 403
    assert r.json()["error"] == "Forbidden"
    assert (await cliente.post("/trabajos/1/procesar", auth=USER)).status_code == 403


async def test_auth_me(cliente):
    assert (await cliente.get("/auth/me", auth=ADMIN)).json() == {
        "username": "admin", "roles": ["ROLE_ADMIN"]}
    assert (await cliente.get("/auth/me", auth=USER)).json() == {
        "username": "user", "roles": ["ROLE_USER"]}


async def test_contrasenas_en_bcrypt(cliente):
    from sqlalchemy import text

    from app.db import sessionmaker

    async with sessionmaker()() as s:
        filas = (await s.execute(text("SELECT username, rol, password FROM usuarios"))).all()
    por_nombre = {f.username: f for f in filas}
    assert set(por_nombre) == {"admin", "user"}
    assert por_nombre["admin"].rol == "ROLE_ADMIN"
    for f in filas:
        assert f.password.startswith("$2") and "admin-pass" not in f.password


async def test_cors_preflight_sin_credenciales(cliente):
    r = await cliente.options(
        "/trabajos",
        headers={"Origin": "https://cliente.example",
                 "Access-Control-Request-Method": "GET",
                 "Access-Control-Request-Headers": "authorization"},
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "https://cliente.example"
    r = await cliente.options(
        "/trabajos",
        headers={"Origin": "https://malo.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in r.headers


# --------------------------------------------------------------- importación
async def test_importar_crea_trabajo_y_prompts(cliente):
    r = await importar(cliente, ESPANA)
    assert r.status_code == 201
    t = r.json()
    assert set(t) == {"id", "nombre", "fechaCreacion", "estado"}
    assert (t["nombre"], t["estado"]) == ("Dashboard España", "PENDIENTE")

    lista = (await cliente.get("/trabajos", auth=USER)).json()
    assert [x["id"] for x in lista] == [t["id"]]
    assert (await cliente.get(f"/trabajos/{t['id']}", auth=USER)).json() == t

    prompts = (await cliente.get(f"/trabajos/{t['id']}/prompts", auth=USER)).json()
    assert len(prompts) == 3
    assert {p["estado"] for p in prompts} == {"PENDIENTE"}
    assert all(p["mensajeError"] is None for p in prompts)
    assert set(prompts[0]) == {"id", "texto", "estado", "mensajeError"}
    assert prompts[0]["texto"] == "¿Cuál es la percepción de Coca-Cola en España?"
    assert [p["id"] for p in prompts] == sorted(p["id"] for p in prompts)

    assert (await cliente.get(f"/trabajos/{t['id']}/respuestas", auth=USER)).json() == []
    assert (await cliente.get(f"/trabajos/{t['id']}/progreso", auth=USER)).json() == {
        "total": 3, "pendientes": 3, "procesando": 0, "completados": 0, "errores": 0}


async def test_importar_acepta_bom_crlf_y_lineas_vacias(cliente):
    csv = "\ufeffPregunta\r\nuna\r\n\r\n   \r\ndos\r\n"
    r = await importar(cliente, csv)
    assert r.status_code == 201
    prompts = (await cliente.get(f"/trabajos/{r.json()['id']}/prompts", auth=USER)).json()
    assert [p["texto"] for p in prompts] == ["una", "dos"]


@pytest.mark.parametrize(
    "csv, mensaje",
    [
        ("otra\nuna\n", "El CSV debe comenzar con la cabecera pregunta"),
        ("pregunta\n", "El documento CSV está vacio"),
        ("pregunta\n\n  \n", "El documento CSV está vacio"),
        ("", "El fichero CSV es obligatorio y no puede estar vacío"),
        ("pregunta\n" + "x" * 2001 + "\n", "supera los 2000 caracteres"),
    ],
)
async def test_importar_csv_invalido_400_y_no_deja_nada(cliente, csv, mensaje):
    r = await importar(cliente, csv)
    assert r.status_code == 400
    assert r.json()["error"] == "CSV INVALIDO"
    assert mensaje in r.json()["mensaje"]
    assert (await cliente.get("/trabajos", auth=USER)).json() == []


async def test_importar_sin_nombre_o_sin_fichero_400(cliente):
    r = await cliente.post("/trabajos/importar", data={"nombre": "  "},
                           files={"fichero": ("a.csv", ESPANA)}, auth=ADMIN)
    assert r.status_code == 400 and "nombre" in r.json()["mensaje"]
    r = await cliente.post("/trabajos/importar", data={"nombre": "X"}, auth=ADMIN)
    assert r.status_code == 400
    r = await importar(cliente, ESPANA, nombre="n" * 101)
    assert r.status_code == 400


async def test_utf8_invalido_400(cliente):
    r = await importar(cliente, b"pregunta\n\xff\xfe\n")
    assert r.status_code == 400


# ------------------------------------------------------------------- 404/400
async def test_trabajo_inexistente_404(cliente):
    for ruta in ["", "/prompts", "/respuestas", "/progreso"]:
        r = await cliente.get(f"/trabajos/999{ruta}", auth=USER)
        assert r.status_code == 404, ruta
        assert r.json()["error"] == "Not Found"
        assert r.json()["mensaje"] == "No existe el trabajo con id 999"
    assert (await cliente.post("/trabajos/999/procesar", auth=ADMIN)).status_code == 404


async def test_id_no_numerico_400(cliente):
    r = await cliente.get("/trabajos/abc", auth=USER)
    assert r.status_code == 400 and r.json()["error"] == "Bad Request"


# -------------------------------------------------------------- procesamiento
async def test_procesar_trabajo_completo(cliente, fake):
    t = (await importar(cliente, "pregunta\nuno\ndos\ntres\ncuatro\ncinco\n")).json()
    r = await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)
    assert r.status_code == 200
    assert r.text == f"Procesamiento del trabajo {t['id']} iniciado"

    final = await esperar_estado(cliente, t["id"])
    assert final["estado"] == "FINALIZADO"

    prompts = (await cliente.get(f"/trabajos/{t['id']}/prompts", auth=USER)).json()
    assert {p["estado"] for p in prompts} == {"COMPLETADO"}
    assert all(p["mensajeError"] is None for p in prompts)

    resp = (await cliente.get(f"/trabajos/{t['id']}/respuestas", auth=USER)).json()
    assert set(resp[0]) == {"id", "texto", "fechaCreacion", "promptId"}
    assert [x["promptId"] for x in resp] == [p["id"] for p in prompts]
    assert [x["texto"] for x in resp] == [f"Respuesta a: {p['texto']}" for p in prompts]
    assert (await cliente.get(f"/trabajos/{t['id']}/progreso", auth=USER)).json() == {
        "total": 5, "pendientes": 0, "procesando": 0, "completados": 5, "errores": 0}
    assert len(fake.RECIBIDAS) == 5


async def test_procesar_dos_veces_409(cliente):
    t = (await importar(cliente, ESPANA)).json()
    assert (await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)).status_code == 200
    r = await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)
    assert r.status_code == 409 and r.json()["error"] == "Conflict"
    assert "no puede procesarse" in r.json()["mensaje"]
    await esperar_estado(cliente, t["id"])
    r = await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)
    assert r.status_code == 409 and "FINALIZADO" in r.json()["mensaje"]


async def test_procesar_simultaneo_solo_arranca_una_vez(cliente, fake):
    t = (await importar(cliente, "pregunta\na\nb\nc\nd\n")).json()
    rs = await asyncio.gather(
        *[cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN) for _ in range(6)]
    )
    assert sorted(r.status_code for r in rs) == [200, 409, 409, 409, 409, 409]
    await esperar_estado(cliente, t["id"])
    assert len(fake.RECIBIDAS) == 4  # ningún prompt enviado dos veces


async def test_error_no_429_no_se_reintenta(cliente, fake):
    t = (await importar(cliente, "pregunta\nbien\nmal [401]\notra\n")).json()
    await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)
    final = await esperar_estado(cliente, t["id"])
    assert final["estado"] == "FINALIZADO_CON_ERRORES"

    prompts = (await cliente.get(f"/trabajos/{t['id']}/prompts", auth=USER)).json()
    estados = {p["texto"]: p for p in prompts}
    assert estados["bien"]["estado"] == "COMPLETADO"
    malo = estados["mal [401]"]
    assert malo["estado"] == "ERROR"
    assert malo["mensajeError"] == (
        "OpenAI HTTP 401 (invalid_api_key): Incorrect API key provided: sk-***")
    assert sum("[401]" in r["input"] for r in fake.RECIBIDAS) == 1
    resp = (await cliente.get(f"/trabajos/{t['id']}/respuestas", auth=USER)).json()
    assert len(resp) == 2  # el fallido no tiene respuesta
    assert (await cliente.get(f"/trabajos/{t['id']}/progreso", auth=USER)).json() == {
        "total": 3, "pendientes": 0, "procesando": 0, "completados": 2, "errores": 1}


async def test_429_se_reintenta_y_se_recupera(cliente, fake):
    t = (await importar(cliente, "pregunta\nlimitada [429-una-vez]\n")).json()
    await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)
    assert (await esperar_estado(cliente, t["id"]))["estado"] == "FINALIZADO"
    assert len(fake.RECIBIDAS) == 2  # 429 + reintento correcto


async def test_429_agota_reintentos_y_marca_error(cliente, fake):
    t = (await importar(cliente, "pregunta\nsiempre [429-siempre]\n")).json()
    await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)
    assert (await esperar_estado(cliente, t["id"]))["estado"] == "FINALIZADO_CON_ERRORES"
    assert len(fake.RECIBIDAS) == 1 + 3  # intento inicial + 3 reintentos
    p = (await cliente.get(f"/trabajos/{t['id']}/prompts", auth=USER)).json()[0]
    assert p["estado"] == "ERROR"
    assert p["mensajeError"].startswith("OpenAI HTTP 429 (rate_limit_exceeded): Rate limit")


async def test_respuesta_sin_texto_es_error_502(cliente):
    t = (await importar(cliente, "pregunta\nvacía [sin-texto]\n")).json()
    await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)
    await esperar_estado(cliente, t["id"])
    p = (await cliente.get(f"/trabajos/{t['id']}/prompts", auth=USER)).json()[0]
    assert p["mensajeError"] == "OpenAI HTTP 502: la respuesta no contiene texto"


async def test_intervalo_minimo_entre_envios(cliente, fake, monkeypatch):
    """Con un intervalo de 30 ms y 3 tareas, los envíos salen espaciados."""
    t = (await importar(cliente, "pregunta\n" + "\n".join(f"p{i}" for i in range(12)))).json()
    await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)
    await esperar_estado(cliente, t["id"])
    ts = sorted(r["t"] for r in fake.RECIBIDAS)
    assert len(ts) == 12
    assert (ts[-1] - ts[0]) >= 11 * 0.030 * 0.9
