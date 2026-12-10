"""Juez de la corrida: califica cada respuesta con la rúbrica de ``evaluacion.rubrica``.

Corre sobre un ``corrida.json`` ya guardado, nunca dentro de la corrida, y SOLO con una opción
explícita (gasta crédito del proveedor del juez):

    python -m evaluacion.juez --judge evaluacion/resultados/<corrida>/corrida.json

Por pregunta: la evidencia (pregunta, turnos previos, respuesta esperada, valores calculados de
la copia de la API, criterio del revisor y la respuesta del bot) va al juez como datos; el juez
da la probabilidad de «sí» de cada criterio que aplica (exactitud, unidades, alcance, claridad).
La herramienta sale del chequeo automático de la corrida y el largo se cuenta aquí. Resultado:
``correcta``, ``parcial`` (falla solo claridad) o ``incorrecta``. Un criterio con confianza baja
marca la pregunta como ``dudosa`` (para revisarla o pasarla a un juez más fuerte). Una fila que
el ejecutor marcó con ``fallo_bot`` (el proveedor rechazó la llamada por un error del bot, p. ej.
«HTTP 400» o «sin respuesta a tiempo, dos veces») es ``incorrecta`` sin llamar al juez.

Antes de la primera llamada comprueba que la corrida no tenga errores del banco (``errores_banco``:
esa corrida no se juzga, se repite), que el banco sea el mismo de la corrida (huella sha256;
``--permitir-banco-distinto`` lo salta y queda registrado), que ``TYPESAFE_API_KEY`` tenga una
llave y no esté vacía ni con un valor de plantilla («COMPLETAR»), y que el modelo del juez tenga
precio en ``PRECIOS_LLM`` (``--sin-precio`` lo salta y queda registrado): el costo es obligatorio
para el informe. Si algo falta, termina con código 2 sin gastar.

Ante el primer 401 (llave inválida), 402 (sin crédito) o 403 (sin permiso) de TypeSafe se
detiene (código 2): guarda lo hecho, no marca FAILED las preguntas que no alcanzó a llamar y
dice qué revisar; al corregirlo, el mismo comando sigue donde quedó.

No invoca el bot, ni la base de datos, ni MCP, y no modifica la corrida: escribe al lado
``<corrida>.juez.json`` y ``<corrida>.juez.csv``, y agrega una línea por llamada a JEV en
``consumo_juez.jsonl`` (libro solo-agregar de la carpeta de la corrida; ``--rehacer`` no lo
borra). Es reanudable: al repetir el comando, de lo anterior solo se conservan las JUZGADA cuya
respuesta sigue igual en la corrida (huella ``respuesta_sha256``: sha256 de la respuesta del bot,
``fallo_bot`` y ``falta_insumo``); las FAILED, las que faltan y las JUZGADA cuya respuesta cambió
se vuelven a juzgar. SATURADO, ERROR_CORRIDA, NO_REFERENCE y FALTA_INSUMO se recalculan siempre
desde la corrida: después de repetir las saturadas o las fallas técnicas con el ejecutor
(``--reanudar --repetir-saturadas``), las que ya tienen respuesta se juzgan. ``--rehacer``
descarta lo anterior. Un juicio hecho con otra configuración (rúbrica, versión de la evidencia,
modelo, umbral, confianza mínima, una llamada por criterio, tope de caracteres, largo máximo o
banco) no se mezcla.

Sin reintentos dentro de la librería de JEV: así cada llamada facturable queda en el libro; el
reintento es repetir el comando (solo vuelve a juzgar las FAILED).

Costo: con los tokens que informa el juez y el precio del modelo pedido (el fijado; TypeSafe
puede devolver otro nombre, que se registra aparte) en ``PRECIOS_LLM``. El resumen trae
``consumo`` (las filas vigentes) y ``consumo_pagado`` (todo lo del libro, incluidas las llamadas
que terminaron en FAILED y las de pasadas anteriores). Una llamada que pudo cobrarse sin que se
conozca su consumo (sin respuesta a tiempo, HTTP 5xx, una excepción inesperada o Ctrl+C a mitad
de la llamada) queda en el libro con ``consumo_perdido: true`` y ``costo_usd`` None (con ``causa``:
solo la clase del error o el código), la fila con ``consumo_perdido`` y el resumen con
``consumo.costo_incompleto`` y ``consumo.consumo_perdido`` / ``consumo_pagado.consumo_perdido``
(cuántas): el costo del juez queda incompleto. Un 4xx (p. ej. 429) no se cobra y no se anota.

Salida: 0 si el juicio quedó completo, 1 si quedan FAILED o preguntas sin juzgar (se repite el
mismo comando), 2 si no se pudo empezar, si TypeSafe respondió 401, 402 o 403, o si no se pudo
leer o escribir un archivo, 130 si se interrumpió.

Variables: ``TYPESAFE_API_KEY``, ``JUEZ_MODELO`` (``jev-1.13.0``), ``PRECIOS_LLM``,
``JUEZ_PAUSA_S`` (1), ``JUEZ_UMBRAL`` (0.5), ``JUEZ_CONFIANZA_MIN`` (0.5), ``JUEZ_MAX_CHARS``
(2500), ``JUEZ_MAX_PALABRAS`` (150).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.adapters.llm.consumo import costo_usd
from evaluacion.banco import ErrorBanco, Pregunta, cargar_banco, sha256_banco
from evaluacion.chequeos import es_saturado
from evaluacion.esquema import (
    COBRO_COBRADA, COBRO_DESCONOCIDO, COBRO_RECHAZADA, cobro_de, escribir_atomico, leer_corrida, mensaje_error_so,
    motivo_error_so,
)
from evaluacion.juez_jev import (
    CAUSA_INTERRUMPIDA, PROVEEDOR, ErrorAccesoJev, ErrorEvaluador, ErrorPreparacionJev, EvaluadorJev, UsoLlamada,
    llave_de_plantilla,
    modelo_configurado,
)
from evaluacion.rubrica import (
    CORRECTA, CRITERIOS, INCORRECTA, MAX_CHARS, MAX_PALABRAS, PARCIAL, aplica, calificar, componentes_huella,
    contar_palabras, evidencia, huella_rubrica,
)

ESQUEMA_JUEZ = "colflux-eval-juez/3"
SUFIJO_JSON = ".juez.json"
SUFIJO_CSV = ".juez.csv"
LIBRO_CONSUMO = "consumo_juez.jsonl"
ENV_JUEZ = "~/colflux-eval/juez.env"
REPO = Path(__file__).resolve().parents[1]

AYUDA = """Juez de la corrida: califica cada respuesta del bot con la rúbrica (exactitud, unidades,
alcance, claridad; la herramienta y el largo se miden sin juez). Corre sobre una corrida ya
guardada, fuera de Docker, y gasta crédito de TypeSafe. Los paréntesis cargan juez.env solo para
ese comando, así la llave no queda en tu terminal:

    ( . ~/colflux-eval/juez.env && .venv/bin/python -m evaluacion.juez \\
        --judge evaluacion/resultados/<corrida> )

