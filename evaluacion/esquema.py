"""Esquema único del resultado de una corrida (lo escribe el ejecutor y lo lee el juez).

Una corrida deja, en su carpeta de ``evaluacion/resultados/<corrida>/``:

- ``corrida.json``: todo (entorno verificado, selección, métricas globales, por categoría y
  provisionales, y el resultado de cada pregunta). Su clave ``esquema`` vale ``ESQUEMA``.
  ``avisos``: lista de textos para la persona (más del 20 % de las filas con la misma falla del
  bot). ``corrida.estado``: en_curso, completa, parcial, interrumpida o
  detenida; con «detenida» ``corrida.detencion`` trae ``{"codigo_http", "pregunta", "motivo"}`` si
  el proveedor respondió 401, 402, 403 o 404, o ``{"causa", "pregunta", "preguntas", "motivo"}`` si
  el servidor MCP falló en varias preguntas seguidas (``infraestructura_mcp``) o el clasificador no
  respondió en muchas (``clasificador``).
  Por pregunta trae también cómo la atendió el motor (ruta, agentes, temas, probabilidades,
  herramientas de la primera vuelta y bloques del prompt) y su consumo por componente; una corrida
  anterior no los tiene, y eso es «sin dato», no cero.
- ``preguntas.csv``: una fila por pregunta ejecutada, columnas ``COLUMNAS_PREGUNTA``.
- ``resumen.csv``: una fila por ámbito (global, cada categoría, provisionales), columnas
  ``COLUMNAS_RESUMEN``.
- ``avance.jsonl``: una línea por pregunta terminada; permite reanudar.
- ``consumo_bot.jsonl``: libro de consumo SOLO-AGREGAR del bot, una línea por llamada al modelo
  escrita en el momento de la llamada (también las de preguntas con error, interrumpidas,
  reintentadas o descartadas con ``--repetir-saturadas`` (SATURADO y fallas técnicas), y las
  de los turnos previos). Es la
  fuente de lo pagado: ``totales_bot.pagado`` se suma desde aquí. Campos de cada línea:
  ``LINEA_LIBRO``.

La corrida registra solo tokens (por llamada, por pregunta y por modelo), nunca costos: el precio
de cada modelo se pone en el informe (``evaluacion/informe.py``), que calcula el costo.

Quien lea una corrida (el juez) usa ``leer_corrida`` y ``ResultadoPregunta.desde_dict``.
Este módulo solo depende de la biblioteca estándar.
"""

from __future__ import annotations

import csv
import io
import json
import os
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

ESQUEMA = "colflux-eval-corrida/1"

ARCHIVO_CORRIDA = "corrida.json"
ARCHIVO_PREGUNTAS_CSV = "preguntas.csv"
ARCHIVO_RESUMEN_CSV = "resumen.csv"
ARCHIVO_AVANCE = "avance.jsonl"
ARCHIVO_CONSUMO_BOT = "consumo_bot.jsonl"

# Campos de cada línea del libro de consumo (``consumo_bot.jsonl``): tokens, sin costo.
# ``consumo_perdido``: la llamada lanzó un error y no se sabe cuánto se facturó. ``ok`` es
# False si el proveedor rechazó la llamada (``causa``: «HTTP 429», «sin respuesta a tiempo»...),
# si falló o si se cortó con Ctrl+C («interrumpida (Ctrl+C)», con ``consumo_perdido``).
# ``cobro``: cómo cuenta la llamada en lo pagado (``COBRO_*``, ver ``cobro_de``).
LINEA_LIBRO = ("fecha", "componente", "corrida", "proveedor", "modelo", "pregunta", "turno", "medido",
               "intento", "tokens_entrada", "tokens_salida", "ok", "causa", "estimado",
               "consumo_perdido", "cobro", "parte")

# Qué parte del bot hizo una llamada (``parte`` de cada llamada y de cada línea del libro, donde
# ``componente`` ya dice si es del bot o del juez): el clasificador, un agente («agente:datos») o el
# que une lo que encontraron varios. Vacía: una corrida anterior, que no lo guardaba.
PARTE_CLASIFICADOR = "clasificador"
PARTE_UNION = "union"
PREFIJO_AGENTE = "agente:"

