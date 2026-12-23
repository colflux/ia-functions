from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Arquitectura del asistente: app/arquitecturas/<nombre>.yaml. Vacío = actual.
    arquitectura: str = "actual"
    llm_provider: str = "groq"  # groq | cerebras | gemini | ollama | anthropic
    # Proveedores de respaldo, en orden y separados por comas (por ejemplo
    # "groq,gemini"): si el principal no puede atender una llamada, se pasa al
    # siguiente. Los planes gratuitos limitan las peticiones por minuto.
    llm_respaldo: str = ""
    # Precios en USD por millón de tokens, por nombre de modelo:
    # {"modelo": [entrada, salida]}. Sin precio, el costo queda en None.
    precios_llm: dict[str, list[float]] = {}

    # Registro de consumo por llamada al modelo (tabla consumo_llm). Nunca hace
    # fallar una respuesta; false lo apaga sin tocar código.
    consumo_registro: bool = True
    # Origen de las filas: la alerta diaria solo suma «produccion».
    consumo_origen: str = "produccion"
    # Minutos sin mensajes tras los que la siguiente pregunta de un usuario abre
    # otra conversación (conversacion_id).
    consumo_ventana_min: int = 30
    # Umbrales de la alerta diaria (app/scripts/alerta_consumo.py); 0 = sin umbral.
    consumo_umbral_diario_usd: float = 0.0
    consumo_umbral_diario_tokens: int = 0
    # Zona horaria en la que se corta el día de la alerta.
    consumo_zona_horaria: str = "America/Bogota"

    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"

    cerebras_api_key: str = ""
    cerebras_model: str = "gpt-oss-120b"

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-5"

    ollama_base_url: str = "http://ollama:11434"
    ollama_model: str = "llama3.1"

    # JEV, de TypeSafe: clasificador de tema e intención. Solo la necesitan las arquitecturas que
    # lo usan, y la versión de JEV va en su YAML. El juez de la evaluación lee la misma variable.
    typesafe_api_key: str = ""

    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"

    database_url: str = "postgresql://colflux:colflux@db:5432/colflux_ia"

    retrieval_top_k: int = 4
    retrieval_min_score: float = 0.3

    # Servidores MCP registrados: "nombre=url,nombre2=url2". Vacío = el
    # agente corre solo con las tools locales de RAG.
    mcp_servers: str = ""
    # Segundos que se espera a un servidor MCP: al pedirle la lista de herramientas y en cada
    # consulta. El de las consultas va por encima de los 30 s que mcp_server le da al backend.
    mcp_plazo_lista_s: float = Field(10, gt=0)
    mcp_plazo_consulta_s: float = Field(45, gt=0)

    # Backend de COLFLUX: lo usa la subida de archivos para verificar la sesión.
    backend_api_base_url: str = "http://host.docker.internal:8000"

    # Bucket donde se guardan los archivos subidos. Sin nombre, la subida
    # responde que no está disponible.
    bucket_name: str = ""
    bucket_region: str = "us-east-1"
    bucket_access_key_id: str = ""
    bucket_secret_access_key: str = ""
    # Carpeta dentro del bucket para este entorno (p. ej. "lab/"); vacío en producción.
    bucket_prefijo: str = ""
    max_upload_mb: int = 25

    # Modelo con visión que revisa las imágenes subidas (Gemini, con
    # gemini_api_key). Sin clave, la subida de imágenes no está disponible.
    image_model: str = "gemini-3.5-flash-lite"

    # Wiki del proyecto que el asistente usa como fuente. Vacío = no se usa.
    wiki_url: str = "https://colflux.github.io/context/"
    wiki_intervalo_horas: int = 24
    # Lo único que se indexa de la wiki, separado por comas. "/" es la portada
    # (solo esa página). Lo demás ya cargado se retira al sincronizar.
    wiki_secciones: str = "/,conocimiento/,social/,faq/,guias/,institucional/,roles/"

    # Grupos de observación de Telegram: token compartido con el servicio
    # telegram para las rutas internas /grupos. Vacío = desactivado.
    grupos_token: str = ""
    # Días que se guardan los audios de los grupos antes de borrarlos (la
    # transcripción se queda).
    grupos_dias_audio: int = 5

    class Config:
        env_file = ".env"
        # El .env es compartido: también trae variables de docker-compose (puertos, Postgres,
        # Telegram) y de la evaluación (EVAL_API_PUBLICA_URL, JUEZ_MODELO). Fuera de Docker,
        # pydantic-settings rechazaría esas líneas del archivo; se ignoran, como ya pasa con el
        # entorno (una errata en un nombre tampoco avisa: entorno.verificar revisa la llave del bot).
        extra = "ignore"


settings = Settings()


def parsed_mcp_servers() -> dict[str, str]:
    servers = {}
    for entry in settings.mcp_servers.split(","):
        entry = entry.strip()
        if not entry or "=" not in entry:
            continue
        name, url = entry.split("=", 1)
        servers[name.strip()] = url.strip()
    return servers
