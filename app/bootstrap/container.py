"""Composition root: el único lugar que conoce todas las implementaciones
concretas y decide, según config.py, cuál usar detrás de cada puerto."""

import hashlib
import logging
import threading
import time
from functools import lru_cache

from app.adapters.arquitectura.cargador import (
    CARPETA, HERRAMIENTAS, PROMPTS, arquitecturas_disponibles, cargar_arquitectura,
)
from app.adapters.auth.backend_user_directory import BackendUserDirectory
from app.adapters.backend.data_model import BackendDataModel
from app.adapters.clasificacion.consumo import ClasificadorConConsumo
from app.adapters.clasificacion.jev import ClasificadorJev, falta_llave
from app.adapters.embeddings.sentence_transformers_provider import SentenceTransformersProvider
from app.adapters.llm.anthropic import AnthropicProvider
from app.adapters.llm.cerebras import CerebrasProvider
from app.adapters.llm.failover import FailoverProvider
from app.adapters.llm.gemini import GeminiProvider
from app.adapters.llm.groq import GroqProvider
from app.adapters.llm.ollama import OllamaProvider
from app.adapters.llm.registro_consumo import ImagenesConConsumo, LLMConConsumo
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
from app.adapters.vision.gemini_imagenes import GeminiImagenes
from app.config import parsed_mcp_servers, settings
from app.domain.arquitectura.catalogo import ENV_IMAGENES, ENV_TEXTO, PIEZA_GUIAS, PROVEEDOR_IMAGENES
from app.domain.arquitectura.definicion import (
    Agente, Arquitectura, ErrorArquitectura, PerfilClasificador, PerfilModelo,
)
from app.domain.arquitectura.llaves import OCULTO, parece_llave
from app.domain.ports.clasificador_intencion import ClasificadorIntencion
from app.domain.ports.image_model import ImageModel
from app.domain.ports.llm_provider import LLMProvider
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.carga_documentos import CargaDocumentos
from app.domain.services.consumo import AsignadorConversaciones
from app.domain.services.depuracion import DepuradorArchivos
from app.domain.services.descargas import Descargas
from app.domain.services.filtro_descripciones import FiltroDescripciones
from app.domain.services.piezas.fotos_de_grupo import DetallarFoto, ObservarFoto
from app.domain.services.piezas.relacionar_imagen import construir_relaciones
from app.domain.services.piezas.revisar_imagen import RevisarImagen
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
# La variable del .env con la llave de cada proveedor. Ollama no usa llave.
VARIABLES_LLAVE = {
    "cerebras": "cerebras_api_key",
    "groq": "groq_api_key",
    "gemini": "gemini_api_key",
    "anthropic": "anthropic_api_key",
}
LLAVE_CLASIFICADOR = "TYPESAFE_API_KEY"
# Nombre con el que cada agente anota su consumo. Son los de antes de las
# arquitecturas, para no cortar la serie; los demás agentes usan «agente:<nombre>».
COMPONENTES = {
    "general": "orquestador",
    "revisor_descripcion": "carga_documentos",
    "revisor_documentos": "carga_documentos",
    "validador_datos": "validacion_datos",
    "filtro_descripciones": "filtro_descripciones",
    "imagenes": "imagenes",
}

# Plazo del aviso de servidores MCP al arrancar; no afecta a las herramientas del chat.
ESPERA_AVISO_MCP_S = 10

logger = logging.getLogger("uvicorn.error")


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


def _falta_llave(proveedor: str) -> str | None:
    """La variable del .env que falta para usar ese proveedor, o None. Solo se mira que no
    esté vacía: comprobarla contra el proveedor sería una llamada de red."""
    campo = VARIABLES_LLAVE.get(proveedor)
    if campo is None or getattr(settings, campo).strip():
        return None
    return campo.upper()


def _exigir_llave(perfil: PerfilModelo) -> None:
    falta = _falta_llave(perfil.proveedor)
    if falta:
        raise ValueError(f"Falta {falta} en el .env: la necesita el perfil «{perfil.nombre}»")


