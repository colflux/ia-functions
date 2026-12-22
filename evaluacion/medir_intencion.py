"""Mide el clasificador de tema e intención (JEV) con las preguntas propias y propone sus umbrales.

    python -m evaluacion.medir_intencion                    # no llama: dice cuántas haría y el costo
    python -m evaluacion.medir_intencion --llamar           # GASTA: llama por las que faltan
    python -m evaluacion.medir_intencion --solo-ajuste      # solo «ajuste» (para afinar descripciones)
    python -m evaluacion.medir_intencion --banco            # además el banco, solo como informe

Cada respuesta queda en ``<salida>/respuestas.jsonl`` en cuanto llega, así que repetir el comando no
la vuelve a pagar y los umbrales se recalculan sin llamar. La clave es el modelo, los textos de
``app/arquitecturas/prompts/clasificador/``, la pregunta y la anterior: si cambia una descripción,
sus respuestas se piden de nuevo. Las llamadas fallidas quedan anotadas y se repiten.

Los umbrales salen SOLO de «ajuste»; «comprobacion» (y el banco) se informan con ellos. La regla que
se mide es la de los pasos «filtro_tema» y «clasificar_intencion» (``decidir``). Las reglas en código
que no llaman a JEV (dictado evidente, pedido de Excel) no entran en esta medición.

Las rutas equivocadas se cuentan en dos cifras (ni los rechazos ni el general entran en ninguna):
«falta un tema o es otro», si la ruta deja por fuera alguno de los esperados, con meta; y «tema de
más», si van todos los esperados y alguno sin falta, que solo se informa: la atiende el agente mixto,
que tiene las herramientas, pero gasta más.

Precio: ``--precios '{"jev-1.13.0": [E, S]}'`` (USD por millón de tokens) o PRECIOS_LLM.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from typing import Any, Callable

import yaml

from app.adapters.clasificacion.jev import (
    MAX_ANTERIOR, MAX_PREGUNTA, PREGUNTAS, ClasificadorJev, falta_llave,
)
from app.config import settings
from app.domain.ports.clasificador_intencion import TEMAS, ClasificadorIntencion
from evaluacion.banco import CARPETA_BANCO, cargar_banco
from evaluacion.capturar_api import ErrorCaptura, validar_salida
from evaluacion.esquema import escribir_atomico
from evaluacion.informe import ErrorInforme, validar_precios

CARPETA_PREGUNTAS = Path(__file__).resolve().parent / "intencion"
SALIDA_POR_DEFECTO = Path(__file__).resolve().parent / "resultados" / "intencion"
ARCHIVO_RESPUESTAS = "respuestas.jsonl"
MODELO_POR_DEFECTO = "jev-1.13.0"
AJUSTE, COMPROBACION, BANCO = "ajuste", "comprobacion", "banco"

META_RECHAZOS_FALSOS = 0.02
META_FALTA_TEMA = 0.05
# Rechazar exige más margen que elegir agente: filtro <= 0,5 y filtro <= 1 - intención.
UMBRALES_FILTRO = tuple(i / 100 for i in range(0, 51))
UMBRALES_INTENCION = tuple(i / 100 for i in range(5, 96))
TITULOS_LISTAS = {"falta_tema": "Falta un tema o es otro", "tema_de_mas": "Tema de más"}
MAX_FALLAS_SEGUIDAS = 5
ACCESO = ("HTTP 401", "HTTP 402", "HTTP 403")


class ErrorMedicion(Exception):
    pass


@dataclass(frozen=True)
class Caso:
    id: str
    texto: str
    temas: frozenset[str] | None  # None: mixta sin la lista de temas (banco); vacío: fuera de tema
    anterior: str | None = None

    @property
    def fuera(self) -> bool:
        return self.temas is not None and not self.temas

    @property
    def mixta(self) -> bool:
        return self.temas is None or len(self.temas) >= 2


# ── casos ──────────────────────────────────────────────────────────────────

def casos_propios(nombre: str, carpeta: Path = CARPETA_PREGUNTAS) -> list[Caso]:
    datos = yaml.safe_load((carpeta / f"{nombre}.yaml").read_text(encoding="utf-8"))
    return [Caso(p["id"], p["texto"], frozenset(p["temas"]), p.get("anterior")) for p in datos["preguntas"]]


def casos_banco(ruta: Path = CARPETA_BANCO) -> list[Caso]:
    """Las preguntas del banco con intención. Las «fija» las contesta el código sin clasificar."""
    casos = []
    for p in cargar_banco(ruta).preguntas:
        if p.pendiente or p.intencion in (None, "fija"):
            continue
        if p.intencion == "mixta":
            temas = None
        elif p.intencion == "fuera":
            temas = frozenset()
        elif p.intencion in TEMAS:
            temas = frozenset({p.intencion})
        else:
            raise ErrorMedicion(f"{p.id}: intención desconocida «{p.intencion}»")
        previas = [t["texto"] for t in p.conversacion if t["rol"] == "usuario"]
        casos.append(Caso(p.id, p.texto_resuelto(), temas, previas[-1] if previas else None))
    return casos


# ── respuestas guardadas ───────────────────────────────────────────────────

def _textos_clasificador() -> list[str]:
    """Las instrucciones comunes y después la pregunta de cada Noul."""
    carpeta = files("app.arquitecturas").joinpath("prompts", "clasificador")
    return [carpeta.joinpath(f"{n}.txt").read_text(encoding="utf-8").strip()
            for n in ("instrucciones", *PREGUNTAS)]


def estimar_tokens_entrada(casos: list[Caso], textos: list[str]) -> int:
    """caracteres/4; las instrucciones van repetidas en cada una de las preguntas de sí o no."""
    fijo = len(textos[0]) * len(PREGUNTAS) + sum(map(len, textos[1:]))
    return sum((fijo + len(c.texto[:MAX_PREGUNTA]) + len((c.anterior or "")[:MAX_ANTERIOR])) // 4 for c in casos)


def clave(caso: Caso, modelo: str, textos: list[str]) -> str:
    dato = [modelo, textos, caso.texto[:MAX_PREGUNTA], (caso.anterior or "")[:MAX_ANTERIOR]]
    return hashlib.sha256(json.dumps(dato, ensure_ascii=False).encode()).hexdigest()


def leer_respuestas(ruta: Path) -> list[dict[str, Any]]:
    if not ruta.is_file():
        return []
    filas = []
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        try:
            filas.append(json.loads(linea))
        except ValueError:  # una línea cortada al interrumpir: esa pregunta se vuelve a pedir
            continue
    return filas


def _anotar(ruta: Path, fila: dict[str, Any]) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    cortada = ruta.is_file() and ruta.stat().st_size and not ruta.read_bytes().endswith(b"\n")
    with ruta.open("a", encoding="utf-8") as f:
        f.write(("\n" if cortada else "") + json.dumps(fila, ensure_ascii=False) + "\n")


def llamar(pendientes: dict[str, Caso], clasificador: ClasificadorIntencion, modelo: str, ruta: Path,
           pausa_s: float) -> None:
    seguidas = 0
    for n, (k, caso) in enumerate(pendientes.items(), 1):
        if n > 1 and pausa_s:
            time.sleep(pausa_s)
        r = clasificador.clasificar(caso.texto, caso.anterior)
        if r.consumo is None:
            raise ErrorMedicion(f"No se llamó a JEV: {r.causa}")
        _anotar(ruta, {
            "clave": k, "id": caso.id, "modelo": modelo,
            "fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "ok": r.disponible, "causa": r.causa,
            "es_del_tema": r.es_del_tema, "temas": dict(r.temas),
            "latencia_s": r.consumo.latencia_s, "tokens_entrada": r.consumo.tokens_entrada,
            "tokens_salida": r.consumo.tokens_salida, "estimado": r.consumo.estimado})
        print(f"  {n}/{len(pendientes)} {caso.id}{'' if r.disponible else f': sin respuesta ({r.causa})'}",
              file=sys.stderr)
        seguidas = 0 if r.disponible else seguidas + 1
        if r.causa.startswith(ACCESO):
            raise ErrorMedicion(f"JEV rechazó el acceso ({r.causa}): revisa la llave y el crédito")
        if seguidas >= MAX_FALLAS_SEGUIDAS:
            raise ErrorMedicion(f"{seguidas} fallas seguidas (la última: {r.causa}): se detiene para no gastar "
                                "a ciegas. Lo respondido quedó guardado")


# ── decisión y cifras ──────────────────────────────────────────────────────

def decidir(respuesta: dict[str, Any], seguimiento: bool, filtro: float,
            intencion: float) -> tuple[str, frozenset[str]]:
    """(ruta, temas con «sí») como la eligen los pasos del motor."""
    si = frozenset(t for t in TEMAS if respuesta["temas"][t] >= intencion)
    if not seguimiento and respuesta["es_del_tema"] < filtro:
        return "fuera", si
    if len(si) == 1:
        return next(iter(si)), si
    if len(si) >= 2 and "carga" not in si:
        return "mixta", si
    return "general", si  # ninguno claro, o mixta con carga


def _correcta(caso: Caso, ruta: str, si: frozenset[str]) -> bool:
    if caso.fuera:
        return ruta == "fuera"
    if caso.temas is None:  # mixta del banco: no dice cuáles
        return ruta == "mixta" or (ruta == "general" and len(si) >= 2)
    if len(caso.temas) == 1:
        return ruta in caso.temas
    if "carga" in caso.temas:
        return ruta == "general" and si == caso.temas
    return ruta == "mixta" and si == caso.temas


def evaluar(casos: list[Caso], respuestas: list[dict[str, Any]], filtro: float,
            intencion: float) -> dict[str, list]:
    """Para cada cifra, sus casos (denominador) y los que fallan o caen en ella. Todo lo que no
    está en una lista de fallas salió bien. ``respuestas[i]`` es la del ``casos[i]``."""
    filas = [(c, r, *decidir(r, c.anterior is not None, filtro, intencion)) for c, r in zip(casos, respuestas)]
    validas = [f for f in filas if not f[0].fuera]
    mixtas = [f for f in filas if f[0].mixta]
    fuera = [f for f in filas if f[0].fuera]
    # Las que fueron a uno o varios agentes por tema. La mixta del banco no dice sus temas: falta si
    # no es «correcta», y nunca se sabe si lleva uno de más.
    a_temas = [f for f in validas if f[2] not in ("fuera", "general")]
    return {
        "validas": validas, "mixtas": mixtas, "fuera": fuera,
        "rechazos_falsos": [f for f in validas if f[2] == "fuera"],
        "falta_tema": [f for f in a_temas
                       if (not _correcta(f[0], f[2], f[3]) if f[0].temas is None else not f[0].temas <= f[3])],
        "tema_de_mas": [f for f in a_temas if f[0].temas is not None and f[0].temas < f[3]],
        "al_general": [f for f in validas if f[2] == "general"],
        "mixtas_no_detectadas": [f for f in mixtas
                                 if (len(f[3]) < 2 if f[0].temas is None else f[3] != f[0].temas)],
        "fuera_no_detectadas": [f for f in fuera if f[2] != "fuera"],
    }


def _tasa(parte: list, total: list) -> float:
    return len(parte) / len(total) if total else 0.0


def proponer_umbrales(casos: list[Caso], respuestas: list[dict[str, Any]]) -> tuple[float, float]:
    """(filtro, intención) para ``casos``, que solo pueden ser los de «ajuste».

    Intención: cumplir la meta de «falta un tema o es otro» y, entre esas, acertar más el tema exacto; si
    ninguna la cumple, la que menos veces deja un tema por fuera. Un tema de más no cuenta para la
    meta. En un empate, el valor del medio. Filtro: cumplir la meta de rechazos
    falsos y detectar más preguntas fuera de tema; en un empate, el más bajo (rechaza menos)."""
    def puntaje_intencion(i: float) -> tuple:
        e = evaluar(casos, respuestas, 0.0, i)
        tasa = _tasa(e["falta_tema"], e["validas"])
        aciertos = sum(_correcta(c, ruta, si) for c, _, ruta, si in e["validas"])
        cumple = tasa <= META_FALTA_TEMA
        return (cumple, aciertos, -tasa) if cumple else (cumple, -tasa, aciertos)

    puntajes = {i: puntaje_intencion(i) for i in UMBRALES_INTENCION}
    mejores = [i for i, p in puntajes.items() if p == max(puntajes.values())]
    intencion = mejores[len(mejores) // 2]

    def detectadas(f: float) -> int:
        e = evaluar(casos, respuestas, f, intencion)
        if _tasa(e["rechazos_falsos"], e["validas"]) > META_RECHAZOS_FALSOS:
            return -1
        return len(e["fuera"]) - len(e["fuera_no_detectadas"])

    filtros = [f for f in UMBRALES_FILTRO if f <= round(1 - intencion, 2)]
    return max(filtros, key=detectadas), intencion  # max se queda con el primero: el más bajo


def _cifra(parte: int, total: int) -> str:
    return f"{parte} de {total} ({100 * parte / total:.1f} %)" if total else "sin casos"


def _costo(entrada: int, salida: int, precio: list[float] | None) -> float | None:
    return None if precio is None else (entrada * precio[0] + salida * precio[1]) / 1_000_000


def _usd(costo: float | None) -> str:
    return "sin precio (usa --precios)" if costo is None else f"USD {costo:.4f}"


def uso(intentos: list[dict[str, Any]], precio: list[float] | None) -> dict[str, Any]:
    """Espera, tokens y costo de todas las llamadas hechas, también las que fallaron."""
    esperas = sorted(f["latencia_s"] for f in intentos)
    entrada = sum(f["tokens_entrada"] for f in intentos)
    salida = sum(f["tokens_salida"] for f in intentos)
    return {
        "llamadas": len(intentos), "fallidas": sum(not f["ok"] for f in intentos),
        "espera_mediana_s": statistics.median(esperas) if esperas else None,
        "espera_p95_s": esperas[math.ceil(0.95 * len(esperas)) - 1] if esperas else None,
        "tokens_entrada": entrada, "tokens_salida": salida,
        "llamadas_con_tokens_estimados": sum(bool(f["estimado"]) for f in intentos),
        "costo_usd": _costo(entrada, salida, precio),
    }


def informe_conjunto(nombre: str, casos: list[Caso], claves: list[str], hechas: dict[str, dict],
                     intentos: list[dict], umbrales: tuple[float, float] | None,
                     precio: list[float] | None) -> tuple[list[str], dict[str, Any]]:
    """Las líneas y los datos de un conjunto."""
    con = [(c, hechas[k]) for c, k in zip(casos, claves) if k in hechas]
    faltan = len(casos) - len(con)
    lineas = ["", f"== {nombre} ==", f"Con respuesta: {_cifra(len(con), len(casos))}"]
    datos: dict[str, Any] = {"casos": len(casos), "sin_respuesta": faltan,
                             "uso": uso([f for f in intentos if f["clave"] in set(claves)], precio)}
    u = datos["uso"]
    if u["llamadas"]:
        lineas += [
            f"Espera: mediana {u['espera_mediana_s']:.2f} s, percentil 95 {u['espera_p95_s']:.2f} s "
            f"({u['llamadas']} llamadas, {u['fallidas']} fallidas)",
            f"Tokens: {u['tokens_entrada']} de entrada y {u['tokens_salida']} de salida "
            f"({u['llamadas_con_tokens_estimados']} llamadas con tokens estimados)",
            f"Costo: {_usd(u['costo_usd'])}"]
    if umbrales is None or not con:
        lineas.append("Sin cifras: " + ("no hay umbrales (faltan respuestas de «ajuste»)" if con
                                        else "no hay respuestas guardadas"))
        return lineas, datos

    e = evaluar([c for c, _ in con], [r for _, r in con], *umbrales)
    detalle = lambda filas: [{
        "id": c.id, "texto": c.texto, "esperado": "mixta" if c.temas is None else sorted(c.temas),
        "ruta": ruta, "temas": sorted(si),
        "probabilidades": {"es_del_tema": r["es_del_tema"], **r["temas"]}} for c, r, ruta, si in filas]
    mixtas_bien = len(e["mixtas"]) - len(e["mixtas_no_detectadas"])
    fuera_bien = len(e["fuera"]) - len(e["fuera_no_detectadas"])
    seguimientos = sum(f[0].anterior is not None for f in e["validas"])
    # «Al general» solo es un fallo si lo esperado no era el general (las mixtas con carga sí van ahí).
    fallas_general = [f for f in e["al_general"] if not _correcta(f[0], f[2], f[3])]
    lineas += [
        f"Rechazos falsos: {_cifra(len(e['rechazos_falsos']), len(e['validas']))} de las válidas "
        f"({seguimientos} son seguimientos, que no se rechazan)",
        f"Falta un tema o es otro: {_cifra(len(e['falta_tema']), len(e['validas']))} de las válidas",
        f"Tema de más: {_cifra(len(e['tema_de_mas']), len(e['validas']))} de las válidas (sin meta)",
        f"Enviadas al general: {_cifra(len(e['al_general']), len(e['validas']))} de las válidas; "
        f"{len(e['al_general']) - len(fallas_general)} debían ir ahí",
        f"Mixtas detectadas con sus temas: {_cifra(mixtas_bien, len(e['mixtas']))}"
        + (" (sin lista de temas: basta con dos o más)" if any(c.temas is None for c, _ in con) else ""),
        f"Fuera de tema detectadas: {_cifra(fuera_bien, len(e['fuera']))}"]
    fallas = {"rechazos_falsos": e["rechazos_falsos"], "falta_tema": e["falta_tema"],
              "tema_de_mas": e["tema_de_mas"], "al_general_sin_deber": fallas_general, "mixtas_no_detectadas": e["mixtas_no_detectadas"],
              "fuera_no_detectadas": e["fuera_no_detectadas"]}
    datos["cifras"] = {
        "rechazos_falsos": [len(e["rechazos_falsos"]), len(e["validas"])],
        "falta_tema": [len(e["falta_tema"]), len(e["validas"])],
        "tema_de_mas": [len(e["tema_de_mas"]), len(e["validas"])],
        "al_general": [len(e["al_general"]), len(e["validas"])],
        "mixtas_detectadas": [mixtas_bien, len(e["mixtas"])],
        "fuera_detectadas": [fuera_bien, len(e["fuera"])]}
    datos["fallas"] = {n: detalle(f) for n, f in fallas.items()}
    for n, filas in datos["fallas"].items():
        if not filas:
            continue
        titulo = TITULOS_LISTAS.get(n, f"Fallan en {n.replace('_', ' ')}")
        lineas.append(f"{titulo} ({len(filas)}):")
        for f in filas:
            esperado = f["esperado"] if isinstance(f["esperado"], str) else "+".join(f["esperado"]) or "fuera"
            probs = " ".join(f"{t}={p:.2f}" for t, p in f["probabilidades"].items())
            lineas.append(f"  {f['id']} «{f['texto']}»: esperado {esperado}, fue a {f['ruta']} [{probs}]")

    if nombre != BANCO:
        metas = {}
        for cifra, meta, texto in (("rechazos_falsos", META_RECHAZOS_FALSOS, "rechazos falsos"),
                                   ("falta_tema", META_FALTA_TEMA, "«falta un tema o es otro»")):
            parte, total = datos["cifras"][cifra]
            if faltan or not total:
                metas[cifra] = None
                veredicto = f"SIN VEREDICTO, faltan {faltan} respuestas"
            else:
                metas[cifra] = parte / total <= meta
                veredicto = "SE CUMPLE" if metas[cifra] else "NO SE CUMPLE"
            lineas.append(f"Meta de {texto} (≤ {meta * 100:.0f} %): {veredicto}")
        datos["metas"] = metas
    return lineas, datos


# ── comando ────────────────────────────────────────────────────────────────

def _argumentos(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evaluacion.medir_intencion", description=__doc__.split("\n")[0])
    p.add_argument("--llamar", action="store_true", help="hace las llamadas que faltan (GASTA crédito de TypeSafe)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--solo-ajuste", action="store_true", help="no usa «comprobacion»")
    g.add_argument("--banco", action="store_true", help="informa además el banco (no afecta los umbrales)")
    p.add_argument("--modelo", default=MODELO_POR_DEFECTO, help="versión fijada de JEV")
    p.add_argument("--precios", help="JSON {modelo: [entrada, salida]} en USD por millón de tokens")
    p.add_argument("--pausa", type=float, default=0.5, help="segundos entre llamadas")
    p.add_argument("--salida", type=Path, default=SALIDA_POR_DEFECTO, help="carpeta de respuestas e informe")
    return p.parse_args(argv)


def _crear_clasificador(llave: str, modelo: str) -> ClasificadorIntencion:
    # Sin la pausa del chat: aquí las fallas seguidas detienen el comando (ver ``llamar``).
    return ClasificadorJev(llave, modelo, fallas_seguidas=sys.maxsize)


def main(argv: list[str] | None = None,
         crear: Callable[[str, str], ClasificadorIntencion] = _crear_clasificador) -> int:
    a = _argumentos(argv)
    try:
        salida = validar_salida(a.salida, "el resultado")
        precios = validar_precios(a.precios) if a.precios else settings.precios_llm
        precio = precios.get(a.modelo)
        if precio is not None and len(precio) != 2:
            precio = None

        nombres = [AJUSTE] if a.solo_ajuste else [AJUSTE, COMPROBACION, *([BANCO] if a.banco else [])]
        conjuntos = {n: casos_banco() if n == BANCO else casos_propios(n) for n in nombres}
        textos = _textos_clasificador()
        claves = {n: [clave(c, a.modelo, textos) for c in casos] for n, casos in conjuntos.items()}

        ruta = salida / ARCHIVO_RESPUESTAS
        hechas = {f["clave"]: f for f in leer_respuestas(ruta) if f.get("ok")}
        pendientes = {k: c for n in nombres for c, k in zip(conjuntos[n], claves[n]) if k not in hechas}
        total = len({k for ks in claves.values() for k in ks})
        entrada = estimar_tokens_entrada(list(pendientes.values()), textos)
        print(f"Modelo {a.modelo}. Preguntas distintas: {total}; ya guardadas: {total - len(pendientes)}; "
              f"llamadas por hacer: {len(pendientes)}.")
        print(f"Estimado de lo que falta: {entrada} tokens de entrada (caracteres/4; sin la salida), "
              f"costo {_usd(_costo(entrada, 0, precio))}.")

        if pendientes and a.llamar:
            if falta_llave(settings.typesafe_api_key):
                raise ErrorMedicion("falta TYPESAFE_API_KEY (vacía o de plantilla)")
            try:
                llamar(pendientes, crear(settings.typesafe_api_key, a.modelo), a.modelo, ruta, a.pausa)
            except KeyboardInterrupt:
                raise ErrorMedicion("interrumpido: lo respondido quedó guardado") from None
        elif pendientes:
            print("No se llamó a nadie. Con --llamar se hacen esas llamadas (gastan crédito).")

        intentos = leer_respuestas(ruta)
        if not intentos:
            return 0
        hechas = {f["clave"]: f for f in intentos if f.get("ok")}

        ajuste = [(c, hechas[k]) for c, k in zip(conjuntos[AJUSTE], claves[AJUSTE]) if k in hechas]
        umbrales = proponer_umbrales([c for c, _ in ajuste], [r for _, r in ajuste]) if ajuste else None
        lineas = []
        if umbrales:
            provisional = len(ajuste) < len(conjuntos[AJUSTE])
            lineas.append(f"Umbrales propuestos con «ajuste»{' (PROVISIONALES: faltan respuestas)' if provisional else ''}: "
                          f"filtro {umbrales[0]:.2f} (rechaza si «es del tema» queda por debajo), "
                          f"intención {umbrales[1]:.2f} (un tema es «sí» desde ahí).")
        documento: dict[str, Any] = {
            "modelo": a.modelo, "precio": precio,
            "umbrales": dict(zip(("filtro", "intencion"), umbrales)) if umbrales else None, "conjuntos": {}}
        for nombre in nombres:
            texto, datos = informe_conjunto(nombre, conjuntos[nombre], claves[nombre], hechas, intentos,
                                            umbrales, precio)
            if nombre == BANCO:
                texto.insert(2, "Solo informe: el banco no ajusta los umbrales.")
            lineas += texto
            documento["conjuntos"][nombre] = datos

        escribir_atomico(salida / "informe.json", json.dumps(documento, ensure_ascii=False, indent=2))
        escribir_atomico(salida / "informe.txt", "\n".join(lineas) + "\n")
        print("\n".join(lineas))
        print(f"\nInforme en {salida}/informe.txt e informe.json")
        return 0
    except (ErrorMedicion, ErrorCaptura, ErrorInforme) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