Antes de la primera llamada comprueba que la corrida no tenga errores del banco, que el banco
sea el de la corrida, que TYPESAFE_API_KEY tenga una llave (no vacía ni «COMPLETAR») y que el
modelo del juez tenga precio en PRECIOS_LLM; si algo falta, termina con código 2 sin gastar.
Ante el primer 401 (llave inválida), 402 (sin crédito) o 403 (sin permiso) de TypeSafe se
detiene, guarda lo hecho y dice qué revisar.

Es reanudable: al repetir el mismo comando solo juzga las FAILED, las que faltan y las que
cambiaron en la corrida (p. ej. saturadas repetidas con el ejecutor). Con --rehacer juzga todo
de nuevo. Escribe junto a la corrida corrida.juez.json, corrida.juez.csv y el libro de consumo
consumo_juez.jsonl (una línea por llamada a JEV; nunca se borra).

Código de salida: 0 juicio completo; 1 quedan FAILED o preguntas sin juzgar (repite el mismo
comando); 2 no se pudo empezar, TypeSafe respondió 401/402/403, o no se pudo leer o escribir un
archivo; 130 interrumpido.

Variables (en juez.env): TYPESAFE_API_KEY, JUEZ_MODELO (jev-1.13.0), PRECIOS_LLM, JUEZ_PAUSA_S (1),
JUEZ_UMBRAL (0.5), JUEZ_CONFIANZA_MIN (0.5), JUEZ_MAX_CHARS (2500), JUEZ_MAX_PALABRAS (150).
Guía completa: evaluacion/GUIA_CORRIDA.txt.
"""

PAUSA_S = 1.0
UMBRAL = 0.5
CONFIANZA_MIN = 0.5
MAX_MOTIVO = 300

JUZGADA, FAILED, SATURADO = "JUZGADA", "FAILED", "SATURADO"
ERROR_CORRIDA, NO_REFERENCE, FALTA_INSUMO = "ERROR_CORRIDA", "NO_REFERENCE", "FALTA_INSUMO"
# Al reanudar solo se conservan las JUZGADA con la misma huella de respuesta; lo demás se
# recalcula desde la corrida o se vuelve a juzgar (ver ``juzgar_corrida``).

COLUMNAS_CSV = ["id", "tipo", "outcome", "resultado", "dudosa", *CRITERIOS, "motivo",
                "modelo", "modelo_devuelto", "llamadas", "tokens_entrada", "tokens_salida", "costo_usd"]

# Nombres legibles de lo que forma la huella del juicio (para decir qué cambió).
_NOMBRES_HUELLA = {"rubrica": "rúbrica", "modelo": "modelo", "max_palabras": "largo máximo",
                   "umbral": "umbral", "confianza_min": "confianza mínima", "por_criterio": "una llamada por criterio",
                   "max_chars": "tope de caracteres", "banco_sha256": "banco",
                   "version_evidencia": "versión de la evidencia"}


class ErrorJuez(Exception):
    """Algo que impide juzgar. El texto es «<motivo>. <qué hacer>» y la consola le antepone
    «No se pudo juzgar: »."""


class JuicioDetenido(ErrorJuez):
    """TypeSafe respondió 401, 402 o 403 a mitad del juicio: se guardó lo hecho y se detuvo. La
    consola le antepone «Juicio detenido: »."""


@dataclass
class ResultadoJuez:
    id: str
    tipo: str
    outcome: str
    resultado: str | None = None          # correcta | parcial | incorrecta (solo JUZGADA)
    dudosa: bool = False
    criterios: dict[str, Any] | None = None
    motivo: str = ""
    proveedor: str = ""
    modelo: str = ""                      # el pedido (fijado); el precio se busca con este
    modelo_devuelto: str = ""             # el que dice la respuesta de JEV
    llamadas: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    costo_usd: float | None = 0.0         # None: el modelo del juez no tiene precio configurado
    provisional: bool = False
    fallo_bot: str | None = None          # causa que marcó el ejecutor (la fila es incorrecta)
    respuesta_sha256: str = ""            # huella de la respuesta juzgada (ver ``huella_respuesta``)
    consumo_perdido: bool = False         # alguna llamada pudo cobrarse sin que se conozca su consumo

    def como_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Config:
    umbral: float = UMBRAL
    confianza_min: float = CONFIANZA_MIN
    pausa_s: float = PAUSA_S
    max_chars: int = MAX_CHARS
    max_palabras: int = MAX_PALABRAS
    max_llamadas: int | None = None
    por_criterio: bool = False
    modelo: str | None = None  # JUEZ_MODELO (None: el predeterminado)
    sin_precio: bool = False   # juzgar aunque el modelo no tenga precio (queda registrado)

    @classmethod
    def desde_entorno(cls) -> "Config":
        e = os.environ

        def numero(nombre: str, tipo: Callable[[str], Any], defecto: Any) -> Any:
            valor = (e.get(nombre) or "").strip()
            if not valor:
                return defecto
            try:
                return tipo(valor)
            except ValueError:
                raise ErrorJuez(f"{nombre}={valor!r} no es un número válido. Corrígelo en {ENV_JUEZ} "
                                "(punto decimal, p. ej. 0.5) y repite el comando") from None

        return cls(umbral=numero("JUEZ_UMBRAL", float, UMBRAL),
                   confianza_min=numero("JUEZ_CONFIANZA_MIN", float, CONFIANZA_MIN),
                   pausa_s=numero("JUEZ_PAUSA_S", float, PAUSA_S),
                   max_chars=numero("JUEZ_MAX_CHARS", int, MAX_CHARS),
                   max_palabras=numero("JUEZ_MAX_PALABRAS", int, MAX_PALABRAS),
                   modelo=(e.get("JUEZ_MODELO") or "").strip() or None)

    @property
    def modelo_efectivo(self) -> str:
        return self.modelo or modelo_configurado()


# ---------------------------------------------------------------- secretos

_SUFIJOS_SECRETO = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD")


def _secretos() -> list[str]:
    valores = {v for k, v in os.environ.items() if v and len(v) >= 8 and k.upper().endswith(_SUFIJOS_SECRETO)}
    return sorted(valores, key=len, reverse=True)


def limpiar(texto: str) -> str:
    """Quita de un texto de salida cualquier valor de llave o token del entorno."""
    for s in _secretos():
        texto = texto.replace(s, "[oculto]")
    return re.sub(r"\b(?:sk|gsk|csk|AIza)[-_A-Za-z0-9]{16,}", "[oculto]", texto)


# ---------------------------------------------------------------- formato para personas

def numero_co(valor: float | int, decimales: int = 0) -> str:
    """Número con formato colombiano: punto de miles y coma decimal (12.345,6)."""
    texto = f"{valor:,.{decimales}f}"
    return texto.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def porcentaje_co(tasa: float | None) -> str:
    return "sin datos" if tasa is None else f"{numero_co(tasa * 100, 1)} %"


def usd_co(valor: float | None) -> str:
    """Dinero con el mismo formato del informe: 2 decimales desde USD 0,10; por debajo, 3 cifras
    significativas; «USD 0,00» si es cero. Es copia de la regla de ``evaluacion.informe`` (no se
    importa: el informe es un módulo grande que no debe cargarse para juzgar); si cambia allá,
    cámbiala aquí."""
    if valor is None:
        return "sin precio"
    if valor == 0:
        return "USD 0,00"
    if abs(valor) >= 0.1:
        return f"USD {numero_co(valor, 2)}"
    decimales = max(2, 2 - math.floor(math.log10(abs(valor))))
    texto = f"{valor:.{decimales}f}".rstrip("0")
    if len(texto.split(".")[1]) < 2:
        texto = f"{valor:.2f}"
    return "USD " + texto.replace(".", ",")


def lista_co(nombre: str, ids: list[str], vacio: str = "ninguna") -> str:
    """«FAILED 2: S01, S02» o «FAILED: ninguna»."""
    return f"{nombre} {len(ids)}: {', '.join(ids)}" if ids else f"{nombre}: {vacio}"


# ---------------------------------------------------------------- juicio de una pregunta

def huella_respuesta(r: dict[str, Any]) -> str:
    """sha256 de lo que el juez califica de una fila de la corrida: la respuesta del bot,
    ``fallo_bot`` y ``falta_insumo``. Si cambia (p. ej. la fila se repitió con el ejecutor), un
    juicio anterior de esa fila ya no vale."""
    contenido = json.dumps({"respuesta": r.get("respuesta") or "", "fallo_bot": r.get("fallo_bot") or None,
                            "falta_insumo": r.get("falta_insumo") or None}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(contenido.encode("utf-8")).hexdigest()


def clasificar(pregunta: Pregunta | None, r: dict[str, Any]) -> ResultadoJuez | None:
    """Resultado sin llamar al juez, o None si hay que juzgar.

    Orden (cada fila sale una sola vez): falta de insumo; falla del bot (``fallo_bot``, cuenta
    como ``incorrecta``); SATURADO; falla de infraestructura de la corrida; sin respuesta
    esperada; respuesta vacía (``incorrecta``). Falta de insumo, SATURADO, ERROR_CORRIDA y
    NO_REFERENCE quedan fuera de las tasas."""
    base = {"id": r["id"], "tipo": r.get("tipo") or (pregunta.tipo if pregunta else ""),
            "provisional": bool(r.get("provisional")), "respuesta_sha256": huella_respuesta(r)}
    respuesta = (r.get("respuesta") or "").strip()
    con_referencia = pregunta is not None and bool((pregunta.respuesta_esperada or "").strip())
    falta = r.get("falta_insumo") or (pregunta.falta_insumo if pregunta else None)
    if falta:
        return ResultadoJuez(**base, outcome=FALTA_INSUMO, motivo=f"falta de insumo: {falta}")
    if r.get("fallo_bot") and con_referencia:
        causa = limpiar(str(r["fallo_bot"]))[:MAX_MOTIVO]
        return ResultadoJuez(**base, outcome=JUZGADA, resultado=INCORRECTA, fallo_bot=causa,
                             motivo=f"el bot falló: {causa}")
    if r.get("saturado") or es_saturado(respuesta):
        return ResultadoJuez(**base, outcome=SATURADO, motivo="saturado: no se juzga")
    if r.get("error"):
        return ResultadoJuez(**base, outcome=ERROR_CORRIDA, motivo="falla de infraestructura en la corrida")
    if not con_referencia:
        return ResultadoJuez(**base, outcome=NO_REFERENCE, motivo="sin respuesta esperada")
    if not respuesta:
        return ResultadoJuez(**base, outcome=JUZGADA, resultado=INCORRECTA, motivo="respuesta vacía")
    return None


def _costo(cfg: Config, entrada: int, salida: int) -> float | None:
    precio = costo_usd(cfg.modelo_efectivo, entrada, salida)
    return None if precio is None else round(precio, 8)


def linea_consumo(cfg: Config, id_pregunta: str, uso: UsoLlamada) -> dict[str, Any]:
    """Una línea del libro ``consumo_juez.jsonl``: una llamada contestada por JEV."""
    return {"fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"), "componente": "juez",
            "proveedor": PROVEEDOR, "modelo": cfg.modelo_efectivo, "modelo_devuelto": uso.modelo_devuelto,
            "pregunta": id_pregunta, "tokens_entrada": uso.tokens_entrada, "tokens_salida": uso.tokens_salida,
            "costo_usd": _costo(cfg, uso.tokens_entrada, uso.tokens_salida), "ok": bool(uso.ok),
            "causa": None, "consumo_perdido": False}


def linea_perdida(cfg: Config, id_pregunta: str, causa: str) -> dict[str, Any]:
    """Una línea del libro para una llamada que pudo cobrarse sin que se conozca su consumo:
    costo None (desconocido, no 0) y ``consumo_perdido``. ``causa`` es solo la clase del error o
    el código HTTP, nunca texto de la petición o de la respuesta."""
    return {"fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"), "componente": "juez",
            "proveedor": PROVEEDOR, "modelo": cfg.modelo_efectivo, "modelo_devuelto": None,
            "pregunta": id_pregunta, "tokens_entrada": 0, "tokens_salida": 0, "costo_usd": None, "ok": False,
            "causa": limpiar(causa)[:MAX_MOTIVO], "consumo_perdido": True}


def juzgar_una(pregunta: Pregunta, r: dict[str, Any], valores: list[Any], evaluador: Any,
               cfg: Config, parametros: dict[str, Any] | None = None,
               anotar: Callable[[dict[str, Any]], None] | None = None) -> ResultadoJuez:
    """Una pregunta. Un fallo del juez es FAILED; solo lanza ``ErrorAccesoJev`` (401/402/403:
    hay que detener el juicio) y ``KeyboardInterrupt``. ``anotar`` recibe una línea de consumo
    por cada llamada contestada, también si la pregunta termina en FAILED, y una con
    ``consumo_perdido`` por la llamada que pudo cobrarse sin que se conozca su consumo."""
    res = ResultadoJuez(id=r["id"], tipo=r.get("tipo") or pregunta.tipo, outcome=FAILED,
                        provisional=bool(r.get("provisional")), proveedor=PROVEEDOR, modelo=cfg.modelo_efectivo,
                        respuesta_sha256=huella_respuesta(r))
    aplican = aplica(pregunta, valores)
    estado = evidencia(pregunta, r, valores, cfg.max_chars, parametros)

    def consumir(usos: list[UsoLlamada]) -> None:
        for uso in usos:
            if anotar:
                anotar(linea_consumo(cfg, res.id, uso))
        if usos:
            res.modelo_devuelto = usos[-1].modelo_devuelto
            res.llamadas = len(usos)
            res.tokens_entrada = sum(u.tokens_entrada for u in usos)
            res.tokens_salida = sum(u.tokens_salida for u in usos)
            res.costo_usd = _costo(cfg, res.tokens_entrada, res.tokens_salida)

    def perder(causa: str) -> None:
        res.consumo_perdido = True
        if anotar:
            anotar(linea_perdida(cfg, res.id, causa))

    try:
        salida = evaluador.evaluar(estado, [c for c, si in aplican.items() if si])
    except ErrorAccesoJev as exc:
        consumir(list(exc.usos))
        raise
    except ErrorEvaluador as exc:
        res.motivo = limpiar(str(exc))[:MAX_MOTIVO]
        consumir(list(getattr(exc, "usos", None) or []))
        if getattr(exc, "consumo_perdido", False):
            perder(res.motivo)
        return res
    except KeyboardInterrupt as exc:
        # Ctrl+C a mitad de la llamada: pudo cobrarse. La fila no se guarda (queda sin juzgar).
        consumir(list(getattr(exc, "usos", None) or []))
        perder(CAUSA_INTERRUMPIDA)
        raise
    except Exception as exc:  # cualquier otra falla también es FAILED, sin la traza; pudo cobrarse
        res.motivo = limpiar(f"error {type(exc).__name__}")[:MAX_MOTIVO]
        perder(res.motivo)
        return res
    # Un evaluador sin detalle por llamada (p. ej. uno simulado) se anota como una sola línea.
    consumir(list(salida.usos) or [UsoLlamada(salida.modelo, salida.tokens_entrada, salida.tokens_salida)])
    res.llamadas = salida.llamadas
    nota = calificar(salida.probabilidades, aplican, r.get("herramientas_ok"), contar_palabras(r.get("respuesta")),
                     cfg.umbral, cfg.confianza_min, cfg.max_palabras)
    res.outcome, res.resultado, res.dudosa = JUZGADA, nota.resultado, nota.dudosa
    res.criterios = nota.como_dict()["criterios"]
    res.motivo = ", ".join(f"{n} no cumple" for n, c in nota.criterios.items() if c.aplica and not c.cumple)
    return res


# ---------------------------------------------------------------- libro de consumo

def anotar_consumo(ruta: Path, linea: dict[str, Any]) -> None:
    """Agrega una línea al libro (nunca lo reescribe) y la baja a disco."""
    with open(ruta, "a", encoding="utf-8") as libro:
        libro.write(json.dumps(linea, ensure_ascii=False) + "\n")
        libro.flush()
        os.fsync(libro.fileno())


def leer_libro(ruta: Path) -> tuple[list[dict[str, Any]], int]:
    """(líneas del juez, líneas ilegibles). Una línea cortada por una caída se cuenta aparte."""
    if not ruta.is_file():
        return [], 0
    lineas, ilegibles = [], 0
    for texto in ruta.read_text(encoding="utf-8").splitlines():
        if not texto.strip():
            continue
        try:
            linea = json.loads(texto)
        except ValueError:
            ilegibles += 1
            continue
        if isinstance(linea, dict) and linea.get("componente") == "juez":
            lineas.append(linea)
        else:
            ilegibles += 1
    return lineas, ilegibles


def consumo_pagado(lineas: list[dict[str, Any]], ilegibles: int = 0) -> dict[str, Any]:
    """Todo lo del libro, como ``esquema.sumar_libro``: ``costo_incompleto`` es alguna llamada
    sin precio (o una línea ilegible); ``consumo_perdido``, cuántas llamadas pudieron cobrarse
    sin que se conozca su consumo (también dejan el costo incompleto)."""
    perdidas = [x for x in lineas if x.get("consumo_perdido")]
    conocidas = [x for x in lineas if not x.get("consumo_perdido")]
    costos = [x.get("costo_usd") for x in conocidas]
    clases = [cobro_de(x) for x in lineas]
    return {"llamadas": len(lineas),
            "llamadas_fallidas": sum(1 for x in conocidas if not x.get("ok")),
            # Las mismas clases que ``esquema.sumar_libro`` y el informe: cobradas (con consumo
            # conocido, aunque la respuesta no sirviera), rechazadas sin cobro y de consumo desconocido.
            "llamadas_cobradas": clases.count(COBRO_COBRADA),
            "llamadas_cobradas_sin_respuesta_valida": sum(
                1 for x, c in zip(lineas, clases) if c == COBRO_COBRADA and not x.get("ok")),
            "llamadas_rechazadas": clases.count(COBRO_RECHAZADA),
            "llamadas_consumo_desconocido": clases.count(COBRO_DESCONOCIDO),
            "tokens_entrada": sum(int(x.get("tokens_entrada") or 0) for x in lineas),
            "tokens_salida": sum(int(x.get("tokens_salida") or 0) for x in lineas),
            "costo_usd": round(sum(c for c in costos if isinstance(c, (int, float))), 8),
            "costo_incompleto": any(not isinstance(c, (int, float)) for c in costos) or ilegibles > 0,
            "consumo_perdido": len(perdidas),
            "lineas_ilegibles": ilegibles,
            "archivo": LIBRO_CONSUMO}


# ---------------------------------------------------------------- corrida completa

def ruta_juez(ruta_corrida: Path) -> tuple[Path, Path]:
    """(<corrida>.juez.json, <corrida>.juez.csv) junto al JSON de la corrida."""
    ruta = Path(ruta_corrida)
    if ruta.is_dir():
        ruta = ruta / "corrida.json"
    return ruta.with_suffix(SUFIJO_JSON), ruta.with_suffix(SUFIJO_CSV)


def _tasas(filas: list[dict[str, Any]]) -> dict[str, Any]:
    juzgadas = [x for x in filas if x["outcome"] == JUZGADA]
    n = len(juzgadas)
    cuenta = {k: sum(1 for x in juzgadas if x["resultado"] == k) for k in (CORRECTA, PARCIAL, INCORRECTA)}
    return {"juzgadas": n, **cuenta,
            "tasa_correctas": round(cuenta[CORRECTA] / n, 4) if n else None,
            "tasa_aceptables": round((cuenta[CORRECTA] + cuenta[PARCIAL]) / n, 4) if n else None}


def _por_criterio(filas: list[dict[str, Any]]) -> dict[str, Any]:
    salida = {}
    for nombre in CRITERIOS:
        aplicadas = [x["criterios"][nombre] for x in filas
                     if x["outcome"] == JUZGADA and x.get("criterios") and x["criterios"][nombre]["aplica"]]
        cumplen = sum(1 for c in aplicadas if c["cumple"])
        salida[nombre] = {"aplica": len(aplicadas), "cumple": cumplen,
                          "tasa": round(cumplen / len(aplicadas), 4) if aplicadas else None}
    return salida


def resumen(resultados: list[dict[str, Any]], corrida: dict[str, Any],
            libro: tuple[list[dict[str, Any]], int] | None = None) -> dict[str, Any]:
    """Tasas sobre las JUZGADA que no son provisionales; las provisionales van aparte. FAILED,
    SATURADO, ERROR_CORRIDA, NO_REFERENCE y FALTA_INSUMO no están en el denominador.
    ``consumo`` suma las filas vigentes; ``consumo_pagado``, todo el libro de consumo."""
    firmes = [x for x in resultados if not x.get("provisional")]
    por_tipo: dict[str, list[dict[str, Any]]] = {}
    for x in firmes:
        por_tipo.setdefault(x["tipo"], []).append(x)
    conteo: dict[str, int] = {}
    for x in resultados:
        conteo[x["outcome"]] = conteo.get(x["outcome"], 0) + 1
    costos = [x.get("costo_usd") for x in resultados if x.get("llamadas")]
    perdidas = sum(1 for x in resultados if x.get("consumo_perdido"))
    glob = corrida.get("global") or {}
    return {
        "por_outcome": dict(sorted(conteo.items())),
        "calificacion": _tasas(firmes),
        "calificacion_por_categoria": {t: _tasas(f) for t, f in sorted(por_tipo.items())},
        "calificacion_provisionales": _tasas([x for x in resultados if x.get("provisional")]),
        "por_criterio": _por_criterio(firmes),
        "dudosas": [x["id"] for x in resultados if x.get("dudosa")],
        "fallidas": [x["id"] for x in resultados if x["outcome"] == FAILED],
        "falta_insumo": [x["id"] for x in resultados if x["outcome"] == FALTA_INSUMO],
        "fallo_bot": [x["id"] for x in resultados if x.get("fallo_bot")],
        "precision_enrutamiento": {"valor": glob.get("precision_enrutamiento"),
                                   "ok": glob.get("enrutamiento_ok"), "con_chequeo": glob.get("con_chequeo")},
        "consumo": {
            "llamadas": sum(x.get("llamadas") or 0 for x in resultados),
            "tokens_entrada": sum(x.get("tokens_entrada") or 0 for x in resultados),
            "tokens_salida": sum(x.get("tokens_salida") or 0 for x in resultados),
            "costo_usd": round(sum(c for c in costos if c is not None), 8),
            # Sin precio, o alguna fila con una llamada de consumo desconocido (``consumo_perdido``).
            "costo_incompleto": any(c is None for c in costos) or perdidas > 0,
            "consumo_perdido": perdidas,
        },
        "consumo_pagado": consumo_pagado(*(libro or ([], 0))),
    }


_INICIO_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _celda(valor: Any) -> Any:
    """Una celda de texto que una hoja de cálculo tomaría como fórmula lleva un apóstrofo delante."""
    if isinstance(valor, str) and valor.startswith(_INICIO_FORMULA):
        return "'" + valor
    return valor


def csv_juez(resultados: list[dict[str, Any]]) -> str:
    salida = io.StringIO()
    escritor = csv.DictWriter(salida, fieldnames=COLUMNAS_CSV, extrasaction="ignore")
    escritor.writeheader()
    for r in resultados:
        fila = {c: ("" if r.get(c) is None else r.get(c)) for c in COLUMNAS_CSV}
        for nombre in CRITERIOS:
            c = (r.get("criterios") or {}).get(nombre)
            fila[nombre] = ("" if not c else "no aplica" if not c["aplica"]
                            else "cumple" if c["cumple"] else "no cumple")
        escritor.writerow({k: _celda(v) for k, v in fila.items()})
    return salida.getvalue()


def _cargar_previo(ruta: Path, rehacer: bool, huella: str, componentes: dict[str, Any]) -> dict[str, Any] | None:
    if rehacer or not ruta.is_file():
        return None
    try:
        previo = json.loads(ruta.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ErrorJuez(f"el juicio anterior {ruta} no se puede leer ({motivo_error_so(exc)}). Revisa los "
                        "permisos, o repite el comando con --rehacer") from None
    except ValueError:
        raise ErrorJuez(f"{ruta} no se puede leer (está dañado). Bórralo o repite el comando "
                        "con --rehacer") from None
    if previo.get("esquema") != ESQUEMA_JUEZ:
        raise ErrorJuez(f"{ruta} es de otra versión del juez ({previo.get('esquema') or 'sin versión'}). "
                        "Repite el comando con --rehacer para juzgar todo de nuevo")
    if previo.get("rubrica_sha256") != huella:
        antes = previo.get("huella_juicio") or {}
        cambios = [_NOMBRES_HUELLA.get(k, k) for k in sorted(set(antes) | set(componentes))
                   if antes.get(k) != componentes.get(k)] if antes else ["rúbrica o configuración"]
        raise ErrorJuez(f"{ruta} se juzgó con otra configuración (cambió: {', '.join(cambios)}) y no se mezclan "
                        "juicios distintos. Vuelve a la configuración anterior para terminarlo, o repite el "
                        "comando con --rehacer para juzgar todo de nuevo")
    return previo


def carpeta_para_mostrar(ruta: str | os.PathLike[str]) -> str:
    """La carpeta de la corrida relativa al repositorio (donde se corren los comandos), o tal cual."""
    try:
        return str(Path(ruta).resolve().relative_to(REPO))
    except (ValueError, OSError):
        return str(ruta)


def comando_juez(carpeta: str | os.PathLike[str]) -> str:
    """El comando del juez con la forma de la GUIA: juez.env cargado solo en una subshell."""
    return f"( . {ENV_JUEZ} && .venv/bin/python -m evaluacion.juez --judge {carpeta_para_mostrar(carpeta)} )"


def _comprobar_listo(cfg: Config, carpeta: Path) -> None:
    """Lo que tiene que estar antes de gastar: una llave que no sea de plantilla y el precio del
    modelo pedido."""
    llave = (os.environ.get("TYPESAFE_API_KEY") or "").strip()
    if llave_de_plantilla(llave):
        motivo = ("falta TYPESAFE_API_KEY" if not llave.strip("'\"").strip() else
                  "TYPESAFE_API_KEY tiene todavía el valor de la plantilla, no una llave")
        raise ErrorJuez(f"{motivo}. Pon la llave de TypeSafe en {ENV_JUEZ} y corre el juez cargándolo solo para "
                        f"ese comando (los paréntesis):\n    {comando_juez(carpeta)}")
    if not cfg.sin_precio and costo_usd(cfg.modelo_efectivo, 0, 0) is None:
        raise ErrorJuez(f"el modelo del juez «{cfg.modelo_efectivo}» no tiene precio en PRECIOS_LLM y el costo "
                        f"es obligatorio para el informe. Agrégalo en {ENV_JUEZ} (USD por millón de tokens, "
                        "[entrada, salida]) y repite el comando, o usa --sin-precio para juzgar sin costo "
                        "(queda registrado)")


def juzgar_corrida(ruta_corrida: str | os.PathLike[str], cfg: Config | None = None, *, evaluador: Any = None,
                   banco_ruta: str | os.PathLike[str] | None = None, rehacer: bool = False,
                   permitir_banco_distinto: bool = False,
                   dormir: Callable[[float], None] = time.sleep, reloj: Callable[[], float] = time.monotonic,
                   al_terminar: Callable[[ResultadoJuez], None] | None = None) -> dict[str, Any]:
    """Juzga (o reanuda) una corrida guardada y devuelve el documento de ``<corrida>.juez.json``.
    ``evaluador`` se inyecta en las pruebas; si no, se arma JEV, después de comprobar la llave y el
    precio y antes de la primera llamada."""
    cfg = cfg or Config.desde_entorno()
    ruta = Path(ruta_corrida)
    try:
        corrida = leer_corrida(ruta)
    except OSError as exc:
        raise ErrorJuez(f"no se puede leer la corrida {ruta} ({motivo_error_so(exc)}). Revisa la ruta: debe ser "
                        "el corrida.json de la corrida o su carpeta") from None
    except ValueError as exc:
        raise ErrorJuez(f"la corrida {ruta} no es válida ({exc}). Revisa la ruta: debe ser el corrida.json "
                        "de la corrida o su carpeta") from None
    origen = (ruta / "corrida.json") if ruta.is_dir() else ruta
    destino_json, destino_csv = ruta_juez(origen)
    destino_libro = origen.parent / LIBRO_CONSUMO
    if corrida.get("errores_banco"):
        raise ErrorJuez("esta corrida tiene preguntas que no corrieron por errores del banco: corrige el banco y "
                        "repite la corrida con otro --corrida; no se juzga")

    info_banco = (corrida.get("corrida") or {}).get("banco") or {}
    ruta_banco = banco_ruta or info_banco.get("ruta")
    try:
        banco = cargar_banco(ruta_banco)
        sha_usado = sha256_banco(ruta_banco)
    except (ErrorBanco, OSError, TypeError) as exc:
        if isinstance(exc, OSError):
            exc = motivo_error_so(exc)
        if banco_ruta:
            raise ErrorJuez(f"el banco indicado con --banco ({banco_ruta}) no se puede cargar: {exc}. "
                            "Corrige el banco o la ruta y repite el comando") from None
        raise ErrorJuez(f"el banco de la corrida ({ruta_banco or 'no registrado'}) no se puede cargar: {exc}. "
                        "Indica el banco con --banco <ruta> y repite el comando") from None
    sha_corrida = info_banco.get("sha256")
    banco_coincide = None if not sha_corrida else sha_usado == sha_corrida
    if banco_coincide is not True and not permitir_banco_distinto:
        motivo = ("la corrida no registra la huella de su banco" if banco_coincide is None
                  else "el banco no es el mismo con el que se hizo la corrida (su huella sha256 cambió)")
        raise ErrorJuez(f"{motivo}, así que las respuestas esperadas podrían no corresponder. Usa el banco "
                        "de la corrida, o repite el comando con --permitir-banco-distinto si lo haces a "
                        "propósito (queda registrado)")
    preguntas = {p.id: p for p in banco.preguntas}
    calculados = corrida.get("valores_calculados") or {}

    extra = {"umbral": cfg.umbral, "confianza_min": cfg.confianza_min, "por_criterio": cfg.por_criterio,
             "max_chars": cfg.max_chars, "banco_sha256": sha_usado}
    componentes = componentes_huella(cfg.modelo_efectivo, cfg.max_palabras, **extra)
    huella = huella_rubrica(cfg.modelo_efectivo, cfg.max_palabras, **extra)
    previo = _cargar_previo(destino_json, rehacer, huella, componentes)
    # Del juicio anterior solo valen las JUZGADA con la misma huella de respuesta.
    juzgadas_antes = {x["id"]: x for x in (previo or {}).get("resultados", [])
                      if x.get("outcome") == JUZGADA and x.get("respuesta_sha256")}
    hechos: dict[str, dict[str, Any]] = {}

    resultados_bot = [r for r in corrida.get("resultados", []) if r.get("id")]
    # Lo que no necesita juez se decide siempre de nuevo desde la corrida (barato y sigue a la
    # corrida y al banco): una fila que dejó de estar saturada o con falla técnica se juzga.
    pendientes: list[tuple[Pregunta, dict[str, Any]]] = []
    for r in resultados_bot:
        fijo = clasificar(preguntas.get(r["id"]), r)
        antes = juzgadas_antes.get(r["id"])
        if fijo is not None:
            hechos[r["id"]] = fijo.como_dict()
        elif antes is not None and antes["respuesta_sha256"] == huella_respuesta(r):
            hechos[r["id"]] = {**antes, "provisional": bool(r.get("provisional"))}
        else:
            pendientes.append((preguntas[r["id"]], r))
    if cfg.max_llamadas is not None:
        pendientes = pendientes[:cfg.max_llamadas]
    if pendientes and evaluador is None:
        _comprobar_listo(cfg, origen.parent)
        evaluador = EvaluadorJev(cfg.modelo_efectivo, por_criterio=cfg.por_criterio)
        _preparar(evaluador, origen.parent)

    def valores_de(p: Pregunta) -> list[Any]:
        calculado = calculados.get(p.id) or {}
        return list(calculado.get("valores_esperados") or p.valores_esperados)

    def parametros_de(p: Pregunta) -> dict[str, Any]:
        return dict((calculados.get(p.id) or {}).get("parametros") or {})

    def documento(completo: bool) -> dict[str, Any]:
        filas = [hechos[r["id"]] for r in resultados_bot if r["id"] in hechos]
        devueltos = sorted({x.get("modelo_devuelto") for x in filas if x.get("modelo_devuelto")})
        return {
            "esquema": ESQUEMA_JUEZ,
            "corrida": {"id": (corrida.get("corrida") or {}).get("id"), "archivo": origen.name,
                        "banco_sha256": sha_corrida, "banco_sha256_usado": sha_usado,
                        "banco_coincide": banco_coincide,
                        "banco_distinto_permitido": bool(permitir_banco_distinto and banco_coincide is not True)},
            "juez": {"proveedor": PROVEEDOR, "modelo": cfg.modelo_efectivo, "modelos_devueltos": devueltos,
                     "por_criterio": cfg.por_criterio, "sin_precio": cfg.sin_precio},
            "bot": (corrida.get("entorno") or {}).get("llm") or {},
            "rubrica_sha256": huella, "huella_juicio": componentes,
            "umbral": cfg.umbral, "confianza_min": cfg.confianza_min,
            "max_chars": cfg.max_chars, "max_palabras": cfg.max_palabras, "pausa_s": cfg.pausa_s,
            "fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "completa": completo, "pendientes": sum(1 for r in resultados_bot if r["id"] not in hechos),
            "resumen": resumen(filas, corrida, leer_libro(destino_libro)), "resultados": filas,
        }

    def guardar(completo: bool) -> dict[str, Any]:
        doc = documento(completo)
        escribir_atomico(destino_json, json.dumps(doc, ensure_ascii=False, indent=2))
        escribir_atomico(destino_csv, csv_juez(doc["resultados"]))
        return doc

    guardar(False)
    ultimo_inicio: float | None = None
    juzgadas_ahora = 0
    try:
        for pregunta, r in pendientes:
            if ultimo_inicio is not None:
                falta = cfg.pausa_s - (reloj() - ultimo_inicio)
                if falta > 0:
                    dormir(falta)
            ultimo_inicio = reloj()
            res = juzgar_una(pregunta, r, valores_de(pregunta), evaluador, cfg, parametros_de(pregunta),
                             anotar=lambda linea: anotar_consumo(destino_libro, linea))
            hechos[res.id] = res.como_dict()
            juzgadas_ahora += 1
            guardar(False)
            if al_terminar:
                al_terminar(res)
    except ErrorAccesoJev as exc:
        # Repetir no arregla una llave, un crédito o un permiso: se detiene sin marcar FAILED
        # las que faltan (quedan sin juzgar y el mismo comando sigue donde quedó).
        guardar(False)
        raise JuicioDetenido(_mensaje_acceso(exc, pregunta.id, juzgadas_ahora, cfg, origen.parent)) from None
    except KeyboardInterrupt:
        guardar(False)
        raise
    completo = all(i in hechos and hechos[i]["outcome"] != FAILED for i in (r["id"] for r in resultados_bot))
    doc = guardar(completo)
    doc["_archivos"] = [str(destino_json), str(destino_csv), str(destino_libro)]
    doc["_carpeta"] = str(origen.parent)
    return doc


def _preparar(evaluador: Any, carpeta: Path) -> None:
    """Arma el cliente de TypeSafe una sola vez, antes de la primera pregunta. Si no se puede, el
    juicio no empieza (no hubo petición: ni filas FAILED ni consumo perdido en el libro)."""
    preparar = getattr(evaluador, "preparar", None)
    if preparar is None:
        return
    try:
        preparar()
    except ErrorAccesoJev as exc:
        raise ErrorJuez(f"TYPESAFE_API_KEY no sirve ({exc.causa}). Revisa la llave en {ENV_JUEZ} y repite el "
                        f"comando:\n    {comando_juez(carpeta)}") from None
    except ErrorPreparacionJev as exc:
        raise ErrorJuez(f"no se pudo armar el cliente de TypeSafe ({exc}); no se hizo ninguna llamada. Revisa "
                        f"TYPESAFE_BASE_URL (déjala vacía para usar la de TypeSafe) y TYPESAFE_API_KEY en "
                        f"{ENV_JUEZ} y repite el comando:\n    {comando_juez(carpeta)}") from None


def _mensaje_acceso(exc: ErrorAccesoJev, id_pregunta: str, hechas: int, cfg: Config, carpeta: Path) -> str:
    if exc.estado_http == 402:
        revisar = "Recarga crédito en el panel de TypeSafe"
    elif exc.estado_http == 403:
        revisar = (f"Revisa en el panel de TypeSafe que la llave tenga permiso para el modelo "
                   f"«{cfg.modelo_efectivo}» (JUEZ_MODELO en {ENV_JUEZ})")
    else:
        revisar = f"Revisa TYPESAFE_API_KEY en {ENV_JUEZ} (cópiala de nuevo del panel de TypeSafe)"
    codigo = f"HTTP {exc.estado_http}" if exc.estado_http else "sin llamar"
    return (f"TypeSafe no aceptó la llamada en {id_pregunta} ({codigo}: {exc.causa}) y repetir no lo arregla. "
            f"Se guardó lo hecho ({numero_co(hechas)} juzgadas en esta pasada); las que faltan quedan sin "
            f"juzgar, no como FAILED. {revisar} y repite el mismo comando, que sigue donde quedó:\n"
            f"    {comando_juez(carpeta)}")


# ---------------------------------------------------------------- línea de comandos

def linea_pregunta(r: ResultadoJuez) -> str:
    """«B01: JUZGADA correcta», «B09: JUZGADA correcta (en prueba)», «B02: FAILED (motivo)»."""
    texto = (f"  {r.id}: {r.outcome}{f' {r.resultado}' if r.resultado else ''}{' (dudosa)' if r.dudosa else ''}"
             f"{' (en prueba)' if r.provisional else ''}")
    return f"{texto} ({r.motivo})" if r.motivo else texto


def informe_consola(doc: dict[str, Any]) -> tuple[str, int]:
    """El resumen para la persona y el código de salida (0 completo, 1 si quedan por juzgar).
    Da cuenta de todas las filas de la corrida: cada una cae en un solo grupo."""
    s = doc["resumen"]
    c, consumo, pagado = s["calificacion"], s["consumo"], s["consumo_pagado"]
    filas = doc["resultados"]

    def ids(outcome: str, provisional: bool | None = None) -> list[str]:
        return [x["id"] for x in filas if x["outcome"] == outcome
                and (provisional is None or bool(x.get("provisional")) == provisional)]

    en_prueba = ids(JUZGADA, provisional=True)
    saturadas, tecnicas = ids(SATURADO), ids(ERROR_CORRIDA)
    pendientes = int(doc.get("pendientes") or 0)
    j = doc["juez"]
    umbral = f"{doc['umbral']:g}".replace(".", ",")
    lineas = [f"Juez {j['proveedor']}/{j['modelo']} · umbral {umbral}"
              f"{' · una llamada por criterio' if j.get('por_criterio') else ''}"]
    if doc["corrida"].get("banco_distinto_permitido"):
        lineas.append("  Aviso: se juzgó con un banco distinto al de la corrida (--permitir-banco-distinto).")
    lineas.append(f"  Filas de la corrida: {numero_co(len(filas) + pendientes)}")
    lineas.append(f"    Juzgadas {numero_co(c['juzgadas'])}: correctas {c['correcta']}, parciales {c['parcial']}, "
                  f"incorrectas {c['incorrecta']} · correctas {porcentaje_co(c['tasa_correctas'])}")
    if s["fallo_bot"]:
        lineas.append("      " + lista_co("De ellas, el bot falló (cuentan como incorrectas)", s["fallo_bot"]))
    lineas.append("      " + lista_co("Dudosas", s["dudosas"]))
    lineas += ["    " + lista_co("En prueba (preguntas del banco en prueba; no entran en la cifra)", en_prueba),
               "    " + lista_co("FAILED (el juez no pudo responder)", s["fallidas"]),
               "    " + lista_co("Saturadas (no se juzgan)", saturadas),
               "    " + lista_co("Fallas técnicas de la corrida (no se juzgan)", tecnicas),
               "    " + lista_co("Falta de insumo (no se juzgan)", s["falta_insumo"]),
               "    " + lista_co("Sin pregunta o sin respuesta esperada en el banco", ids(NO_REFERENCE))]
    if pendientes:
        lineas.append(f"    Sin juzgar todavía: {numero_co(pendientes)}")
    perdidas_vigentes = int(consumo.get("consumo_perdido") or 0)
    if j.get("sin_precio") and consumo["costo_incompleto"] and not perdidas_vigentes:
        costo = "costo sin calcular (--sin-precio)"
    elif consumo["costo_incompleto"]:
        costo = f"{usd_co(consumo['costo_usd'])} ({_incompleto(perdidas_vigentes)})"
    else:
        costo = usd_co(consumo["costo_usd"])
    lineas.append(f"  Consumo del juez (filas vigentes): {numero_co(consumo['llamadas'])} llamadas, "
                  f"{numero_co(consumo['tokens_entrada'])} tokens de entrada, {costo}")
    perdidas = int(pagado.get("consumo_perdido") or 0)
    if pagado["llamadas"] != consumo["llamadas"] or pagado["costo_usd"] != consumo["costo_usd"] or perdidas:
        incompleto = (f" ({_incompleto(perdidas)})" if perdidas
                      else " (incompleto)" if pagado["costo_incompleto"] else "")
        lineas.append(f"  Pagado en total según {pagado['archivo']}: {_llamadas_pagadas(pagado)}, "
                      f"{usd_co(pagado['costo_usd'])}{incompleto}")
    lineas.append(f"  Archivos: {', '.join(doc['_archivos'])}")
    carpeta = doc.get("_carpeta") or "<carpeta de la corrida>"
    quedan = len(s["fallidas"]) + pendientes
    if not (doc["completa"] and not quedan):
        lineas.append("Juicio incompleto. " + ("Quedó 1 sin juzgar. Repite el mismo comando: solo vuelve a juzgar "
                                               "esa:" if quedan == 1 else
                                               f"Quedaron {numero_co(quedan)} sin juzgar. Repite el mismo comando: "
                                               "solo vuelve a juzgar esas:"))
        lineas.append(f"    {comando_juez(carpeta)}")
        return "\n".join(lineas), 1
    por_repetir = len(saturadas) + len(tecnicas)
    if por_repetir:
        cuantas = ("queda 1 fila saturada o con falla técnica" if por_repetir == 1
                   else f"quedan {numero_co(por_repetir)} filas saturadas o con falla técnica")
        repetir = "repítela" if por_repetir == 1 else "repítelas"
        lineas += [f"Juicio completo, pero {cuantas} sin juzgar. Siguiente: {repetir} con el ejecutor cuando "
                   "el proveedor se recupere (en el contenedor, como en el paso 10 de la GUIA):",
                   f"    python -m evaluacion.ejecutar --reanudar {carpeta_para_mostrar(carpeta)} --repetir-saturadas",
                   "  Luego vuelve a correr el juez (solo juzga las que cambiaron):",
                   f"    {comando_juez(carpeta)}"]
        return "\n".join(lineas), 0
    lineas.append("Juicio completo. Siguiente: si faltan repeticiones por juzgar, júzgalas; cuando estén todas, "
                  "sigue con la segunda opinión sobre la Rep. 1.")
    return "\n".join(lineas), 0


def _llamadas_pagadas(pagado: dict[str, Any]) -> str:
    """«N llamadas cobradas (M sin respuesta válida), R rechazadas sin cobro, P con consumo
    desconocido», con los términos del informe; solo las clases que tienen llamadas. Un resumen
    anterior a las clases las deduce de ``llamadas``, ``llamadas_fallidas`` y ``consumo_perdido``."""
    desconocidas = int(pagado.get("llamadas_consumo_desconocido", pagado.get("consumo_perdido")) or 0)
    if "llamadas_cobradas" in pagado:
        cobradas = int(pagado["llamadas_cobradas"])
        invalidas = int(pagado.get("llamadas_cobradas_sin_respuesta_valida") or 0)
        rechazadas = int(pagado.get("llamadas_rechazadas") or 0)
    else:
        rechazadas, invalidas = 0, int(pagado.get("llamadas_fallidas") or 0)
        cobradas = max(0, int(pagado.get("llamadas") or 0) - desconocidas)
    texto = f"{numero_co(cobradas)} {'llamada cobrada' if cobradas == 1 else 'llamadas cobradas'}"
    if invalidas:
        texto += f" ({numero_co(invalidas)} sin respuesta válida)"
    if rechazadas:
        texto += f", {numero_co(rechazadas)} {'rechazada' if rechazadas == 1 else 'rechazadas'} sin cobro"
    if desconocidas:
        texto += f", {numero_co(desconocidas)} con consumo desconocido"
    return texto


def _incompleto(perdidas: int) -> str:
    """Motivo del costo incompleto para la consola."""
    if not perdidas:
        return "incompleto: falta el precio en PRECIOS_LLM"
    cuantas = "1 llamada" if perdidas == 1 else f"{numero_co(perdidas)} llamadas"
    return (f"incompleto: no se conoce el consumo de {cuantas} que pudo cobrarse; el real puede ser mayor, "
            "contrástalo con el panel de TypeSafe")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluacion.juez", description=AYUDA,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--judge", type=Path, required=True, metavar="CORRIDA",
                        help="JSON de una corrida ya guardada (o su carpeta). Sin esta opción no hace nada: "
                             "juzgar gasta crédito del proveedor del juez.")
    parser.add_argument("--banco", type=Path, help="banco con las respuestas esperadas (por defecto, el de la corrida)")
    parser.add_argument("--permitir-banco-distinto", action="store_true",
                        help="juzgar aunque el banco no sea el de la corrida (queda registrado en el JSON)")
    parser.add_argument("--sin-precio", action="store_true",
                        help="juzgar aunque el modelo del juez no tenga precio en PRECIOS_LLM (queda registrado)")
    parser.add_argument("--umbral", type=float, help="probabilidad mínima de «sí» para cumplir (JUEZ_UMBRAL, 0.5)")
    parser.add_argument("--pausa", type=float, help="segundos entre preguntas (JUEZ_PAUSA_S, 1)")
    parser.add_argument("--max-chars", type=int, help="tope de caracteres por texto (JUEZ_MAX_CHARS, 2500)")
    parser.add_argument("--max", type=int, dest="max_llamadas", help="como mucho N preguntas juzgadas en esta pasada")
    parser.add_argument("--por-criterio", action="store_true",
                        help="una llamada por criterio en vez de una por pregunta (para comparar)")
    parser.add_argument("--rehacer", action="store_true",
                        help="descarta el juicio anterior y juzga todo (el libro de consumo se conserva)")
    a = parser.parse_args(argv)
    try:
        cfg = Config.desde_entorno()
        for campo, valor in (("umbral", a.umbral), ("pausa_s", a.pausa), ("max_chars", a.max_chars),
                             ("max_llamadas", a.max_llamadas)):
            if valor is not None:
                setattr(cfg, campo, valor)
        cfg.por_criterio = a.por_criterio
        cfg.sin_precio = a.sin_precio
        doc = juzgar_corrida(a.judge, cfg, banco_ruta=a.banco, rehacer=a.rehacer,
                             permitir_banco_distinto=a.permitir_banco_distinto,
                             al_terminar=lambda r: print(limpiar(linea_pregunta(r)), file=sys.stderr))
    except ErrorJuez as exc:
        # Un mensaje que termina con un comando (en su propia línea) no lleva punto final.
        texto = limpiar(str(exc))
        inicio = "Juicio detenido" if isinstance(exc, JuicioDetenido) else "No se pudo juzgar"
        print(f"{inicio}: {texto}{'' if chr(10) in texto else '.'}", file=sys.stderr)
        return 2
    except OSError as exc:  # p. ej. la carpeta de la corrida es de solo lectura o se llenó el disco
        print(limpiar("No se pudo juzgar. " + mensaje_error_so(exc, "Revisa la ruta, los permisos y el espacio "
                                                                   "en disco, y repite el comando.")), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        carpeta = a.judge if a.judge.is_dir() else a.judge.parent
        print("\nInterrumpido. Repite el mismo comando para seguir sin repetir lo ya juzgado:\n"
              f"    {comando_juez(carpeta)}", file=sys.stderr)
        return 130
    texto, codigo = informe_consola(doc)
    print(texto)
    return codigo


if __name__ == "__main__":
    sys.exit(main())