@lru_cache
def get_llm_perfil(perfil: PerfilModelo) -> LLMProvider:
    """El proveedor de un perfil de `modelos` y, detrás, sus respaldos (con el modelo que el
    .env define para cada uno). El respaldo sin llave se omite. Es el único lugar que arma
    perfiles de texto (los de imágenes, imagenes_de_agente): la evaluación lo sustituye por su
    medidor, como get_llm_provider."""
    _exigir_llave(perfil)
    cadena = [PROVEEDORES_LLM[perfil.proveedor](perfil.modelo)]
    for nombre in perfil.respaldo:
        falta = _falta_llave(nombre)
        if falta:
            logger.warning("ARQUITECTURA perfil %s | se omite el respaldo %s: falta %s en el .env",
                           perfil.nombre, nombre, falta)
        else:
            cadena.append(PROVEEDORES_LLM[nombre]())
    return FailoverProvider(cadena)


def llm_para(componente: str, perfil: PerfilModelo | None = None) -> LLMProvider:
    """El proveedor de get_llm_provider(), o el del perfil, con el registro de consumo de ese
    componente encima (ver COMPONENTES).
    Lee get_llm_provider y get_llm_perfil en cada llamada: el ejecutor de la evaluación los
    sustituye por su medidor y así el consumo queda por fuera del medidor, que anota cada
    llamada una vez."""
    llm = get_llm_provider() if perfil is None else get_llm_perfil(perfil)
    if not settings.consumo_registro:
        return llm
    return LLMConConsumo(llm, componente, get_consumo_repository(), settings.consumo_origen)


def _componente(agente: str) -> str:
    return COMPONENTES.get(agente, f"agente:{agente}")


def llm_de_agente(definicion: Arquitectura, nombre: str) -> LLMProvider:
    """El modelo de un agente de texto de la definición, con su consumo aparte."""
    modelo = definicion.agentes[nombre].modelo
    perfil = None if modelo == ENV_TEXTO else definicion.modelos[modelo]
    return llm_para(_componente(nombre), perfil)


def imagenes_de_agente(definicion: Arquitectura, nombre: str) -> ImageModel | None:
    """El modelo de un agente de imágenes de la definición, con su consumo aparte. Con
    env_imagenes y sin GEMINI_API_KEY es None: las imágenes no están disponibles y lo demás
    sigue. Con un perfil la llave es obligatoria, como en los de texto."""
    modelo = definicion.agentes[nombre].modelo
    if modelo == ENV_IMAGENES:
        if _falta_llave(PROVEEDOR_IMAGENES):
            return None
        modelo = settings.image_model
    else:
        perfil = definicion.modelos[modelo]
        _exigir_llave(perfil)
        modelo = perfil.modelo
    imagenes = GeminiImagenes(settings.gemini_api_key, modelo)
    if not settings.consumo_registro:
        return imagenes
    return ImagenesConConsumo(imagenes, _componente(nombre), get_consumo_repository(), settings.consumo_origen)


@lru_cache
def get_clasificador(perfil: PerfilClasificador) -> ClasificadorIntencion:
    """El clasificador de una arquitectura. Uno por perfil, porque recuerda la pausa tras varias
    fallas seguidas. La evaluación lo puede sustituir, como a get_llm_perfil."""
    if falta_llave(settings.typesafe_api_key):
        raise ValueError(f"Falta {LLAVE_CLASIFICADOR} en el .env: la necesita el clasificador de la arquitectura")
    return ClasificadorJev(settings.typesafe_api_key, perfil.modelo)


def clasificador_de(definicion: Arquitectura) -> ClasificadorIntencion | None:
    """El clasificador de la definición con su consumo aparte. None si ningún paso clasifica: no se
    crea el cliente ni se pide su llave."""
    if definicion.clasificador is None:
        return None
    clasificador = get_clasificador(definicion.clasificador)
    if not settings.consumo_registro:
        return clasificador
    return ClasificadorConConsumo(clasificador, get_consumo_repository(), settings.consumo_origen)


@lru_cache
def _cargar(nombre: str) -> Arquitectura:
    return cargar_arquitectura(nombre)


def _nombre_arquitectura(nombre: str | None = None) -> str:
    return nombre or settings.arquitectura.strip() or "actual"


def get_arquitectura(nombre: str | None = None) -> Arquitectura:
    """La definición pedida; sin nombre, la de ARQUITECTURA. ErrorArquitectura si no sirve."""
    return _cargar(_nombre_arquitectura(nombre))


