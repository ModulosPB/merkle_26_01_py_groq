"""Configuración de la aplicación (variables de entorno o fichero .env).

Equivale a application.properties de la versión Java (que usaba OpenAI;
aquí el proveedor es Groq y las propiedades openai.* pasan a GROQ_*):

    openai.api-key            -> GROQ_API_KEY
    openai.model              -> GROQ_MODEL
    openai.url                -> GROQ_URL
    openai.intervalo-ms       -> GROQ_INTERVALO_MS
    openai.max-reintentos     -> GROQ_MAX_REINTENTOS
    openai.espera-reintento-ms-> GROQ_ESPERA_REINTENTO_MS
    procesamiento.numero-hilos-> PROCESAMIENTO_NUMERO_TAREAS
    cors.allowed-origins      -> CORS_ALLOWED_ORIGINS
    app.security.admin.password -> ADMIN_PASSWORD
    app.security.user.password  -> USER_PASSWORD
"""
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Base de datos -----------------------------------------------------
    database_url: str

    # --- Groq ------------------------------------------------------------
    groq_api_key: str
    # llama-3.3-70b-versatile se apagó el 16/08/2026; Groq recomienda este como sustituto.
    groq_model: str = "openai/gpt-oss-120b"
    groq_url: str = "https://api.groq.com/openai/v1/chat/completions"
    # Separación mínima ENTRE ENVÍOS, compartida por todos los procesos.
    # 8000 ms = 7,5 peticiones/min. El plan gratuito de Groq permite 10/min y 8.000 tokens/min
    # por modelo; con ~700 tokens por respuesta, enviar más deprisa agota los tokens antes
    # que las peticiones (consulta tus límites en console.groq.com/settings/limits).
    groq_intervalo_ms: int = 8000
    groq_max_reintentos: int = 5
    # Espera inicial ante un 429 SIN cabecera retry-after (se duplica en cada reintento).
    groq_espera_reintento_ms: int = 2000
    # Si Groq pide esperar más que esto (p. ej. cuota diaria agotada), no se reintenta:
    # el prompt queda en ERROR con el mensaje de Groq.
    groq_espera_maxima_segundos: float = 60.0
    groq_timeout_segundos: float = 60.0
    # Esfuerzo de razonamiento que se envía a Groq (reasoning_effort). Con "low" los
    # modelos de razonamiento gastan menos tokens, que en el plan gratuito (8K tokens/min)
    # es el límite que más pesa. Vacío = no se envía (se usa el valor por defecto del modelo).
    # gpt-oss admite low|medium|high; Qwen3.8 también none|default. Un modelo que no
    # soporte el parámetro responderá 400: en ese caso déjalo vacío.
    groq_reasoning_effort: str = "low"
    # Tope de tokens de salida (max_completion_tokens; incluye los de razonamiento). Groq
    # comprueba el límite por minuto ANTES de procesar, con una estimación de lo que va a
    # gastar la petición: un tope bajo evita rechazos 429 innecesarios. 0 = no se envía.
    # Si una respuesta se corta, se guarda con un aviso al final.
    groq_max_tokens: int = 1024

    # --- Procesamiento -----------------------------------------------------
    # Tareas asyncio que procesan un trabajo EN CADA PROCESO que lo ejecuta
    # (equivale a procesamiento.numero-hilos).
    procesamiento_numero_tareas: int = 4
    # Un prompt PROCESANDO más antiguo que esto se considera abandonado
    # (el proceso que lo tenía ha caído) y vuelve a poder reclamarse.
    prompt_lease_segundos: int = 600
    # Un trabajo PROCESANDO sin ningún prompt reclamado en este tiempo y con
    # trabajo pendiente se considera huérfano y lo adopta otro proceso.
    adopcion_inactividad_segundos: int = 120
    adopcion_intervalo_segundos: int = 30

    # --- Seguridad ---------------------------------------------------------
    admin_password: str
    user_password: str
    cors_allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # --- Entornos de clase (todos opcionales; por defecto no cambian nada) ---
    # Máximo de preguntas por CSV importado (0 = sin límite). Acota el gasto en Groq.
    max_preguntas_csv: int = 0
    # Si la base de datos está vacía, carga trabajos de ejemplo en cada estado
    # (no llaman a Groq) para poder diseñar la interfaz sin procesar nada.
    cargar_datos_demo: bool = False
    # Vigilancia que adopta trabajos huérfanos. Desactívala en un único contenedor
    # de pruebas: un trabajo PROCESANDO de ejemplo no debe reanudarse solo.
    adopcion_activa: bool = True

    # --- Varios ------------------------------------------------------------
    db_pool_size: int = 5
    db_max_overflow: int = 5
    habilitar_docs: bool = False  # /docs de Swagger (sin autenticación)

    @field_validator("groq_reasoning_effort")
    @classmethod
    def _validar_esfuerzo(cls, v: str) -> str:
        v = v.strip().lower()
        permitidos = {"", "none", "default", "low", "medium", "high", "xhigh"}
        if v not in permitidos:
            raise ValueError(
                "GROQ_REASONING_EFFORT debe ser uno de: "
                + ", ".join(repr(p) for p in sorted(permitidos))
            )
        return v

    @field_validator("database_url")
    @classmethod
    def _normalizar_url(cls, v: str) -> str:
        # Aceptamos postgresql://... y lo pasamos al driver psycopg 3.
        if v.startswith("postgresql://"):
            return "postgresql+psycopg://" + v[len("postgresql://"):]
        if v.startswith("postgres://"):
            return "postgresql+psycopg://" + v[len("postgres://"):]
        return v

    @property
    def origenes(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
