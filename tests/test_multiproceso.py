"""Pruebas con PROCESOS REALES de uvicorn compartiendo la misma base de datos.

Demuestran que no hay nada en memoria de lo que dependa la corrección:
  * dos procesos nunca reclaman el mismo prompt (SKIP LOCKED),
  * el limitador de velocidad se comparte entre procesos,
  * un trabajo solo puede arrancarse una vez aunque lleguen peticiones a
    procesos distintos,
  * si un proceso cae a mitad (kill -9), otro adopta el trabajo y lo termina.
"""
import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.conftest import ADMIN, RAIZ, URL_BD, USER

pytestmark = pytest.mark.multiproceso

PUERTO_FAKE = 9101
PUERTO_A, PUERTO_B = 8101, 8102
INTERVALO_MS = 300


def _esperar_puerto(url: str, t: float = 30) -> None:
    fin = time.time() + t
    while time.time() < fin:
        try:
            httpx.get(url, timeout=1)
            return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise RuntimeError(f"No arrancó {url}")


def _lanzar(args: list[str], env: dict, log: Path) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", *args],
        cwd=RAIZ,
        env={**os.environ, **env},
        stdout=open(log, "w"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )


@pytest.fixture
def entorno(tmp_path):
    """Groq simulado + (bajo demanda) procesos de la API."""
    log_fake = tmp_path / "fake.jsonl"
    procesos: dict[str, subprocess.Popen] = {}

    procesos["fake"] = _lanzar(
        ["uvicorn", "tests.fake_groq:app", "--port", str(PUERTO_FAKE), "--log-level", "warning"],
        {"FAKE_LOG": str(log_fake)},
        tmp_path / "fake.log",
    )
    _esperar_puerto(f"http://127.0.0.1:{PUERTO_FAKE}/docs")

    env_api = {
        "DATABASE_URL": URL_BD,
        "GROQ_API_KEY": "sk-test",
        "GROQ_URL": f"http://127.0.0.1:{PUERTO_FAKE}/openai/v1/chat/completions",
        "GROQ_INTERVALO_MS": str(INTERVALO_MS),
        "GROQ_ESPERA_REINTENTO_MS": "100",
        "ADMIN_PASSWORD": "admin-pass",
        "USER_PASSWORD": "user-pass",
        "PROCESAMIENTO_NUMERO_TAREAS": "3",
        # Plazos cortos para poder probar la recuperación en segundos:
        "PROMPT_LEASE_SEGUNDOS": "4",
        "ADOPCION_INACTIVIDAD_SEGUNDOS": "3",
        "ADOPCION_INTERVALO_SEGUNDOS": "1",
    }

    def arrancar(nombre: str, puerto: int) -> str:
        procesos[nombre] = _lanzar(
            ["uvicorn", "app.main:app", "--port", str(puerto), "--log-level", "warning"],
            env_api,
            tmp_path / f"{nombre}.log",
        )
        base = f"http://127.0.0.1:{puerto}"
        _esperar_puerto(f"{base}/auth/me")
        return base

    def peticiones_fake() -> list[dict]:
        if not log_fake.exists():
            return []
        return [json.loads(x) for x in log_fake.read_text().splitlines() if x.strip()]

    yield type("Entorno", (), {
        "arrancar": staticmethod(arrancar),
        "procesos": procesos,
        "peticiones": staticmethod(peticiones_fake),
        "tmp": tmp_path,
    })

    for p in procesos.values():
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()


