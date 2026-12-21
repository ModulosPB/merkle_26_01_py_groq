"""Proceso auxiliar: reclama prompts de un trabajo con K tareas concurrentes.

Uso:  python -m tests.claim_worker <trabajo_id> <k_tareas> <fichero_salida> <inicio_epoch>
Escribe en el fichero un id de prompt reclamado por línea.
"""
import asyncio
import os
import sys
import time

from app import repositorio as repo
from app.db import close_db, init_db, sessionmaker


async def tarea(trabajo_id: int, salida: list[int]) -> None:
    while True:
        async with sessionmaker()() as s:
            fila = await repo.reclamar_siguiente(s, trabajo_id, lease_s=3600)
        if fila is None:
            return
        salida.append(fila.id)
        await asyncio.sleep(0)  # cede el turno para forzar la competencia


async def main() -> None:
    trabajo_id, k, ruta = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
    inicio = float(sys.argv[4])
    init_db(os.environ["DATABASE_URL"], pool_size=k, max_overflow=0)
    # Barrera: todos los procesos empiezan a reclamar a la vez.
    await asyncio.sleep(max(0.0, inicio - time.time()))
    ids: list[int] = []
    await asyncio.gather(*[tarea(trabajo_id, ids) for _ in range(k)])
    await close_db()
    with open(ruta, "w") as f:
        f.write("\n".join(map(str, ids)))


asyncio.run(main())
