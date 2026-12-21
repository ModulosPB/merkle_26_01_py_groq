"""Control de velocidad COMPARTIDO entre todos los procesos (equivale a RateLimiterService).

En Java era un `synchronized` dentro de un único proceso. Aquí el estado vive
en una fila de PostgreSQL (rate_limiter.id = 1) y se usa SIEMPRE el reloj de la
base de datos, así que da igual cuántos procesos o máquinas haya ni que sus
relojes difieran.

Funcionamiento: cada petición RESERVA el siguiente hueco con un UPDATE atómico
(la fila se bloquea unos microsegundos, por lo que las reservas se serializan):

    hueco = max(proximo_envio, ahora)
    proximo_envio = hueco + intervalo

y después duerme (fuera de la base de datos) hasta su hueco. Resultado: dos
envíos cualesquiera, de cualquier proceso, quedan separados al menos `intervalo`.
"""
import asyncio

from sqlalchemy import text

from app.db import sessionmaker

_RESERVAR = text(
    """
    UPDATE rate_limiter
       SET proximo_envio = GREATEST(proximo_envio, clock_timestamp())
                           + make_interval(secs => :intervalo)
     WHERE id = 1
 RETURNING EXTRACT(EPOCH FROM (proximo_envio
                               - make_interval(secs => :intervalo)
                               - clock_timestamp())) AS espera
    """
)

_PENALIZAR = text(
    """
    UPDATE rate_limiter
       SET proximo_envio = GREATEST(proximo_envio,
                                    clock_timestamp() + make_interval(secs => :segundos))
     WHERE id = 1
    """
)


class LimitadorTurnos:
    def __init__(self, intervalo_ms: int):
        self._intervalo = intervalo_ms / 1000.0

    async def reservar(self) -> float:
        """Reserva un hueco y devuelve los segundos que hay que esperar."""
        async with sessionmaker()() as session:
            fila = (await session.execute(_RESERVAR, {"intervalo": self._intervalo})).one()
            await session.commit()
        return max(0.0, float(fila.espera))

    async def penalizar(self, segundos: float) -> None:
        """Retrasa el próximo envío de TODOS los procesos al menos `segundos`.

        Se usa tras un 429: Groq limita por organización y por minuto, así que mientras
        una tarea espera su `retry-after` ninguna otra debe seguir gastando cuota.
        """
        async with sessionmaker()() as session:
            await session.execute(_PENALIZAR, {"segundos": max(0.0, segundos)})
            await session.commit()

    async def esperar_turno(self) -> None:
        espera = await self.reservar()
        if espera > 0:
            await asyncio.sleep(espera)
