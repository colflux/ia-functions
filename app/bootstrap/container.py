"""Composition root: el único lugar que conoce todas las implementaciones
concretas y decide, según config.py, cuál usar detrás de cada puerto."""

import sys
from functools import lru_cache

from app.adapters.auth.backend_user_directory import BackendUserDirectory
from app.adapters.backend.data_model import BackendDataModel
from app.adapters.embeddings.sentence_transformers_provider import SentenceTransformersProvider
from app.adapters.llm.anthropic import AnthropicProvider
from app.adapters.llm.cerebras import CerebrasProvider
from app.adapters.llm.failover import FailoverProvider
from app.adapters.llm.gemini import GeminiProvider
from app.adapters.llm.groq import GroqProvider
from app.adapters.llm.ollama import OllamaProvider
from app.adapters.llm.registro_consumo import LLMConConsumo
from app.adapters.persistence.postgres_consumo_repo import PostgresConsumoRepository
from app.adapters.persistence.postgres_conversation_repo import PostgresConversationRepository
from app.adapters.storage.lightsail_bucket import LightsailBucket
from app.adapters.tools.archivos_subidos_tool_provider import ArchivosSubidosToolProvider
from app.adapters.tools.mediciones_chat_tool_provider import MedicionesChatToolProvider
from app.adapters.tools.observaciones_grupo_tool_provider import ObservacionesGrupoToolProvider
from app.domain.services.observaciones_grupo import ObservacionesGrupo
from app.adapters.tools.mcp_tool_provider import McpToolProvider
from app.adapters.tools.rag_tool_provider import RagToolProvider
from app.adapters.vectorstore.pgvector_store import PgVectorStore
from app.adapters.web.descarga_publica import descargar
from app.adapters.vision.gemini_vision import GeminiVision
from app.config import parsed_mcp_servers, settings
from app.domain.ports.llm_provider import LLMProvider
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.carga_documentos import CargaDocumentos
from app.domain.services.consumo import AsignadorConversaciones
from app.domain.services.depuracion import DepuradorArchivos
from app.domain.services.descargas import Descargas
from app.domain.services.filtro_descripciones import FiltroDescripciones
from app.domain.services.reglas_diccionario import ReglasDiccionario
from app.domain.services.rag_service import RagService
from app.domain.services.tool_registry import ToolRegistry
from app.domain.services.tool_router import ToolRouter
from app.domain.services.validacion_datos import ValidadorDatos
from app.domain.services.wiki import SincronizadorWiki


PROVEEDORES_LLM = {
    "cerebras": CerebrasProvider,
    "groq": GroqProvider,
    "gemini": GeminiProvider,
    "ollama": OllamaProvider,
    "anthropic": AnthropicProvider,
}


@lru_cache
def get_llm_provider() -> LLMProvider:
    """El proveedor principal (LLM_PROVIDER) y, detrás, los de respaldo
    (LLM_RESPALDO): si uno no puede atender una llamada, se pasa al siguiente."""
    nombres = [settings.llm_provider, *settings.llm_respaldo.split(",")]
    nombres = list(dict.fromkeys(n.strip().lower() for n in nombres if n.strip()))
    desconocidos = [n for n in nombres if n not in PROVEEDORES_LLM]
    if desconocidos:
        raise ValueError(f"Proveedor de modelo desconocido: {', '.join(desconocidos)}")
    return FailoverProvider([PROVEEDORES_LLM[n]() for n in nombres])


@lru_cache
def get_consumo_repository() -> PostgresConsumoRepository:
    return PostgresConsumoRepository()


@lru_cache
def get_asignador_conversaciones() -> AsignadorConversaciones:
    return AsignadorConversaciones(get_consumo_repository(), settings.consumo_ventana_min)


def llm_para(componente: str) -> LLMProvider:
    """El proveedor de get_llm_provider() con el registro de consumo de ese componente
    encima (orquestador, carga_documentos, filtro_descripciones, validacion_datos).
    Lee get_llm_provider en cada llamada: el ejecutor de la evaluación lo sustituye por
    su medidor y así el consumo queda por fuera del medidor, que anota cada llamada una vez."""
    llm = get_llm_provider()
    if not settings.consumo_registro:
        return llm
    return LLMConConsumo(llm, componente, get_consumo_repository(), settings.consumo_origen)


@lru_cache
def get_embedding_provider() -> SentenceTransformersProvider:
    """Una sola instancia: el modelo ocupa 1,2 GB y lo comparten el RAG y el
    enrutador de herramientas."""
    return SentenceTransformersProvider(settings.embedding_model)