# Las tres clases de llamada del libro, que no se mezclan al contar:
# - cobrada: el modelo respondió y su consumo (tokens) se conoce. Son las únicas que
#   cuadran con los tokens y con el panel del proveedor.
# - rechazada sin cobro: el proveedor la rechazó (HTTP 429, 503, 400...) sin atenderla: 0 tokens.
# - consumo desconocido: lanzó un error, se cortó con Ctrl+C o quedó sin respuesta a tiempo (o
#   con un 502 de la pasarela): pudo cobrarse, pero no se sabe cuánto.
COBRO_COBRADA = "cobrada"
COBRO_RECHAZADA = "rechazada_sin_cobro"
COBRO_DESCONOCIDO = "consumo_desconocido"


def cobro_de(linea: dict[str, Any]) -> str:
    """La clase de una línea de un libro de consumo (``COBRO_*``). Usa ``cobro`` si la línea lo
    trae; si no (un libro anterior a ese campo, o el del juez), la deduce: ``consumo_perdido`` →
    consumo desconocido; ``ok``, o con tokens (o con costo, en un libro anterior a quitarlo; el juez
    anota ``ok`` False cuando el modelo contestó algo inválido, y esa llamada se cobró) → cobrada;
    si no, rechazada sin cobro."""
    if linea.get("cobro") in (COBRO_COBRADA, COBRO_RECHAZADA, COBRO_DESCONOCIDO):
        return linea["cobro"]
    if linea.get("consumo_perdido"):
        return COBRO_DESCONOCIDO
    consumo = int(linea.get("tokens_entrada") or 0) + int(linea.get("tokens_salida") or 0)
    if linea.get("ok") or consumo > 0 or float(linea.get("costo_usd") or 0) > 0:
        return COBRO_COBRADA
    return COBRO_RECHAZADA


def cobro_de_llamada(llamada: dict[str, Any]) -> str:
    """La clase (``COBRO_*``) de una llamada guardada en una fila (``LlamadaLLM`` como dict), con
    la misma regla que su línea del libro de consumo."""
    perdido = bool(llamada.get("consumo_perdido"))
    return cobro_de({"ok": not (llamada.get("saturado") or perdido), "consumo_perdido": perdido,
                     "tokens_entrada": llamada.get("tokens_entrada"), "tokens_salida": llamada.get("tokens_salida"),
                     "costo_usd": None if perdido else llamada.get("costo_usd")})


def tokens_por_modelo(lineas: list[dict[str, Any]], modelo_por_defecto: str | None = None) -> dict[str, list[int]]:
    """Tokens ``[entrada, salida]`` de las llamadas cobradas, por modelo (lo que el informe multiplica
    por el precio de cada uno). Una línea sin modelo cuenta para ``modelo_por_defecto`` (o
    «desconocido»)."""
    por: dict[str, list[int]] = {}
    for x in lineas:
        if cobro_de(x) != COBRO_COBRADA:
            continue
        par = por.setdefault(str(x.get("modelo") or modelo_por_defecto or "desconocido"), [0, 0])
        par[0] += int(x.get("tokens_entrada") or 0)
        par[1] += int(x.get("tokens_salida") or 0)
    return dict(sorted(por.items()))