def huella_arquitectura(definicion: Arquitectura) -> str:
    """sha256 del YAML, de los fragmentos de prompt que usan sus agentes, de las descripciones de
    herramientas que piden y, si clasifica, de los textos del clasificador."""
    fragmentos = {f for a in definicion.agentes.values() for f in (*a.fragmentos, *a.instrucciones)}
    archivos = [CARPETA / f"{definicion.nombre}.yaml",
                *(CARPETA / PROMPTS / f"{f}.txt" for f in sorted(fragmentos))]
    cortas = {a.herramientas.archivo_descripciones for a in definicion.agentes.values()
              if a.herramientas and a.herramientas.archivo_descripciones}
    archivos += [CARPETA / HERRAMIENTAS / f"{f}.yaml" for f in sorted(cortas)]
    if definicion.clasificador:
        archivos += sorted((CARPETA / PROMPTS / "clasificador").glob("*.txt"))
    if any(p.nombre == PIEZA_GUIAS for a in definicion.agentes.values() for p in a.ajustes):
        archivos += sorted((CARPETA / PROMPTS / "revision_guias").glob("*.txt"))
    huella = hashlib.sha256()
    for archivo in archivos:
        contenido = archivo.read_bytes()
        # Con nombre y largo: mover texto de un fragmento a otro también la cambia.
        huella.update(f"{archivo.name}:{len(contenido)}:".encode() + contenido)
    return huella.hexdigest()


def _visible(valor: str) -> str:
    """Un valor del .env para el log: oculto si parece una llave puesta donde no va."""
    return OCULTO if parece_llave(valor) else valor


def _modelo_del_env(proveedor: str) -> str:
    modelo = getattr(settings, f"{proveedor}_model", "(proveedor desconocido)")
    return f"{_visible(proveedor)}/{_visible(modelo)}"


def _describir_modelo(definicion: Arquitectura, agente: Agente) -> str:
    if agente.modelo == ENV_IMAGENES:
        return f"gemini/{_visible(settings.image_model)}"
    if agente.modelo == ENV_TEXTO:
        principal = _modelo_del_env(settings.llm_provider.strip().lower())
        respaldo = [n.strip().lower() for n in settings.llm_respaldo.split(",") if n.strip()]
    else:
        perfil = definicion.modelos[agente.modelo]
        principal = f"{perfil.proveedor}/{perfil.modelo}"
        respaldo = [n for n in perfil.respaldo if not _falta_llave(n)]
    if not respaldo:
        return principal
    return f"{principal} (respaldo: {', '.join(map(_modelo_del_env, respaldo))})"


def verificar_arquitectura() -> None:
    """Para el arranque: carga y valida la arquitectura activa completa, comprueba las llaves
    de los perfiles en uso (y la del clasificador, si algún paso clasifica) y deja en el log qué
    quedó activo. No llama a ningún proveedor ni toca la base de datos. Con env_texto y env_imagenes
    no comprueba nada más que antes."""
    try:
        definicion = get_arquitectura()
        en_uso: dict[str, list[str]] = {}
        for agente in definicion.agentes.values():
            if agente.modelo in definicion.modelos:
                en_uso.setdefault(agente.modelo, []).append(agente.nombre)
        faltan = [f"modelos.{nombre}.proveedor: falta {variable} en el .env (perfil usado por: {', '.join(agentes)})"
                  for nombre, agentes in en_uso.items()
                  if (variable := _falta_llave(definicion.modelos[nombre].proveedor))]
        if definicion.clasificador and falta_llave(settings.typesafe_api_key):
            faltan.append(f"clasificador: falta {LLAVE_CLASIFICADOR} en el .env (la necesitan los pasos que "
                          "clasifican la pregunta)")
        if faltan:
            raise ErrorArquitectura(f"{CARPETA.name}/{definicion.nombre}.yaml", faltan)
    except ErrorArquitectura as exc:
        raise RuntimeError(f"{exc}\nSe elige con ARQUITECTURA en el .env; arquitecturas disponibles: "
                           f"{', '.join(arquitecturas_disponibles()) or 'ninguna'}") from None
    # Armar aquí los perfiles de texto avisa de los respaldos sin llave.
    for nombre, agentes in en_uso.items():
        if any(definicion.agentes[a].prompt for a in agentes):
            get_llm_perfil(definicion.modelos[nombre])
    if definicion.clasificador:
        get_clasificador(definicion.clasificador)  # lee sus textos: si alguno está mal, no arranca
        logger.info("ARQUITECTURA %s | clasificador %s: %s", definicion.nombre, definicion.clasificador.proveedor,
                    definicion.clasificador.modelo)
    logger.info("ARQUITECTURA %s activa | sha256=%s", definicion.nombre, huella_arquitectura(definicion))
    for agente in definicion.agentes.values():
        logger.info("ARQUITECTURA %s | agente %s | modelo %s: %s", definicion.nombre, agente.nombre,
                    agente.modelo, _describir_modelo(definicion, agente))


