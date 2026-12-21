"""Procesamiento de prompts (equivale a ProcesamientoService + ProcesamientoPrompt).

Cada trabajo se procesa con N tareas asyncio dentro del proceso que recibió
`POST /trabajos/{id}/procesar`. Las tareas se coordinan con el resto de
procesos únicamente a través de PostgreSQL:

  * reclamar un prompt  -> FOR UPDATE SKIP LOCKED   (nunca dos veces el mismo)
  * esperar turno       -> limitador compartido     (separación mínima global)

Si un proceso muere a mitad de un trabajo, otro lo adopta (ver `vigilar`):
los prompts que dejó en PROCESANDO vuelven a poder reclamarse cuando vence
su `lease`.
"""
import asyncio
import logging

from app import repositorio as repo
from app.config import Settings
from app.db import sessionmaker
from app.errors import GroqError
from app.limitador import LimitadorTurnos
from app.groq_client import ClienteGroq

log = logging.getLogger("procesamientoia")


class Procesador:
    def __init__(self, settings: Settings, groq: ClienteGroq, limitador: LimitadorTurnos):
        self._s = settings
        self._groq = groq
        self._limitador = limitador
        self._tareas: dict[int, set[asyncio.Task]] = {}

    # ------------------------------------------------------------------ API
    def iniciar(self, trabajo_id: int) -> None:
        """Lanza las tareas procesadoras de un trabajo (no bloquea).

        Completa hasta `procesamiento_numero_tareas` tareas VIVAS: si este proceso ya lo
        atiende con todas, no hace nada; si quedan algunas terminándose (p. ej. al
        reintentar justo después de acabar), arranca las que faltan.
        """
        tareas = self._tareas.setdefault(trabajo_id, set())
        vivas = {t for t in tareas if not t.done()}
        for i in range(len(vivas), self._s.procesamiento_numero_tareas):
            nombre = f"trabajo-{trabajo_id}/procesador-{i + 1}"
            if any(t.get_name() == nombre for t in vivas):
                nombre += "b"
            t = asyncio.create_task(self._procesador(trabajo_id, nombre), name=nombre)
            tareas.add(t)
            t.add_done_callback(lambda t, tid=trabajo_id: self._terminada(tid, t))

    async def detener(self) -> None:
        """Parada ordenada: cancela las tareas; cada una libera su prompt en curso."""
        todas = [t for ts in self._tareas.values() for t in ts]
        for t in todas:
            t.cancel()
        await asyncio.gather(*todas, return_exceptions=True)

    async def vigilar(self) -> None:
        """Adopta trabajos huérfanos (su proceso original cayó)."""
        while True:
            try:
                await asyncio.sleep(self._s.adopcion_intervalo_segundos)
                async with sessionmaker()() as s:
                    ids = await repo.buscar_trabajos_huerfanos(
                        s,
                        self._s.adopcion_inactividad_segundos,
                        self._s.prompt_lease_segundos,
                    )
                for trabajo_id in ids:
                    log.warning("Adoptando el trabajo huérfano %s", trabajo_id)
                    self.iniciar(trabajo_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Error en la vigilancia de trabajos huérfanos")

    # ------------------------------------------------------------- interno
    def _terminada(self, trabajo_id: int, tarea: asyncio.Task) -> None:
        tareas = self._tareas.get(trabajo_id)
        if tareas is not None:
            tareas.discard(tarea)
            if not tareas:
                del self._tareas[trabajo_id]

    async def _procesador(self, trabajo_id: int, nombre: str) -> None:
        fallos_seguidos = 0
        while True:
            try:
                async with sessionmaker()() as s:
                    fila = await repo.reclamar_siguiente(
                        s, trabajo_id, self._s.prompt_lease_segundos
                    )
                if fila is None:
                    log.info("%s - No quedan prompts. Finaliza.", nombre)
                    return
                log.info("%s - Prompt obtenido: %s", nombre, fila.id)
                await self._procesar_prompt(nombre, fila.id, fila.texto)
                fallos_seguidos = 0
            except asyncio.CancelledError:
                raise
            except Exception:
                # Fallo de base de datos u otro imprevisto: se reintenta con espera;
                # si persiste, la tarea termina y el prompt vencerá por lease.
                fallos_seguidos += 1
                log.exception("%s - Error inesperado (%s)", nombre, fallos_seguidos)
                if fallos_seguidos >= 5:
                    return
                await asyncio.sleep(min(2**fallos_seguidos, 30))

    async def _procesar_prompt(self, nombre: str, prompt_id: int, texto: str) -> None:
        """Un prompt: turno -> Groq -> guardar. Reintenta SOLO ante 429 (respetando retry-after)."""
        reintentos = 0
        espera = self._s.groq_espera_reintento_ms / 1000.0
        try:
            while True:
                await self._limitador.esperar_turno()  # antes de CADA intento
                try:
                    log.info("%s - Envía petición (prompt %s)", nombre, prompt_id)
                    respuesta = await self._groq.enviar_prompt(texto)
                except GroqError as e:
                    if e.codigo_http == 429 and reintentos < self._s.groq_max_reintentos:
                        # Groq indica cuánto esperar (retry-after); si no, 2 s, 4 s, 8 s...
                        pausa = e.retry_after if e.retry_after is not None else espera
                        if pausa <= self._s.groq_espera_maxima_segundos:
                            # Pausa COMPARTIDA: el limitador retrasa a todas las tareas y
                            # procesos; esperar_turno() (arriba) dormirá lo necesario.
                            await self._limitador.penalizar(pausa)
                            reintentos += 1
                            espera *= 2
                            continue
                    await self._terminar(prompt_id, error=str(e))
                    return
                await self._terminar(prompt_id, texto=respuesta)
                return
        except asyncio.CancelledError:
            # Parada del proceso: devolvemos el prompt a la cola.
            await asyncio.shield(self._liberar(prompt_id))
            raise

    @staticmethod
    async def _terminar(prompt_id: int, texto: str | None = None, error: str | None = None):
        async with sessionmaker()() as s:
            if error is not None:
                await repo.marcar_error(s, prompt_id, error)
            else:
                await repo.guardar_respuesta(s, prompt_id, texto or "")

    @staticmethod
    async def _liberar(prompt_id: int) -> None:
        try:
            async with sessionmaker()() as s:
                await repo.liberar_prompt(s, prompt_id)
        except Exception:
            log.exception("No se pudo liberar el prompt %s", prompt_id)