def consumo_por_componente(llamadas: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """El consumo de un turno separado por ``parte``, en el orden en que empezaron. Suma lo mismo que
    el turno: cada llamada va en una sola parte. ``espera_s`` va del comienzo de la primera llamada de
    la parte al final de la última, con lo que consultó entre ellas; las de agentes que trabajan a la
    vez se traslapan, así que las esperas no se suman."""
    grupos: dict[str, list[dict[str, Any]]] = {}
    for x in sorted(llamadas, key=lambda x: x.get("inicio_s") or 0.0):
        grupos.setdefault(x.get("parte") or "", []).append(x)
    return {parte: {
        "llamadas": len(suyas),
        "tokens_entrada": sum(x["tokens_entrada"] for x in suyas),
        "tokens_salida": sum(x["tokens_salida"] for x in suyas),
        "por_modelo": tokens_por_modelo([{**x, "cobro": cobro_de_llamada(x)} for x in suyas]),
        "espera_s": round(max(x["inicio_s"] + x["latencia_s"] for x in suyas) - min(x["inicio_s"] for x in suyas), 3),
        "consumo_perdido": any(x["consumo_perdido"] for x in suyas),
    } for parte, suyas in grupos.items()}


def _entero(valor: Any) -> int:
    return valor if isinstance(valor, int) and not isinstance(valor, bool) and valor > 0 else 0


def clases_llamadas(filas: list[dict[str, Any]]) -> dict[str, int]:
    """Las llamadas del bot de unas filas (turno medido y turnos previos) separadas por clase, como
    en ``sumar_libro``: ``llamadas_cobradas``, ``llamadas_rechazadas`` y
    ``llamadas_consumo_desconocido``; suman ``llamadas_llm`` + ``llamadas_llm_previas``.

    Una fila anterior a los campos de clase de los turnos previos se deduce: sin tokens ni costo
    en los turnos previos, sus llamadas no se cobraron (de consumo desconocido si la fila tiene
    ``consumo_perdido`` y ninguna llamada del turno medido lo explica; si no, rechazadas); con
    consumo, se toman como cobradas."""
    cobradas = rechazadas = desconocidas = 0
    for r in filas:
        detalle = [x for x in (r.get("llamadas") or []) if isinstance(x, dict)]
        clases = [cobro_de_llamada(x) for x in detalle]
        cobradas += clases.count(COBRO_COBRADA) + max(0, _entero(r.get("llamadas_llm")) - len(detalle))
        rechazadas += clases.count(COBRO_RECHAZADA)
        desconocidas += clases.count(COBRO_DESCONOCIDO)
        previas = _entero(r.get("llamadas_llm_previas"))
        if not previas:
            continue
        if "llamadas_rechazadas_previas" in r or "llamadas_consumo_desconocido_previas" in r:
            rech = min(previas, _entero(r.get("llamadas_rechazadas_previas")))
            desc = min(previas - rech, _entero(r.get("llamadas_consumo_desconocido_previas")))
        elif (_entero(r.get("tokens_entrada_previos")) or _entero(r.get("tokens_salida_previos"))
              or r.get("costo_previo_usd")):
            rech = desc = 0
        elif r.get("consumo_perdido") and COBRO_DESCONOCIDO not in clases:
            rech, desc = 0, previas
        else:
            rech, desc = previas, 0
        rechazadas += rech
        desconocidas += desc
        cobradas += previas - rech - desc
    return {"llamadas_cobradas": cobradas, "llamadas_rechazadas": rechazadas,
            "llamadas_consumo_desconocido": desconocidas}


@dataclass
class LlamadaLLM:
    """Una llamada al modelo: solo tokens, proveedor, modelo y latencia (nunca el texto ni el costo)."""
    proveedor: str = ""
    modelo: str = ""
    tokens_entrada: int = 0
    tokens_salida: int = 0
    latencia_s: float = 0.0
    estimado: bool = False   # el proveedor no informó el usage y los tokens son una estimación
    sin_usage: bool = False  # la respuesta no trajo consumo
    saturado: bool = False   # ningún proveedor atendió
    # Causa del rechazo del proveedor si la llamada quedó SATURADO: «HTTP 429», «HTTP 400»,
    # «sin respuesta a tiempo» (timeout, HTTP 408 o 504), «conexión»... (None si no hay).
    causa: str | None = None
    # El rechazo es culpa de la petición del bot (HTTP 400, 413 o 422), no de la
    # infraestructura: la pregunta cuenta como respuesta fallida, no como SATURADO.
    fallo_bot: bool = False
    # No se sabe cuánto consumió (puede haberse facturado): la llamada lanzó un error, se cortó
    # con Ctrl+C, o quedó sin respuesta a tiempo o con un 502/504 de la pasarela.
    consumo_perdido: bool = False
    parte: str = ""        # qué parte del bot la hizo (``PARTE_*``, ``PREFIJO_AGENTE``)
    inicio_s: float = 0.0  # segundos desde que empezó el turno: dos que se traslapan fueron a la vez


@dataclass
class ResultadoPregunta:
    id: str
    tipo: str
    respuesta: str
    herramientas_usadas: list[str] = field(default_factory=list)  # tools_used del orquestador
    # De esas, las que pidió el modelo (las demás las consultó el código). None: sin dato (corrida anterior).
    herramientas_pedidas: list[str] | None = None
    saturado: bool = False
    negativa_por_patron: bool = False  # heurística: requiere revisión manual
    revisar_a_mano: bool = False
    rechazo_falso: bool = False
    herramientas_ok: bool | None = None
    valores: dict[str, bool] = field(default_factory=dict)
    prohibidos: list[str] = field(default_factory=list)  # valores_prohibidos que aparecieron
    # Chequeos automáticos restantes (None = no aplica a esta pregunta)
    negativa_ok: bool | None = None
    valores_ok: bool | None = None
    fuentes_ok: bool | None = None
    enrutamiento_ok: bool | None = None  # todos los chequeos que aplican; None si ninguno aplica
    # Pregunta enviada
    provisional: bool = False
    # Motivo de «falta de insumo» del banco: corre, pero no se juzga ni entra en la precisión
    falta_insumo: str | None = None
    texto_enviado: str = ""
    turnos_previos: int = 0
    sesion: str | None = None  # "simulada" si se envió con la sesión simulada
    usuario: str = ""
    fuentes: list[str] = field(default_factory=list)
    propuesta_pendiente: bool = False
    # Consumo del último turno
    respuesta_fija: bool = False  # sin llamadas al modelo (bienvenida, cómo subir...)
    llamadas_llm: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    tokens_total: int = 0
    tokens_estimados: bool = False
    sin_usage: bool = False
    latencia_s: float = 0.0       # de respond() completo, herramientas incluidas
    latencia_llm_s: float = 0.0   # suma de las llamadas al modelo
    # Consumo de los turnos previos de la conversación: no se miden, pero se pagan
    llamadas_llm_previas: int = 0
    tokens_entrada_previos: int = 0
    tokens_salida_previos: int = 0
    # De esas llamadas previas, cuántas rechazó el proveedor sin cobrar y cuántas tienen consumo
    # desconocido (las demás son cobradas). Una fila vieja sin estos campos se deduce
    # (``clases_llamadas``).
    llamadas_rechazadas_previas: int = 0
    llamadas_consumo_desconocido_previas: int = 0
    # Tokens ``[entrada, salida]`` de los turnos previos, por modelo (cada agente puede usar otro).
    por_modelo_previos: dict[str, list[int]] = field(default_factory=dict)
    proveedores: list[str] = field(default_factory=list)
    modelos: list[str] = field(default_factory=list)
    llamadas: list[dict[str, Any]] = field(default_factory=list)
    escrituras_bloqueadas: list[str] = field(default_factory=list)
    error: str | None = None
    # Llamadas a herramientas MCP que fallaron por infraestructura en la pregunta (cualquier turno):
    # ``[{"servidor", "herramienta", "causa"}]``. Si hay alguna, ``error`` dice la primera.
    fallas_herramientas: list[dict[str, str]] = field(default_factory=list)
    # Respuesta fallida por culpa de la petición del bot: el proveedor la rechazó con HTTP 400,
    # 413 o 422, o quedó sin respuesta a tiempo por segunda vez («sin respuesta a tiempo, dos
    # veces»). No es SATURADO: cuenta como incorrecta (el juez la califica así sin llamar al
    # modelo juez). Vale la causa, p. ej. «HTTP 400». Si pasó en un turno previo de la
    # conversación lleva delante «turno previo: » (y el turno medido no se envió).
    fallo_bot: str | None = None
    # Si quedó SATURADO, por qué: «HTTP 429», «HTTP 503», «conexión», «sin respuesta a tiempo»
    # (la primera vez; se puede repetir)... con «turno previo: » delante si pasó en un turno previo.
    causa_saturado: str | None = None
    # Intento de esta fila (1 la primera vez; sube al repetirla con --repetir-saturadas).
    intento: int = 1
    # Cuántos intentos de esta pregunta, contando este, quedaron sin respuesta a tiempo. Con 2 o
    # más el ejecutor la cuenta como falla del bot.
    sin_respuesta_a_tiempo: int = 0
    # Alguna llamada de la pregunta (o de sus turnos previos) lanzó un error y su consumo no se
    # conoce.
    consumo_perdido: bool = False
    inicio: str = ""
    # Cómo atendió el motor el turno medido (``Rastro`` de app/domain/services/piezas/turno.py).
    # ``agentes`` None: sin dato (corrida anterior, o el turno no se envió); lista vacía: no se llamó a
    # ninguno. Lista vacía y ``ruta`` None: la contestó un texto fijo antes de elegir ruta.
    ruta: str | None = None
    agentes: list[str] | None = None
    agentes_fallaron: list[str] = field(default_factory=list)  # de una mixta: los que no entregaron
    temas: list[str] = field(default_factory=list)
    clasificada: bool = False  # se le preguntó al clasificador
    es_del_tema: float | None = None  # None: no se clasificó o el clasificador no respondió
    probabilidades: dict[str, float] = field(default_factory=dict)  # tema → probabilidad
    # Lo que recibió en la primera vuelta el agente que respondió. None: sin dato (corrida anterior);
    # lista vacía: lo contestó un texto fijo o respondieron varios agentes.
    herramientas_ofrecidas: list[str] | None = None
    bloques_prompt: list[str] | None = None  # los de ``prompt_por_pregunta``; vacía también si no lo usa
    # Por qué no respondió el clasificador en cada turno en que falló («turno previo: …» si no es el
    # medido). La pregunta la atendió el agente general.
    fallas_clasificador: list[str] = field(default_factory=list)
    # ``consumo_por_componente`` del turno medido; None: corrida anterior.
    consumo_por_componente: dict[str, dict[str, Any]] | None = None

    @classmethod
    def desde_dict(cls, datos: dict[str, Any]) -> "ResultadoPregunta":
        validos = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in datos.items() if k in validos})

    def como_dict(self) -> dict[str, Any]:
        return asdict(self)