@lru_cache
def get_rag_service() -> RagService:
    embeddings = get_embedding_provider()
    vector_store = PgVectorStore()
    return RagService(embeddings, vector_store)


@lru_cache
def get_tool_registry() -> ToolRegistry:
    return armar_tool_registry()


def armar_tool_registry(top_k: int | None = None, min_score: float | None = None) -> ToolRegistry:
    """Las herramientas del agente. Sin argumentos: la configuración de producción
    (RETRIEVAL_TOP_K, RETRIEVAL_MIN_SCORE). La evaluación pasa los suyos por corrida."""
    providers = [
        RagToolProvider(get_rag_service(), settings.retrieval_top_k if top_k is None else top_k,
                        settings.retrieval_min_score if min_score is None else min_score,
                        get_depurador(), get_wiki()),
        ArchivosSubidosToolProvider(PgVectorStore(), get_depurador()),
        MedicionesChatToolProvider(BackendUserDirectory(settings.backend_api_base_url),
                                   BackendDataModel(settings.backend_api_base_url)),
        ObservacionesGrupoToolProvider(get_observaciones_grupo(),
                                       BackendUserDirectory(settings.backend_api_base_url)),
    ]
    for name, url in parsed_mcp_servers().items():
        try:
            providers.append(McpToolProvider(url))
        except Exception as exc:
            # Degradación controlada: si un servidor MCP no responde (o no
            # está desplegado todavía), el agente sigue funcionando solo
            # con RAG en vez de caerse.
            print(f"[mcp] no se pudo conectar a '{name}' ({url}): {exc}", file=sys.stderr)
    return ToolRegistry(providers)


@lru_cache
def get_conversation_repository() -> PostgresConversationRepository:
    return PostgresConversationRepository()


@lru_cache
def get_orchestrator() -> AgentOrchestrator:
    return armar_orquestador()


def armar_orquestador(tools: ToolRegistry | None = None, system_prompt: str | None = None) -> AgentOrchestrator:
    """El orquestador de /chat. Sin argumentos es el de producción; la evaluación inyecta
    el prompt y las herramientas (con su top_k) de la corrida sin tocar /chat."""
    return AgentOrchestrator(llm_para("orquestador"), tools or get_tool_registry(),
                             get_conversation_repository(),
                             ToolRouter(get_embedding_provider()),
                             ReglasDiccionario(PgVectorStore()),
                             get_descargas(), system_prompt=system_prompt)


@lru_cache
def get_almacen() -> LightsailBucket | None:
    if not settings.bucket_name:
        return None
    return LightsailBucket(
        settings.bucket_name,
        settings.bucket_region,
        settings.bucket_access_key_id,
        settings.bucket_secret_access_key,
        settings.bucket_prefijo,
    )


@lru_cache
def get_depurador() -> DepuradorArchivos:
    return DepuradorArchivos(PgVectorStore(), get_almacen())


@lru_cache
def get_wiki() -> SincronizadorWiki | None:
    if not settings.wiki_url:
        return None
    return SincronizadorWiki(get_rag_service(), PgVectorStore(), settings.wiki_url, descargar,
                             settings.wiki_intervalo_horas * 3600)


@lru_cache
def get_observaciones_grupo() -> ObservacionesGrupo:
    return ObservacionesGrupo()


@lru_cache
def get_descargas() -> Descargas:
    return Descargas(get_almacen())


@lru_cache
def get_carga_documentos() -> CargaDocumentos:
    almacen = get_almacen()
    return CargaDocumentos(
        usuarios=BackendUserDirectory(settings.backend_api_base_url),
        almacen=almacen,
        llm=llm_para("carga_documentos"),
        rag=get_rag_service(),
        validador=ValidadorDatos(llm_para("validacion_datos"), BackendDataModel(settings.backend_api_base_url)),
        modelo=BackendDataModel(settings.backend_api_base_url),
        herramientas=get_tool_registry(),
        revisor_imagenes=(
            GeminiVision(settings.gemini_api_key, settings.image_model)
            if settings.gemini_api_key else None
        ),
        max_bytes=settings.max_upload_mb * 1024 * 1024,
    )


@lru_cache
def get_filtro_descripciones() -> FiltroDescripciones:
    """Filtro de las descripciones de los grupos de Telegram (rutas /grupos)."""
    return FiltroDescripciones(llm_para("filtro_descripciones"))
