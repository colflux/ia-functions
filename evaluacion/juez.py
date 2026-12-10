"""Juez de la corrida: califica cada respuesta con la rúbrica de ``evaluacion.rubrica``.

Corre sobre un ``corrida.json`` ya guardado, nunca dentro de la corrida, y SOLO con una opción
explícita (gasta crédito del proveedor del juez):

    python -m evaluacion.juez --judge evaluacion/resultados/<corrida>/corrida.json

Por pregunta: la evidencia (pregunta, turnos previos, respuesta esperada, valores calculados de
la copia de la API, criterio del revisor y la respuesta del bot) va al juez como datos; el juez
da la probabilidad de «sí» de cada criterio que aplica (exactitud, unidades, alcance, claridad).
La herramienta sale del chequeo automático de la corrida y el largo se cuenta aquí. Resultado:
``correcta``, ``parcial`` (falla solo claridad) o ``incorrecta``. Un criterio con confianza baja
marca la pregunta como ``dudosa`` (para revisarla o pasarla a un juez más fuerte).

No invoca el bot, ni la base de datos, ni MCP, y no modifica la corrida: escribe al lado
``<corrida>.juez.json`` y ``<corrida>.juez.csv``. Es reanudable: al repetir el comando solo
juzga las FAILED y las que faltan; ``--rehacer`` descarta lo anterior. Un juicio hecho con otra
rúbrica, otro modelo u otro largo máximo no se mezcla (huella de la rúbrica).

Costo: con los tokens que informa el juez y el precio de su modelo en ``PRECIOS_LLM`` (la misma
tabla de precios del bot). Sin precio configurado, el costo queda como incompleto.

Variables: ``TYPESAFE_API_KEY``, ``JUEZ_MODELO`` (``jev-1.13.0``), ``JUEZ_PAUSA_S`` (1),
``JUEZ_UMBRAL`` (0.5), ``JUEZ_CONFIANZA_MIN`` (0.5), ``JUEZ_MAX_CHARS`` (2500),
``JUEZ_MAX_PALABRAS`` (150).
"""

from __future__ import annotations

import argparse
import csv
import io
import json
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
from evaluacion.esquema import escribir_atomico, leer_corrida
from evaluacion.juez_jev import PROVEEDOR, ErrorEvaluador, EvaluadorJev, modelo_configurado
from evaluacion.rubrica import (
    CORRECTA, CRITERIOS, INCORRECTA, MAX_CHARS, MAX_PALABRAS, PARCIAL, aplica, calificar, contar_palabras,
    evidencia, huella_rubrica,
)

ESQUEMA_JUEZ = "colflux-eval-juez/2"
SUFIJO_JSON = ".juez.json"
SUFIJO_CSV = ".juez.csv"

PAUSA_S = 1.0
UMBRAL = 0.5
CONFIANZA_MIN = 0.5
MAX_MOTIVO = 300

JUZGADA, FAILED, SATURADO = "JUZGADA", "FAILED", "SATURADO"
ERROR_CORRIDA, NO_REFERENCE, FALTA_INSUMO = "ERROR_CORRIDA", "NO_REFERENCE", "FALTA_INSUMO"
# Lo que una reanudación conserva: solo las FAILED y las que faltan se vuelven a juzgar.
_DEFINITIVOS = {JUZGADA, SATURADO, ERROR_CORRIDA, NO_REFERENCE, FALTA_INSUMO}

COLUMNAS_CSV = ["id", "tipo", "outcome", "resultado", "dudosa", *CRITERIOS, "motivo",
                "modelo", "llamadas", "tokens_entrada", "tokens_salida", "costo_usd"]