COLUMNAS_PREGUNTA = [
    "id", "tipo", "provisional", "sesion", "turnos_previos", "texto_enviado", "respuesta",
    "herramientas_usadas", "herramientas_pedidas", "fuentes", "saturado", "error", "negativa_por_patron", "revisar_a_mano",
    "rechazo_falso", "herramientas_ok", "negativa_ok", "valores_ok", "prohibidos", "fuentes_ok", "enrutamiento_ok",
    "respuesta_fija", "llamadas_llm", "tokens_entrada", "tokens_salida", "tokens_total",
    "tokens_estimados", "sin_usage", "latencia_s", "latencia_llm_s", "proveedores", "modelos",
    "propuesta_pendiente", "falta_insumo", "llamadas_llm_previas", "tokens_entrada_previos",
    "tokens_salida_previos", "fallo_bot", "causa_saturado", "consumo_perdido",
    "intento", "sin_respuesta_a_tiempo", "ruta", "agentes", "agentes_fallaron", "temas", "clasificada",
    "es_del_tema", "probabilidades", "herramientas_ofrecidas", "bloques_prompt", "fallas_clasificador",
    "consumo_por_componente",
]

METRICAS = [
    "preguntas", "con_chequeo", "enrutamiento_ok", "precision_enrutamiento", "saturadas", "errores",
    "fallos_bot", "rechazos_falsos", "base_rechazo", "tasa_rechazo_falso", "negativas_a_revisar", "respuestas_fijas",
    "llamadas_llm", "tokens_entrada", "tokens_salida", "tokens_total",
    "latencia_p50_s", "latencia_p95_s",
]
COLUMNAS_RESUMEN = ["ambito", *METRICAS]