def avisar_mcp_caidos() -> threading.Thread:
    """Prueba cada servidor MCP al arrancar y avisa en el log si no responde. No guarda nada:
    las herramientas se arman con la primera pregunta, como siempre. Va en hilos daemon: no
    demoran el arranque ni el cierre, y el cliente MCP no puede correr dentro del bucle de
    eventos del arranque."""
    def probar(url: str, fallos: list[str]) -> None:
        try:
            McpToolProvider(url)
        except Exception as exc:
            fallos.append(type(exc).__name__)

    def avisar() -> None:
        # Un hilo por servidor y un plazo común: uno mudo no retrasa el aviso de los demás.
        pruebas = []
        for nombre, url in parsed_mcp_servers().items():
            fallos: list[str] = []
            prueba = threading.Thread(target=probar, args=(url, fallos), name="prueba-mcp", daemon=True)
            prueba.start()
            pruebas.append((nombre, prueba, fallos))
        limite = time.monotonic() + ESPERA_AVISO_MCP_S
        for nombre, prueba, fallos in pruebas:
            prueba.join(max(0.0, limite - time.monotonic()))
            fallo = "TimeoutError" if prueba.is_alive() else next(iter(fallos), None)
            if fallo:
                logger.warning("MCP el servidor «%s» no responde (%s): el chat sigue sin sus herramientas",
                               _visible(nombre), fallo)

    hilo = threading.Thread(target=avisar, name="aviso-mcp", daemon=True)
    hilo.start()
    return hilo


@lru_cache
def get_embedding_provider() -> SentenceTransformersProvider:
    """Una sola instancia: el modelo ocupa 1,2 GB y lo comparten el RAG y el
    enrutador de herramientas."""
    return SentenceTransformersProvider(settings.embedding_model)


@lru_cache
def get_rag_service() -> RagService:
    embeddings = get_embedding_provider()
    vector_store = PgVectorStore()
    return RagService(embeddings, vector_store, settings.embedding_model)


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
            logger.warning("MCP el servidor «%s» no responde (%s): el chat sigue sin sus herramientas",
                           _visible(name), type(exc).__name__)
    return ToolRegistry(providers)


@lru_cache
def get_conversation_repository() -> PostgresConversationRepository:
    return PostgresConversationRepository()


@lru_cache
def get_orchestrator() -> AgentOrchestrator:
    return armar_orquestador()


def armar_orquestador(tools: ToolRegistry | None = None, system_prompt: str | None = None,
                      arquitectura: str | None = None) -> AgentOrchestrator:
    """El orquestador de /chat. Sin argumentos es el de producción (la arquitectura de
    ARQUITECTURA); la evaluación inyecta el prompt, las herramientas (con su top_k) o el
    nombre de la arquitectura de la corrida sin tocar /chat."""
    definicion = get_arquitectura(arquitectura)
    modelos = {nombre: llm_de_agente(definicion, nombre) for nombre in definicion.entradas["texto"].agentes}
    return AgentOrchestrator(llm_para("orquestador"), tools or get_tool_registry(),
                             get_conversation_repository(),
                             ToolRouter(get_embedding_provider()),
                             ReglasDiccionario(PgVectorStore()),
                             get_descargas(), system_prompt=system_prompt,
                             definicion=definicion, modelos=modelos,
                             clasificador=clasificador_de(definicion),
                             usuarios=BackendUserDirectory(settings.backend_api_base_url))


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
                             settings.wiki_secciones.split(","), settings.wiki_intervalo_horas * 3600)