class ErrorJuez(Exception):
    """Algo que impide juzgar (se muestra a la persona, sin traza)."""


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
    modelo: str = ""
    llamadas: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    costo_usd: float | None = 0.0         # None: el modelo del juez no tiene precio configurado
    provisional: bool = False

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

    @classmethod
    def desde_entorno(cls) -> "Config":
        e = os.environ
        return cls(umbral=float(e.get("JUEZ_UMBRAL") or UMBRAL),
                   confianza_min=float(e.get("JUEZ_CONFIANZA_MIN") or CONFIANZA_MIN),
                   pausa_s=float(e.get("JUEZ_PAUSA_S") or PAUSA_S),
                   max_chars=int(e.get("JUEZ_MAX_CHARS") or MAX_CHARS),
                   max_palabras=int(e.get("JUEZ_MAX_PALABRAS") or MAX_PALABRAS),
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


# ---------------------------------------------------------------- juicio de una pregunta

def clasificar(pregunta: Pregunta | None, r: dict[str, Any]) -> ResultadoJuez | None:
    """Resultado sin llamar al juez, o None si hay que juzgar.

    No se juzga (y queda fuera de las tasas): un SATURADO, una falla de infraestructura de la
    corrida, una pregunta marcada con falta de insumo y una sin respuesta esperada. Una
    respuesta vacía del bot sí cuenta: es ``incorrecta`` sin gastar una llamada."""
    base = {"id": r["id"], "tipo": r.get("tipo") or (pregunta.tipo if pregunta else ""),
            "provisional": bool(r.get("provisional"))}
    respuesta = (r.get("respuesta") or "").strip()
    if r.get("saturado") or es_saturado(respuesta):
        return ResultadoJuez(**base, outcome=SATURADO, motivo="saturado: no se juzga")
    if r.get("error"):
        return ResultadoJuez(**base, outcome=ERROR_CORRIDA, motivo="falla de infraestructura en la corrida")
    if r.get("falta_insumo"):
        return ResultadoJuez(**base, outcome=FALTA_INSUMO, motivo=f"falta de insumo: {r['falta_insumo']}")
    if pregunta is None or not (pregunta.respuesta_esperada or "").strip():
        return ResultadoJuez(**base, outcome=NO_REFERENCE, motivo="sin respuesta esperada")
    if not respuesta:
        return ResultadoJuez(**base, outcome=JUZGADA, resultado=INCORRECTA, motivo="respuesta vacía")
    return None


def juzgar_una(pregunta: Pregunta, r: dict[str, Any], valores: list[Any], evaluador: Any,
               cfg: Config, parametros: dict[str, Any] | None = None) -> ResultadoJuez:
    """Una pregunta. Nunca lanza: un fallo del juez es FAILED."""
    res = ResultadoJuez(id=r["id"], tipo=r.get("tipo") or pregunta.tipo, outcome=FAILED,
                        provisional=bool(r.get("provisional")), proveedor=PROVEEDOR, modelo=cfg.modelo_efectivo)
    aplican = aplica(pregunta, valores)
    estado = evidencia(pregunta, r, valores, cfg.max_chars, parametros)
    try:
        salida = evaluador.evaluar(estado, [c for c, si in aplican.items() if si])
    except ErrorEvaluador as exc:
        res.motivo = limpiar(str(exc))[:MAX_MOTIVO]
        return res
    except Exception as exc:  # cualquier otra falla también es FAILED, sin la traza
        res.motivo = limpiar(f"error {type(exc).__name__}")[:MAX_MOTIVO]
        return res
    nota = calificar(salida.probabilidades, aplican, r.get("herramientas_ok"), contar_palabras(r.get("respuesta")),
                     cfg.umbral, cfg.confianza_min, cfg.max_palabras)
    res.outcome, res.resultado, res.dudosa = JUZGADA, nota.resultado, nota.dudosa
    res.criterios = nota.como_dict()["criterios"]
    res.motivo = ", ".join(f"{n} no cumple" for n, c in nota.criterios.items() if c.aplica and not c.cumple)
    res.modelo, res.llamadas = salida.modelo, salida.llamadas
    res.tokens_entrada, res.tokens_salida = salida.tokens_entrada, salida.tokens_salida
    precio = costo_usd(res.modelo, res.tokens_entrada, res.tokens_salida)
    res.costo_usd = None if precio is None else round(precio, 8)
    return res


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


def resumen(resultados: list[dict[str, Any]], corrida: dict[str, Any]) -> dict[str, Any]:
    """Tasas sobre las JUZGADA que no son provisionales; las provisionales van aparte. FAILED,
    SATURADO, ERROR_CORRIDA, NO_REFERENCE y FALTA_INSUMO no están en el denominador."""
    firmes = [x for x in resultados if not x.get("provisional")]
    por_tipo: dict[str, list[dict[str, Any]]] = {}
    for x in firmes:
        por_tipo.setdefault(x["tipo"], []).append(x)
    conteo: dict[str, int] = {}
    for x in resultados:
        conteo[x["outcome"]] = conteo.get(x["outcome"], 0) + 1
    costos = [x.get("costo_usd") for x in resultados if x.get("llamadas")]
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
        "precision_enrutamiento": {"valor": glob.get("precision_enrutamiento"),
                                   "ok": glob.get("enrutamiento_ok"), "con_chequeo": glob.get("con_chequeo")},
        "consumo": {
            "llamadas": sum(x.get("llamadas") or 0 for x in resultados),
            "tokens_entrada": sum(x.get("tokens_entrada") or 0 for x in resultados),
            "tokens_salida": sum(x.get("tokens_salida") or 0 for x in resultados),
            "costo_usd": round(sum(c for c in costos if c is not None), 8),
            "costo_incompleto": any(c is None for c in costos),
        },
    }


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
        escritor.writerow(fila)
    return salida.getvalue()