# Una celda de texto que empieza así la toma una hoja de cálculo como fórmula (la respuesta del
# bot o el texto enviado podrían ejecutar algo al abrir el CSV): lleva un apóstrofo delante.
INICIO_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _celda(valor: Any) -> Any:
    if isinstance(valor, list):
        valor = "; ".join(str(v) for v in valor)
    elif isinstance(valor, dict):
        valor = json.dumps(valor, ensure_ascii=False)
    elif valor is None:
        return ""
    if isinstance(valor, str) and valor.startswith(INICIO_FORMULA):
        return "'" + valor
    return valor


def csv_preguntas(resultados: list[dict[str, Any]]) -> str:
    salida = io.StringIO()
    escritor = csv.DictWriter(salida, fieldnames=COLUMNAS_PREGUNTA, extrasaction="ignore")
    escritor.writeheader()
    for r in resultados:
        escritor.writerow({c: _celda(r.get(c)) for c in COLUMNAS_PREGUNTA})
    return salida.getvalue()


def csv_resumen(corrida: dict[str, Any]) -> str:
    salida = io.StringIO()
    escritor = csv.DictWriter(salida, fieldnames=COLUMNAS_RESUMEN, extrasaction="ignore")
    escritor.writeheader()
    filas = [("global", corrida["global"])]
    filas += [(f"categoria:{k}", v) for k, v in sorted(corrida["por_categoria"].items())]
    filas.append(("provisionales", corrida["provisionales"]["metricas"]))
    for ambito, m in filas:
        escritor.writerow({"ambito": ambito, **{c: _celda(m.get(c)) for c in METRICAS}})
    return salida.getvalue()


