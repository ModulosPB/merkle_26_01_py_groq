"""POST /trabajos/{id}/reintentar: vuelve a enviar los prompts con error."""
import asyncio

from tests.conftest import ADMIN, USER
from tests.test_api import esperar_estado, importar

CSV = "pregunta\nbuena\ntransitoria [503-una-vez]\npermanente [401]\n"


async def _trabajo_con_errores(cliente):
    t = (await importar(cliente, CSV)).json()
    await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)
    estado = await esperar_estado(cliente, t["id"])
    assert estado["estado"] == "FINALIZADO_CON_ERRORES"
    return t["id"]


async def _prompts(cliente, tid):
    r = await cliente.get(f"/trabajos/{tid}/prompts", auth=USER)
    return {p["texto"].split()[0]: p for p in r.json()}


def _enviadas(fake, marca):
    return sum(marca in r["input"] for r in fake.RECIBIDAS)


async def test_reintenta_solo_los_errores_transitorios(cliente, fake):
    tid = await _trabajo_con_errores(cliente)
    p = await _prompts(cliente, tid)
    assert p["transitoria"]["estado"] == "ERROR" and "503" in p["transitoria"]["mensajeError"]
    assert p["permanente"]["estado"] == "ERROR" and "401" in p["permanente"]["mensajeError"]

    r = await cliente.post(f"/trabajos/{tid}/reintentar", auth=ADMIN)
    assert r.status_code == 200
    assert r.text == f"Reintento del trabajo {tid} iniciado: 1 prompts"
    await esperar_estado(cliente, tid)

    p = await _prompts(cliente, tid)
    assert p["transitoria"]["estado"] == "COMPLETADO" and p["transitoria"]["mensajeError"] is None
    assert p["permanente"]["estado"] == "ERROR"          # el 401 no se vuelve a enviar
    assert _enviadas(fake, "[401]") == 1
    assert _enviadas(fake, "buena") == 1                  # el completado tampoco
    assert _enviadas(fake, "[503-una-vez]") == 2
    resp = (await cliente.get(f"/trabajos/{tid}/respuestas", auth=USER)).json()
    assert len(resp) == 2                                 # sin respuestas duplicadas
    assert (await cliente.get(f"/trabajos/{tid}", auth=USER)).json()["estado"] == "FINALIZADO_CON_ERRORES"
    assert (await cliente.get(f"/trabajos/{tid}/progreso", auth=USER)).json() == {
        "total": 3, "pendientes": 0, "procesando": 0, "completados": 2, "errores": 1}


async def test_incluir_todos_reintenta_tambien_los_permanentes(cliente, fake):
    tid = await _trabajo_con_errores(cliente)
    r = await cliente.post(f"/trabajos/{tid}/reintentar?incluir=todos", auth=ADMIN)
    assert r.status_code == 200 and r.text.endswith("iniciado: 2 prompts")
    await esperar_estado(cliente, tid)
    assert _enviadas(fake, "[401]") == 2
    assert _enviadas(fake, "[503-una-vez]") == 2
    p = await _prompts(cliente, tid)
    assert p["transitoria"]["estado"] == "COMPLETADO" and p["permanente"]["estado"] == "ERROR"


async def test_se_puede_reintentar_varias_veces(cliente):
    tid = await _trabajo_con_errores(cliente)
    assert (await cliente.post(f"/trabajos/{tid}/reintentar", auth=ADMIN)).status_code == 200
    await esperar_estado(cliente, tid)
    # ya solo queda el 401: nada transitorio que reintentar...
    r = await cliente.post(f"/trabajos/{tid}/reintentar", auth=ADMIN)
    assert r.status_code == 409 and "incluir=todos" in r.json()["mensaje"]
    # ...pero con todos sí
    assert (await cliente.post(f"/trabajos/{tid}/reintentar?incluir=todos", auth=ADMIN)).status_code == 200
    await esperar_estado(cliente, tid)


async def test_sin_errores_transitorios_409_y_no_cambia_nada(cliente):
    t = (await importar(cliente, "pregunta\nsolo [401]\n")).json()
    await cliente.post(f"/trabajos/{t['id']}/procesar", auth=ADMIN)
    await esperar_estado(cliente, t["id"])
    r = await cliente.post(f"/trabajos/{t['id']}/reintentar", auth=ADMIN)
    assert r.status_code == 409
    assert (await cliente.get(f"/trabajos/{t['id']}", auth=USER)).json()["estado"] == "FINALIZADO_CON_ERRORES"
    p = (await cliente.get(f"/trabajos/{t['id']}/prompts", auth=USER)).json()[0]
    assert p["estado"] == "ERROR" and "401" in p["mensajeError"]


async def test_solo_trabajos_finalizados_con_errores(cliente):
    pendiente = (await importar(cliente, "pregunta\nuna\n")).json()
    r = await cliente.post(f"/trabajos/{pendiente['id']}/reintentar", auth=ADMIN)
    assert r.status_code == 409 and "PENDIENTE" in r.json()["mensaje"]

    await cliente.post(f"/trabajos/{pendiente['id']}/procesar", auth=ADMIN)
    await esperar_estado(cliente, pendiente["id"])  # FINALIZADO
    r = await cliente.post(f"/trabajos/{pendiente['id']}/reintentar", auth=ADMIN)
    assert r.status_code == 409 and "FINALIZADO" in r.json()["mensaje"]


async def test_404_403_401_y_parametro_invalido(cliente):
    assert (await cliente.post("/trabajos/99999/reintentar", auth=ADMIN)).status_code == 404
    tid = await _trabajo_con_errores(cliente)
    assert (await cliente.post(f"/trabajos/{tid}/reintentar", auth=USER)).status_code == 403
    assert (await cliente.post(f"/trabajos/{tid}/reintentar")).status_code == 401
    r = await cliente.post(f"/trabajos/{tid}/reintentar?incluir=cualquiera", auth=ADMIN)
    assert r.status_code == 400
    # nada cambió con las peticiones rechazadas
    assert (await cliente.get(f"/trabajos/{tid}", auth=USER)).json()["estado"] == "FINALIZADO_CON_ERRORES"


async def test_dos_reintentos_simultaneos_solo_uno_gana(cliente, fake):
    tid = await _trabajo_con_errores(cliente)
    r1, r2 = await asyncio.gather(
        cliente.post(f"/trabajos/{tid}/reintentar?incluir=todos", auth=ADMIN),
        cliente.post(f"/trabajos/{tid}/reintentar?incluir=todos", auth=ADMIN),
    )
    assert sorted([r1.status_code, r2.status_code]) == [200, 409]
    await esperar_estado(cliente, tid)
    assert _enviadas(fake, "[401]") == 2                  # se reenvió una sola vez


async def test_error_de_conexion_y_5xx_son_transitorios_y_cortada_no():
    from app.groq_client import PREFIJO_ERROR
    import re

    patron = "^" + PREFIJO_ERROR + " (429|5[0-9][0-9])[ :]"
    for msg in (f"{PREFIJO_ERROR} 429 (rate_limit_exceeded): x", f"{PREFIJO_ERROR} 503: y",
                f"{PREFIJO_ERROR} 502: la respuesta no contiene texto"):
        assert re.search(patron, msg), msg
    for msg in (f"{PREFIJO_ERROR} 401 (invalid_api_key): x", f"{PREFIJO_ERROR} 404: m",
                f"{PREFIJO_ERROR} 400 (x): y", f"{PREFIJO_ERROR} 4290: z"):
        assert not re.search(patron, msg), msg