async def _importar(c: httpx.AsyncClient, base: str, n: int, nombre="t") -> int:
    csv = "pregunta\n" + "\n".join(f"{nombre}-{i}" for i in range(n)) + "\n"
    r = await c.post(f"{base}/trabajos/importar", data={"nombre": nombre},
                     files={"fichero": ("a.csv", csv.encode())}, auth=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _esperar_fin(c, base, trabajo_id, t=60):
    fin = time.time() + t
    while time.time() < fin:
        e = (await c.get(f"{base}/trabajos/{trabajo_id}", auth=USER)).json()["estado"]
        if e in ("FINALIZADO", "FINALIZADO_CON_ERRORES"):
            return e
        await asyncio.sleep(0.2)
    raise AssertionError(f"El trabajo {trabajo_id} no terminó")


# ---------------------------------------------------------------------------
def test_reclamar_prompts_desde_dos_procesos_nunca_duplica(tmp_path):
    """16 tareas concurrentes repartidas en 2 procesos sobre 1000 prompts."""
    from sqlalchemy import create_engine, text

    eng = create_engine(URL_BD)
    with eng.begin() as c:
        tid = c.execute(text(
            "INSERT INTO trabajo (nombre, fecha_creacion, estado) "
            "VALUES ('x', now(), 'PROCESANDO') RETURNING id")).scalar_one()
        c.execute(text(
            "INSERT INTO prompt (texto, estado, trabajo_id) "
            "SELECT 'p' || g, 'PENDIENTE', :t FROM generate_series(1, 1000) g"), {"t": tid})
    env = {**os.environ, "DATABASE_URL": URL_BD}
    salidas = [tmp_path / "a.txt", tmp_path / "b.txt"]
    inicio = time.time() + 3  # barrera común: los dos procesos arrancan a la vez
    procs = [
        subprocess.Popen([sys.executable, "-m", "tests.claim_worker", str(tid), "8", str(s),
                          str(inicio)], cwd=RAIZ, env=env)
        for s in salidas
    ]
    assert [p.wait(timeout=60) for p in procs] == [0, 0]
    a = [int(x) for x in salidas[0].read_text().split()]
    b = [int(x) for x in salidas[1].read_text().split()]
    assert len(a) + len(b) == 1000
    assert len(set(a) | set(b)) == 1000           # ninguno repetido ni perdido
    assert a and b                               # los dos procesos trabajaron
    with eng.connect() as c:
        assert c.execute(text(
            "SELECT count(*) FROM prompt WHERE trabajo_id=:t AND estado='PROCESANDO'"),
            {"t": tid}).scalar_one() == 1000
    eng.dispose()


async def test_arranque_simultaneo_en_dos_procesos_solo_uno_gana(entorno):
    a = entorno.arrancar("a", PUERTO_A)
    b = entorno.arrancar("b", PUERTO_B)
    async with httpx.AsyncClient(timeout=30) as c:
        tid = await _importar(c, a, 6, "ronda0")
        for ronda in range(1, 4):  # varias rondas con trabajos nuevos
            rs = await asyncio.gather(
                c.post(f"{a}/trabajos/{tid}/procesar", auth=ADMIN),
                c.post(f"{b}/trabajos/{tid}/procesar", auth=ADMIN),
                c.post(f"{a}/trabajos/{tid}/procesar", auth=ADMIN),
                c.post(f"{b}/trabajos/{tid}/procesar", auth=ADMIN),
            )
            assert sorted(r.status_code for r in rs) == [200, 409, 409, 409]
            assert await _esperar_fin(c, a, tid) == "FINALIZADO"
            tid = await _importar(c, b, 4, f"ronda{ronda}")
    # Cada prompt se envió exactamente una vez (6 + 4 + 4; el último import no se procesa)
    textos = [p["input"] for p in entorno.peticiones()]
    assert len(textos) == len(set(textos)) == 6 + 4 + 4


async def test_limitador_compartido_entre_procesos(entorno):
    """Dos trabajos en dos procesos distintos: los envíos salen espaciados IGUAL."""
    a = entorno.arrancar("a", PUERTO_A)
    b = entorno.arrancar("b", PUERTO_B)
    async with httpx.AsyncClient(timeout=30) as c:
        ta = await _importar(c, a, 8, "ta")
        tb = await _importar(c, b, 8, "tb")
        await asyncio.gather(
            c.post(f"{a}/trabajos/{ta}/procesar", auth=ADMIN),
            c.post(f"{b}/trabajos/{tb}/procesar", auth=ADMIN),
        )
        assert await _esperar_fin(c, a, ta) == "FINALIZADO"
        assert await _esperar_fin(c, b, tb) == "FINALIZADO"
        for base, tid in ((a, ta), (b, tb)):
            resp = (await c.get(f"{base}/trabajos/{tid}/respuestas", auth=USER)).json()
            assert len(resp) == 8

    reqs = sorted(entorno.peticiones(), key=lambda r: r["t"])
    assert len(reqs) == 16
    huecos = [y["t"] - x["t"] for x, y in zip(reqs, reqs[1:])]
    esperado = INTERVALO_MS / 1000
    # Con 6 tareas en 2 procesos y SIN limitador compartido habría ráfagas de huecos ~0.
    assert min(huecos) >= esperado * 0.6, f"hueco mínimo {min(huecos):.3f}s"
    assert (reqs[-1]["t"] - reqs[0]["t"]) >= 15 * esperado * 0.9


async def test_si_un_proceso_cae_otro_adopta_el_trabajo(entorno):
    a = entorno.arrancar("a", PUERTO_A)
    b = entorno.arrancar("b", PUERTO_B)
    async with httpx.AsyncClient(timeout=30) as c:
        tid = await _importar(c, a, 14)
        assert (await c.post(f"{a}/trabajos/{tid}/procesar", auth=ADMIN)).status_code == 200
        await asyncio.sleep(1.5)  # el proceso A ya tiene prompts a medias

        p = (await c.get(f"{a}/trabajos/{tid}/progreso", auth=USER)).json()
        assert 0 < p["completados"] < 14, p
        os.killpg(entorno.procesos["a"].pid, signal.SIGKILL)  # caída brusca de A

        # Nadie más procesa hasta que B detecte el abandono y lo adopte.
        assert await _esperar_fin(c, b, tid, t=60) == "FINALIZADO"

        prompts = (await c.get(f"{b}/trabajos/{tid}/prompts", auth=USER)).json()
        assert {x["estado"] for x in prompts} == {"COMPLETADO"}
        resp = (await c.get(f"{b}/trabajos/{tid}/respuestas", auth=USER)).json()
        assert len(resp) == 14
        assert len({x["promptId"] for x in resp}) == 14   # una respuesta por prompt
    # Con kill -9 puede reenviarse algún prompt (al menos una vez), pero ninguno se pierde.
    textos = {p["input"] for p in entorno.peticiones()}
    assert len(textos) == 14
