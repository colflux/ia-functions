"""Verificación del entorno antes de la primera pregunta.

Si falta una fuente (la wiki, el diccionario, un anexo cargado, el servidor MCP...) la corrida
se aborta con «falta tal fuente»: una fuente ausente no debe confundirse con mala precisión.
Lo verificado queda registrado en la corrida, sin llaves ni contraseñas.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from evaluacion.banco import PREFIJO_ANEXO, Pregunta
from evaluacion.chequeos import VAR_AUXILIARES, describir_auxiliares
from evaluacion.corrida import ruta_anexo

WIKI_POR_DEFECTO = "https://colflux.github.io/context/"
INDICE_WIKI = "search/search_index.json"
HERRAMIENTAS_MCP = ("listar_sitios", "consultar_mediciones", "consultar_datos_campo", "consultar_promedio",
                    "consultar_ultima_medicion")
HERRAMIENTA_DICCIONARIO = "buscar_diccionario"
PREFIJO_ANEXOS_BD = "documentos/"


class EntornoInvalido(RuntimeError):
    """El entorno no sirve para correr el banco. ``faltas`` dice qué falta."""

    def __init__(self, faltas: list[str]) -> None:
        self.faltas = faltas
        if len(faltas) == 1:
            super().__init__(f"No se pudo correr la evaluación: {faltas[0]}")
        else:
            super().__init__("No se pudo correr la evaluación:\n- " + "\n- ".join(faltas))


@dataclass
class Entorno:
    registro: dict[str, Any] = field(default_factory=dict)
    piezas: set[str] = field(default_factory=set)
    sesiones: set[str] = field(default_factory=set)


def url_wiki() -> str:
    return (os.environ.get("EVAL_WIKI_URL") or WIKI_POR_DEFECTO).rstrip("/") + "/"


def obtener_indice_wiki(url: str) -> tuple[bytes, str | None]:
    """Descarga search_index.json de la wiki pública (solo lectura). (contenido, Last-Modified)."""
    import httpx

    respuesta = httpx.get(url, timeout=30, follow_redirects=True)
    respuesta.raise_for_status()
    return respuesta.content, respuesta.headers.get("last-modified")


def _usa(preguntas: list[Pregunta], pieza: str, herramientas: tuple[str, ...] = ()) -> bool:
    for p in preguntas:
        if pieza in p.requiere:
            return True
        if herramientas and any(set(c) & set(herramientas) for c in (p.herramientas_aceptadas or [])):
            return True
    return False


def _contar(sql: str, params: tuple | None = None) -> int:
    from app.db.session import get_connection

    with get_connection() as conn:
        fila = conn.execute(sql, params).fetchone()
    return int(fila[0]) if fila and fila[0] is not None else 0


def _escapar_like(texto: str) -> str:
    return texto.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# Huella del corpus que el bot consulta: todo document_chunks (wiki, diccionario, anexos y lo
# que haya), por colección, fuente y texto, en orden fijo. Se calcula en Postgres (sha256 de
# PostgreSQL 11+) para no traer el texto al proceso. Los vectores no entran: dependen del modelo
# de embeddings, que se registra aparte.
SQL_HUELLA_CORPUS = (
    "SELECT count(*), encode(sha256(convert_to(coalesce(string_agg("
    "collection || chr(31) || source || chr(31) || content, chr(30) "
    "ORDER BY collection, source, content), ''), 'UTF8')), 'hex') FROM document_chunks"
)
SQL_CONTEO_CORPUS = "SELECT collection, count(*) FROM document_chunks GROUP BY collection ORDER BY collection"


def huella_corpus() -> dict[str, Any]:
    """``{"sha256", "fragmentos", "por_coleccion"}`` del corpus de la base de evaluación. Si la
    huella no se puede calcular, ``sha256`` queda en None con el ``motivo`` y, si se pudo,
    los conteos por colección."""
    from app.db.session import get_connection

    huella: dict[str, Any] = {"sha256": None, "fragmentos": None, "por_coleccion": None}
    try:
        with get_connection() as conn:
            filas = conn.execute(SQL_CONTEO_CORPUS).fetchall()
        huella["por_coleccion"] = {str(c): int(n) for c, n in filas or []}
        huella["fragmentos"] = sum(huella["por_coleccion"].values())
    except Exception as exc:
        huella["motivo"] = f"no se pudieron contar los fragmentos ({type(exc).__name__})"
        return huella
    try:
        with get_connection() as conn:
            fila = conn.execute(SQL_HUELLA_CORPUS).fetchone()
        if not fila or not fila[1]:
            raise ValueError("la consulta no devolvió la huella")
        huella["sha256"] = str(fila[1])
    except Exception as exc:
        huella["motivo"] = (f"no se pudo calcular la huella en la base ({type(exc).__name__}); "
                            "quedan solo los conteos por colección")
    return huella


def _unir(valores: list[Any]) -> Any:
    """El valor si todos son el mismo; si no, los distintos en orden alfabético y separados por comas."""
    distintos = list(dict.fromkeys(valores))
    if len(distintos) <= 1:
        return distintos[0] if distintos else None
    return ", ".join(sorted(map(str, distintos)))


def verificar(preguntas: list[Pregunta], *, sesion_simulada: bool, registro_herramientas,
              anexos=None, obtener_indice: Callable[[str], tuple[bytes, str | None]] | None = None,
              modelos_chat: dict[str, dict[str, Any]] | None = None) -> Entorno:
    """Comprueba todo lo que la corrida necesita para ``preguntas`` (las seleccionadas). Los precios
    no se piden: la corrida registra tokens y el costo lo calcula el informe.

    ``modelos_chat``: ``{agente: {"proveedor", "modelo"}}`` de los agentes de chat de la arquitectura;
    se exige la llave de cada uno de sus proveedores. Sin él, el de LLM_PROVIDER."""
    from app.bootstrap import container
    from app.config import settings
    from app.db.session import EMBEDDING_DIM, _dimension_actual, get_connection

    faltas: list[str] = []
    reg: dict[str, Any] = {"verificado": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    entorno = Entorno(registro=reg)

    # Base desechable
    if os.environ.get("EVAL_BASE_DESECHABLE") != "1":
        faltas.append("falta EVAL_BASE_DESECHABLE=1: la corrida escribe conversaciones de prueba y solo "
                      "se corre contra una base de evaluación desechable, nunca la de producción")
    url_bd = urlparse(settings.database_url)
    reg["base_datos"] = {"anfitrion": url_bd.hostname, "nombre": (url_bd.path or "/").lstrip("/")}

    # Proveedor y modelo de los agentes de chat, cada proveedor con su llave por variable de entorno
    if modelos_chat is None:
        proveedor = (settings.llm_provider or "").strip().lower()
        modelos_chat = {"": {"proveedor": proveedor, "modelo": getattr(settings, f"{proveedor}_model", None)}}
    proveedores = list(dict.fromkeys(m["proveedor"] for m in modelos_chat.values()))
    reg["llm"] = {"proveedor": _unir(proveedores), "modelo": _unir([m["modelo"] for m in modelos_chat.values()]),
                  "respaldo": settings.llm_respaldo or ""}
    for proveedor in proveedores:
        if proveedor not in container.PROVEEDORES_LLM:
            faltas.append(f"falta un proveedor válido en LLM_PROVIDER (hay «{proveedor}»)")
    if (settings.llm_respaldo or "").strip():
        faltas.append("LLM_RESPALDO debe estar vacío: la línea base mide un único proveedor")
    for proveedor in proveedores:
        if proveedor != "ollama":
            llave = getattr(settings, f"{proveedor}_api_key", "")
            if reg["llm"].get("llave") != "ausente":
                reg["llm"]["llave"] = "presente" if llave else "ausente"
            if not llave:
                faltas.append(f"falta la llave {proveedor.upper()}_API_KEY del proveedor en el .env")

    # Herramientas auxiliares del chequeo automático: un formato inválido falla aquí, antes de gastar
    try:
        reg["herramientas_auxiliares"] = describir_auxiliares()
    except ValueError as exc:
        reg["herramientas_auxiliares"] = None
        faltas.append(f"{exc} Corrige {VAR_AUXILIARES} (en el entorno o el .env), o bórrala para usar las de siempre")

    # Wiki: vacía durante la corrida (se sincronizó antes)
    reg["wiki_url_en_corrida"] = settings.wiki_url or ""
    if (settings.wiki_url or "").strip():
        faltas.append("WIKI_URL debe estar vacía durante la corrida (la wiki se sincroniza antes, con "
                      "python -m app.scripts.sincronizar_wiki)")
    # Bucket: sin él no se depuran anexos locales ni se suben Excel
    reg["bucket"] = "vacío" if not settings.bucket_name else "configurado"
    if settings.bucket_name:
        faltas.append("BUCKET_NAME debe estar vacío: la evaluación no usa el bucket")

    # Embeddings explícitos y coherentes con la base
    dim_env = os.environ.get("EMBEDDING_DIM")
    modelo_emb = settings.embedding_model
    explicito = "EMBEDDING_MODEL" in os.environ or "embedding_model" in settings.model_fields_set
    reg["embeddings"] = {"modelo": modelo_emb, "dimension": EMBEDDING_DIM, "modelo_explicito": explicito,
                         "dimension_explicita": dim_env is not None}
    if not explicito:
        faltas.append("falta fijar EMBEDDING_MODEL (el de producción) de forma explícita (environment: de evaluacion/compose.eval.yml)")
    if dim_env is None:
        faltas.append("falta EMBEDDING_DIM (la dimensión del modelo de producción; environment: de evaluacion/compose.eval.yml)")
    try:
        with get_connection() as conn:
            dim_bd = _dimension_actual(conn)
        reg["embeddings"]["dimension_base"] = dim_bd
        if dim_bd is None:
            faltas.append("falta la tabla document_chunks: la API no ha creado el esquema")
        elif dim_bd != EMBEDDING_DIM:
            faltas.append(f"la base tiene vectores de {dim_bd} y EMBEDDING_DIM es {EMBEDDING_DIM}")
        sin_vector = _contar("SELECT count(*) FROM document_chunks WHERE embedding IS NULL")
        reg["embeddings"]["fragmentos_sin_vector"] = sin_vector
        if sin_vector:
            faltas.append(f"hay {sin_vector} fragmentos sin vector: falta reindexar (reinicia la API)")
        vector = container.get_embedding_provider().embed(["prueba"], kind="query")[0]
        reg["embeddings"]["dimension_modelo"] = len(vector)
        if len(vector) != EMBEDDING_DIM:
            faltas.append(f"el modelo {modelo_emb} da vectores de {len(vector)}, no de {EMBEDDING_DIM}")
    except Exception as exc:  # sin base no hay nada que medir
        raise EntornoInvalido([*faltas, f"falta la base de datos de evaluación ({type(exc).__name__}: {exc})"]) from exc

    # Huella del corpus que consulta el bot (para comparar repeticiones)
    reg["corpus"] = huella_corpus()

    # Wiki indexada + huella del índice público
    wiki = url_wiki()
    filas_wiki = _contar("SELECT count(*) FROM document_chunks WHERE collection = 'documents' AND source LIKE %s",
                         (_escapar_like(wiki) + "%",))
    reg["wiki"] = {"url": wiki, "filas": filas_wiki}
    if filas_wiki <= 0:
        faltas.append(f"falta la fuente wiki: no hay fragmentos de {wiki} (corre sincronizar_wiki con WIKI_URL puesta)")
    else:
        entorno.piezas.add("wiki")
    try:
        contenido, modificado = (obtener_indice or obtener_indice_wiki)(wiki + INDICE_WIKI)
        reg["wiki"]["search_index"] = {"sha256": hashlib.sha256(contenido).hexdigest(),
                                       "fecha_descarga": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                       "last_modified": modificado}
    except Exception as exc:
        faltas.append(f"falta la huella de la wiki: no se pudo leer {wiki + INDICE_WIKI} ({type(exc).__name__})")

    # Diccionario de campo
    filas_dicc = _contar("SELECT count(*) FROM document_chunks WHERE collection = %s AND source LIKE %s",
                         ("dictionary", "diccionario-%"))
    usa_dicc = _usa(preguntas, "diccionario", (HERRAMIENTA_DICCIONARIO,))
    reg["diccionario"] = {"filas": filas_dicc, "necesario": usa_dicc}
    if filas_dicc > 0:
        entorno.piezas.add("diccionario")
    elif usa_dicc:
        faltas.append("falta la fuente diccionario: no hay filas en collection='dictionary' "
                      "(corre cargar_diccionario con el Excel)")

    # Anexos que citan las preguntas: deben estar cargados (paso preparar anexos)
    reg["anexos"] = {}
    for archivo in sorted({r[len(PREFIJO_ANEXO):] for p in preguntas for r in p.requiere
                           if r.startswith(PREFIJO_ANEXO)}):
        ruta = ruta_anexo(archivo, anexos)
        if ruta is None:
            continue  # sin el archivo, la selección ya omitió esas preguntas
        sha = hashlib.sha256(ruta.read_bytes()).hexdigest()
        filas = _contar("SELECT count(*) FROM document_chunks WHERE collection = 'documents' "
                        "AND source LIKE %s", (f"{PREFIJO_ANEXOS_BD}%-{sha[:8]}-{_escapar_like(archivo)}",))
        reg["anexos"][archivo] = {"sha256": sha, "filas": filas}
        if filas <= 0:
            faltas.append(f"falta la fuente anexo:{archivo} en la base (corre python -m evaluacion.preparar_anexos "
                          "con EVAL_BASE_DESECHABLE=1; si cambió el archivo, repítelo)")

    # Herramientas MCP en el registro
    nombres = {t.name for t in registro_herramientas.list_tools()}
    faltan_mcp = [h for h in HERRAMIENTAS_MCP if h not in nombres]
    usa_datos = _usa(preguntas, "datos_api", HERRAMIENTAS_MCP)
    reg["mcp"] = {"esperadas": list(HERRAMIENTAS_MCP), "faltan": faltan_mcp, "necesario": usa_datos,
                  "herramientas_registro": sorted(nombres)}
    if not faltan_mcp:
        entorno.piezas.add("datos_api")
    elif usa_datos:
        faltas.append(f"falta la fuente datos_api: el servidor MCP no expone {', '.join(faltan_mcp)} "
                      "(revisa MCP_SERVERS y el servicio mcp-backend)")

    # Sesión
    reg["sesion"] = "simulada" if sesion_simulada else "ninguna"
    if sesion_simulada:
        entorno.piezas.add("sesion_reportador")
        entorno.sesiones.add("reportador")

    if faltas:
        raise EntornoInvalido(faltas)
    return entorno


def sha256_archivo(ruta: str | Path) -> str:
    return hashlib.sha256(Path(ruta).read_bytes()).hexdigest()