_ERRORES_SO = {
    "ENOENT": "no existe", "EACCES": "no hay permiso", "EPERM": "no hay permiso",
    "ENOSPC": "no queda espacio en el disco", "EROFS": "el disco es de solo lectura",
    "EISDIR": "es una carpeta, no un archivo", "ENOTDIR": "una parte de la ruta no es una carpeta",
    "EEXIST": "ya existe",
}


def motivo_error_so(exc: OSError) -> str:
    """El motivo de un error del sistema operativo en español («no existe», «no hay permiso»...)."""
    import errno

    nombre = errno.errorcode.get(exc.errno or 0, "")
    return _ERRORES_SO.get(nombre) or (exc.strerror or type(exc).__name__)


# Lo único del entorno que reciben los subprocesos de git: el paquete carga el .env (con llaves) en
# el entorno y git no necesita ninguna (lista blanca, como segunda_opinion.entorno_para_claude).
VARIABLES_GIT = frozenset({"PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR", "SYSTEMROOT"})


def entorno_git(entorno: dict[str, str] | None = None) -> dict[str, str]:
    """El entorno mínimo para correr git: ``VARIABLES_GIT`` y las ``LC_*``, sin llaves."""
    entorno = dict(os.environ if entorno is None else entorno)
    return {k: v for k, v in entorno.items() if k in VARIABLES_GIT or k.startswith("LC_")}


def mensaje_error_so(exc: OSError, que_hacer: str = "Revisa la ruta y los permisos.") -> str:
    """Un error del sistema operativo en español: «No se pudo leer o escribir <ruta>: <motivo>. <qué hacer>»."""
    motivo = motivo_error_so(exc)
    ruta = f" {exc.filename}" if exc.filename else ""
    return f"No se pudo leer o escribir{ruta}: {motivo}. {que_hacer}"


def escribir_atomico(ruta: Path, contenido: str) -> None:
    temporal = ruta.with_name(ruta.name + ".tmp")
    temporal.write_text(contenido, encoding="utf-8")
    os.replace(temporal, ruta)


def leer_corrida(ruta: str | os.PathLike[str]) -> dict[str, Any]:
    """Lee ``corrida.json`` (o la carpeta que lo contiene) y comprueba su esquema."""
    ruta = Path(ruta)
    if ruta.is_dir():
        ruta = ruta / ARCHIVO_CORRIDA
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    if datos.get("esquema") != ESQUEMA:
        raise ValueError(f"{ruta}: esquema {datos.get('esquema')!r}, se esperaba {ESQUEMA!r}")
    return datos


def leer_avance(ruta: Path) -> dict[str, dict[str, Any]]:
    """Resultados ya terminados por id (la última línea de cada id manda)."""
    hechos: dict[str, dict[str, Any]] = {}
    if not ruta.is_file():
        return hechos
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea:
            continue
        try:
            datos = json.loads(linea)
        except ValueError:
            continue  # una línea cortada por la interrupción no cuenta como hecha
        if isinstance(datos, dict) and datos.get("id"):
            hechos[datos["id"]] = datos
    return hechos