def _cargar_previo(ruta: Path, rehacer: bool, huella: str) -> dict[str, Any] | None:
    if rehacer or not ruta.is_file():
        return None
    try:
        previo = json.loads(ruta.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ErrorJuez(f"{ruta} no se puede leer ({exc}); bórralo o usa --rehacer") from exc
    if previo.get("esquema") != ESQUEMA_JUEZ:
        raise ErrorJuez(f"{ruta}: esquema {previo.get('esquema')!r}; usa --rehacer para empezar de nuevo")
    if previo.get("rubrica_sha256") != huella:
        raise ErrorJuez(f"{ruta} se juzgó con otra rúbrica, otro modelo u otro largo máximo: usa --rehacer "
                        "para juzgar todo de nuevo (no se mezclan juicios distintos)")
    return previo


def juzgar_corrida(ruta_corrida: str | os.PathLike[str], cfg: Config | None = None, *, evaluador: Any = None,
                   banco_ruta: str | os.PathLike[str] | None = None, rehacer: bool = False,
                   dormir: Callable[[float], None] = time.sleep, reloj: Callable[[], float] = time.monotonic,
                   al_terminar: Callable[[ResultadoJuez], None] | None = None) -> dict[str, Any]:
    """Juzga (o reanuda) una corrida guardada y devuelve el documento de ``<corrida>.juez.json``.
    ``evaluador`` se inyecta en las pruebas; si no, se arma JEV al primer juicio que lo necesite."""
    cfg = cfg or Config.desde_entorno()
    ruta = Path(ruta_corrida)
    try:
        corrida = leer_corrida(ruta)
    except (OSError, ValueError) as exc:
        raise ErrorJuez(f"no se puede leer la corrida: {exc}") from exc
    origen = (ruta / "corrida.json") if ruta.is_dir() else ruta
    destino_json, destino_csv = ruta_juez(origen)

    info_banco = (corrida.get("corrida") or {}).get("banco") or {}
    ruta_banco = banco_ruta or info_banco.get("ruta")
    try:
        banco = cargar_banco(ruta_banco)
    except (ErrorBanco, OSError, TypeError) as exc:
        raise ErrorJuez(f"falta el banco de la corrida ({ruta_banco}): {exc}; indícalo con --banco") from exc
    banco_coincide = None if not info_banco.get("sha256") else sha256_banco(ruta_banco) == info_banco["sha256"]
    preguntas = {p.id: p for p in banco.preguntas}
    calculados = corrida.get("valores_calculados") or {}

    huella = huella_rubrica(cfg.modelo_efectivo, cfg.max_palabras)
    previo = _cargar_previo(destino_json, rehacer, huella)
    hechos: dict[str, dict[str, Any]] = {}
    for x in (previo or {}).get("resultados", []):
        if x.get("outcome") in _DEFINITIVOS:
            hechos[x["id"]] = x

    resultados_bot = [r for r in corrida.get("resultados", []) if r.get("id")]
    # Lo que no necesita juez se decide siempre de nuevo (barato y sigue al banco).
    pendientes: list[tuple[Pregunta, dict[str, Any]]] = []
    for r in resultados_bot:
        fijo = clasificar(preguntas.get(r["id"]), r)
        if fijo is not None:
            hechos[r["id"]] = fijo.como_dict()
        elif r["id"] not in hechos:
            pendientes.append((preguntas[r["id"]], r))
    if cfg.max_llamadas is not None:
        pendientes = pendientes[:cfg.max_llamadas]

    estado = {"evaluador": evaluador}

    def valores_de(p: Pregunta) -> list[Any]:
        calculado = calculados.get(p.id) or {}
        return list(calculado.get("valores_esperados") or p.valores_esperados)

    def parametros_de(p: Pregunta) -> dict[str, Any]:
        return dict((calculados.get(p.id) or {}).get("parametros") or {})

    def documento(completo: bool) -> dict[str, Any]:
        filas = [hechos[r["id"]] for r in resultados_bot if r["id"] in hechos]
        return {
            "esquema": ESQUEMA_JUEZ,
            "corrida": {"id": (corrida.get("corrida") or {}).get("id"), "archivo": origen.name,
                        "banco_sha256": info_banco.get("sha256"), "banco_coincide": banco_coincide},
            "juez": {"proveedor": PROVEEDOR, "modelo": cfg.modelo_efectivo, "por_criterio": cfg.por_criterio},
            "bot": (corrida.get("entorno") or {}).get("llm") or {},
            "rubrica_sha256": huella, "umbral": cfg.umbral, "confianza_min": cfg.confianza_min,
            "max_chars": cfg.max_chars, "max_palabras": cfg.max_palabras, "pausa_s": cfg.pausa_s,
            "fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "completa": completo, "resumen": resumen(filas, corrida), "resultados": filas,
        }

    def guardar(completo: bool) -> dict[str, Any]:
        doc = documento(completo)
        escribir_atomico(destino_json, json.dumps(doc, ensure_ascii=False, indent=2))
        escribir_atomico(destino_csv, csv_juez(doc["resultados"]))
        return doc

    guardar(False)
    ultimo_inicio: float | None = None
    try:
        for pregunta, r in pendientes:
            if estado["evaluador"] is None:
                estado["evaluador"] = EvaluadorJev(cfg.modelo_efectivo, por_criterio=cfg.por_criterio)
            if ultimo_inicio is not None:
                falta = cfg.pausa_s - (reloj() - ultimo_inicio)
                if falta > 0:
                    dormir(falta)
            ultimo_inicio = reloj()
            res = juzgar_una(pregunta, r, valores_de(pregunta), estado["evaluador"], cfg, parametros_de(pregunta))
            hechos[res.id] = res.como_dict()
            guardar(False)
            if al_terminar:
                al_terminar(res)
    except KeyboardInterrupt:
        guardar(False)
        raise
    completo = all(i in hechos and hechos[i]["outcome"] != FAILED for i in (r["id"] for r in resultados_bot))
    doc = guardar(completo)
    doc["_archivos"] = [str(destino_json), str(destino_csv)]
    return doc


# ---------------------------------------------------------------- línea de comandos

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--judge", type=Path, required=True, metavar="CORRIDA",
                        help="JSON de una corrida ya guardada (o su carpeta). Sin esta opción no hace nada: "
                             "juzgar gasta crédito del proveedor del juez.")
    parser.add_argument("--banco", type=Path, help="banco con las respuestas esperadas (por defecto, el de la corrida)")
    parser.add_argument("--umbral", type=float, help="probabilidad mínima de «sí» para cumplir (JUEZ_UMBRAL, 0.5)")
    parser.add_argument("--pausa", type=float, help="segundos entre preguntas (JUEZ_PAUSA_S, 1)")
    parser.add_argument("--max-chars", type=int, help="tope de caracteres por texto (JUEZ_MAX_CHARS, 2500)")
    parser.add_argument("--max", type=int, dest="max_llamadas", help="como mucho N preguntas juzgadas en esta pasada")
    parser.add_argument("--por-criterio", action="store_true",
                        help="una llamada por criterio en vez de una por pregunta (para comparar)")
    parser.add_argument("--rehacer", action="store_true", help="descarta el juicio anterior y juzga todo")
    a = parser.parse_args(argv)
    cfg = Config.desde_entorno()
    for campo, valor in (("umbral", a.umbral), ("pausa_s", a.pausa), ("max_chars", a.max_chars),
                         ("max_llamadas", a.max_llamadas)):
        if valor is not None:
            setattr(cfg, campo, valor)
    cfg.por_criterio = a.por_criterio
    try:
        doc = juzgar_corrida(a.judge, cfg, banco_ruta=a.banco, rehacer=a.rehacer,
                             al_terminar=lambda r: print(f"  {r.id}: {r.outcome}"
                                                         f"{f' {r.resultado}' if r.resultado else ''}"
                                                         f"{' (dudosa)' if r.dudosa else ''}", file=sys.stderr))
    except ErrorJuez as exc:
        print(limpiar(str(exc)), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrumpido. Repite el comando para seguir sin repetir lo ya juzgado.", file=sys.stderr)
        return 130
    s = doc["resumen"]
    c, consumo = s["calificacion"], s["consumo"]
    print(f"Juez {doc['juez']['proveedor']}/{doc['juez']['modelo']} · umbral {doc['umbral']}")
    print(f"  Juzgadas {c['juzgadas']}: correctas {c['correcta']}, parciales {c['parcial']}, "
          f"incorrectas {c['incorrecta']} · tasa de correctas {c['tasa_correctas']}")
    print(f"  Dudosas {len(s['dudosas'])} · FAILED {s['fallidas']} · falta de insumo {s['falta_insumo']}")
    incompleto = " (incompleto: falta el precio en PRECIOS_LLM)" if consumo["costo_incompleto"] else ""
    print(f"  Consumo del juez: {consumo['llamadas']} llamadas, {consumo['tokens_entrada']} tokens de entrada, "
          f"USD {consumo['costo_usd']}{incompleto}")
    print(f"  Archivos: {', '.join(doc['_archivos'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