@lru_cache
def get_observaciones_grupo() -> ObservacionesGrupo:
    return ObservacionesGrupo()


@lru_cache
def get_descargas() -> Descargas:
    return Descargas(get_almacen())


@lru_cache
def get_carga_documentos() -> CargaDocumentos:
    """La subida de archivos, con los agentes que la arquitectura activa pone en las entradas
    `descripcion_de_archivo`, `documento` e `imagen`, y con las piezas de estas dos últimas."""
    definicion = get_arquitectura()
    documento, imagen = definicion.entradas["documento"], definicion.entradas["imagen"]
    instruccion_imagen = definicion.agentes[imagen.agente].instrucciones[imagen.instruccion]
    # Toda arquitectura válida trae esta pieza: es la que exige los datos obligatorios.
    validar_datos = next(p for p in documento.despues if p.nombre == "validar_datos")
    revisor_descripcion = definicion.agentes[definicion.entradas["descripcion_de_archivo"].agente]
    revisor_documento = definicion.agentes[documento.agente]
    validador = definicion.agentes[validar_datos.parametros["agente"]]
    almacen, rag = get_almacen(), get_rag_service()
    modelo_imagenes = imagenes_de_agente(definicion, imagen.agente)
    return CargaDocumentos(
        usuarios=BackendUserDirectory(settings.backend_api_base_url),
        almacen=almacen,
        llm=llm_de_agente(definicion, revisor_documento.nombre),
        prompt_documento=revisor_documento.prompt,
        muestra_documento=revisor_documento.max_caracteres,
        llm_descripcion=llm_de_agente(definicion, revisor_descripcion.nombre),
        prompt_descripcion=revisor_descripcion.prompt,
        rag=rag,
        validador=ValidadorDatos(llm_de_agente(definicion, validador.nombre),
                                 BackendDataModel(settings.backend_api_base_url),
                                 prompt=validador.prompt, max_lineas=validador.max_lineas),
        modelo=BackendDataModel(settings.backend_api_base_url),
        revisor_imagenes=RevisarImagen(modelo_imagenes, instruccion_imagen) if modelo_imagenes else None,
        relaciones=construir_relaciones(imagen.despues, rag, get_tool_registry()),
        max_bytes=settings.max_upload_mb * 1024 * 1024,
    )


@lru_cache
def get_filtro_descripciones() -> FiltroDescripciones:
    """Filtro de las descripciones de los grupos de Telegram (rutas /grupos), con el agente
    que la arquitectura activa pone en `texto_de_grupo`."""
    definicion = get_arquitectura()
    agente = definicion.agentes[definicion.entradas["texto_de_grupo"].agente]
    return FiltroDescripciones(llm_de_agente(definicion, agente.nombre), prompt=agente.prompt,
                               max_caracteres=agente.max_caracteres)


@lru_cache
def get_observador_fotos() -> ObservarFoto | None:
    """Lo que la IA ve en una foto de un grupo, con el agente que la arquitectura activa pone en
    `foto_de_grupo`. None: no hay llave de Gemini y las fotos se guardan sin observación."""
    definicion = get_arquitectura()
    entrada = definicion.entradas["foto_de_grupo"]
    instruccion = definicion.agentes[entrada.agente].instrucciones[entrada.instruccion]
    modelo = imagenes_de_agente(definicion, entrada.agente)
    return ObservarFoto(modelo, instruccion) if modelo else None


@lru_cache
def get_detallador_fotos() -> DetallarFoto | None:
    """La descripción detallada de una foto de un grupo, con el agente de la pieza
    `detallar_foto`. None: la arquitectura activa no trae esa pieza o no hay llave de Gemini."""
    definicion = get_arquitectura()
    piezas = definicion.entradas["foto_de_grupo"].en_segundo_plano
    pieza = next((p for p in piezas if p.nombre == "detallar_foto"), None)
    if pieza is None:
        return None
    agente = pieza.parametros["agente"]
    instruccion = definicion.agentes[agente].instrucciones[pieza.parametros["instruccion"]]
    modelo = imagenes_de_agente(definicion, agente)
    return DetallarFoto(modelo, instruccion) if modelo else None