def _ahora_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class LibroConsumo:
    """Libro de consumo solo-agregar (``consumo_bot.jsonl``): una línea por llamada al modelo.

    Cada línea se escribe y se lleva al disco (``fsync``) en el momento de la llamada, así una
    interrupción no pierde lo ya pagado. Nunca se reescribe ni se borra una línea. ``contexto``
    fija la pregunta, el turno y el intento de las llamadas que siguen."""

    def __init__(self, ruta: Path, *, componente: str = "bot", corrida: str = "",
                 ahora=None) -> None:
        self.ruta = Path(ruta)
        self.componente = componente
        self.corrida = corrida
        self._ahora = ahora or _ahora_iso
        self._contexto: dict[str, Any] = {"pregunta": None, "turno": None, "medido": None, "intento": None}
        self._candado = threading.Lock()  # varios agentes pueden terminar a la vez

    def contexto(self, **valores: Any) -> None:
        self._contexto.update(valores)

    def anotar(self, llamada: "LlamadaLLM") -> dict[str, Any]:
        linea = {
            "fecha": self._ahora(), "componente": self.componente, "corrida": self.corrida,
            "proveedor": llamada.proveedor or None, "modelo": llamada.modelo or None,
            "pregunta": self._contexto.get("pregunta"), "turno": self._contexto.get("turno"),
            "medido": self._contexto.get("medido"), "intento": self._contexto.get("intento"),
            "tokens_entrada": int(llamada.tokens_entrada or 0), "tokens_salida": int(llamada.tokens_salida or 0),
            "ok": not (llamada.saturado or llamada.consumo_perdido),
            "causa": llamada.causa, "estimado": bool(llamada.estimado),
            "consumo_perdido": bool(llamada.consumo_perdido), "parte": llamada.parte or None,
        }
        linea["cobro"] = cobro_de(linea)
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        with self._candado, self.ruta.open("a", encoding="utf-8") as f:
            f.write(json.dumps(linea, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return linea


def leer_libro(ruta: Path) -> list[dict[str, Any]]:
    """Las líneas del libro de consumo (una línea cortada por una interrupción se ignora)."""
    lineas: list[dict[str, Any]] = []
    if not Path(ruta).is_file():
        return lineas
    for texto in Path(ruta).read_text(encoding="utf-8").splitlines():
        texto = texto.strip()
        if not texto:
            continue
        try:
            datos = json.loads(texto)
        except ValueError:
            continue
        if isinstance(datos, dict):
            lineas.append(datos)
    return lineas


def sumar_libro(lineas: list[dict[str, Any]]) -> dict[str, Any]:
    """Lo pagado según el libro, con las llamadas separadas por clase (``cobro_de``):

    - ``llamadas_cobradas``: con consumo conocido; los tokens son solo de estas. Es la
      cifra de «llamadas pagadas».
    - ``llamadas_rechazadas``: el proveedor las rechazó sin cobrar (0 tokens).
    - ``llamadas_consumo_desconocido`` (= ``consumo_perdido``): pudieron cobrarse y no se sabe
      cuánto; no entran en la suma y dejan el costo incompleto para quien lo muestre.
    - ``llamadas``: todos los intentos (las tres clases juntas); no es lo pagado.
    - ``por_modelo``: los tokens de las cobradas por modelo (``tokens_por_modelo``)."""
    cobradas = [x for x in lineas if cobro_de(x) == COBRO_COBRADA]
    desconocidas = sum(1 for x in lineas if cobro_de(x) == COBRO_DESCONOCIDO)
    entrada = sum(int(x.get("tokens_entrada") or 0) for x in cobradas)
    salida = sum(int(x.get("tokens_salida") or 0) for x in cobradas)
    return {
        "fuente": ARCHIVO_CONSUMO_BOT,
        "llamadas": len(lineas),
        "llamadas_cobradas": len(cobradas),
        "llamadas_rechazadas": sum(1 for x in lineas if cobro_de(x) == COBRO_RECHAZADA),
        "llamadas_consumo_desconocido": desconocidas,
        "tokens_entrada": entrada,
        "tokens_salida": salida,
        "tokens_total": entrada + salida,
        "por_modelo": tokens_por_modelo(lineas),
        "consumo_perdido": desconocidas,
    }
