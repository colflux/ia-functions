"""Concordancia del juez con una segunda opinión sobre una muestra (el control del juez).

    python -m evaluacion.concordancia --juez <corrida>.juez.json --muestra <carpeta>/segunda_opinion.csv [--meta 0.85]

La muestra es un CSV con las columnas id y resultado y, si viene de una muestra
estratificada, peso. El resultado puede ser el de la rúbrica (correcta, parcial o
incorrecta), y entonces se compara tal cual, o un sí o no (si/pasa o no/falla),
y entonces se compara si la respuesta es aceptable (correcta o parcial). La segunda opinión puede
venir de una persona o de otro modelo. Solo se comparan las preguntas que el juez calificó
(JUZGADA); las demás se listan aparte. No llama a ningún modelo.

Solo se comparan las respuestas firmes: las preguntas del banco que están en prueba
(provisional en el juicio) no entran en la concordancia ni en la población que estima; se
listan aparte en en_prueba.

Cifras:

- concordancia: acuerdos / comparadas, sin pesos (lo que pasó en la muestra).
- concordancia_estimada: el acuerdo estimado para todas las respuestas juzgadas. Cada fila
  cuenta con su peso (cuántas respuestas de la corrida representa: 1 para las dudosas, que
  entran todas, y N_t/n_t para las no dudosas de la categoría t). Sin pesos es igual a
  concordancia. ponderada es la misma cifra con su nombre anterior (se conserva).
- ic95: intervalo de confianza del 95 % de Wilson sobre la concordancia estimada, con el
  tamaño efectivo de Kish n_efectivo = (Σ peso)² / Σ peso² (sin pesos, n_efectivo =
  comparadas y es el intervalo de Wilson de siempre). Es una aproximación: no corrige por
  población finita.
- sesgo_neto: tasa ponderada de «correcta» según el juez menos la de la segunda opinión,
  sobre las comparadas (positivo: el juez infla; negativo: el juez es más severo).
- acuerdo_binario: {valor, ic95, comparadas}, el acuerdo ponderado en «correcta sí o
  no» (parcial e incorrecta cuentan como «no»), con Wilson y el n efectivo de esas filas.
  sesgo_neto y acuerdo_binario solo usan las filas cuya segunda opinión viene con un
  resultado de la rúbrica (un sí o no no dice si la respuesta es correcta o parcial); si no hay
  ninguna, valen None.
- por_estrato: acuerdo sin pesos entre las dudosas del juez y entre las no_dudosas.

Los pesos se toman tal como vienen y deben estar calculados sobre las filas que de verdad se
comparan: evaluacion.segunda_opinion recalcula N_t/n_t con n_t = las de la muestra que sí
tienen segunda opinión (una FAILED no hace pesar menos a su estrato).

La meta (85 % por defecto) se decide sobre la concordancia estimada, no sobre el límite inferior
del intervalo. Sale con código 0 si la alcanza, 1 si no y 2 si no se pudo calcular (archivo
inválido o ninguna respuesta comparable).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
import unicodedata
from pathlib import Path
from typing import Any

from evaluacion.esquema import mensaje_error_so

META = 0.85
Z_95 = 1.959963984540054
_SI = {"si", "pasa", "paso", "true", "1", "ok", "aceptada"}
_NO = {"no", "falla", "fallo", "false", "0", "rechazada"}
_RESULTADOS = {"correcta", "parcial", "incorrecta"}
_ACEPTABLES = {"correcta", "parcial"}

TEXTO_NO_CUMPLE = ("La concordancia estimada está bajo la meta. Revisa los desacuerdos de arriba. No publiques el informe "
                   "como definitivo y consulta si hay que ajustar la rúbrica o cambiar de juez.")


NOTA_META = "La meta se decide sobre la estimación, no sobre el límite inferior del intervalo."
TEXTO_SIN_COMPARABLES = ("Ninguna respuesta de la muestra se puede comparar con el juez: la concordancia "
                         "estimada no se puede calcular. Revisa que la muestra sea de esta corrida.")


class ErrorMuestra(ValueError):
    pass


def candidatas(filas_juicio: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filas del juicio que pueden entrar en la segunda opinión: las que JEV calificó con
    criterios (JUZGADA; una respuesta vacía es incorrecta sin modelo y no tiene nada que
    comparar), con id y que no son de preguntas en prueba (provisional). Es la población de la
    muestra, de los pesos y de la huella de abajo; evaluacion.segunda_opinion usa esta misma
    función para que las dos nunca diverjan."""
    return [x for x in filas_juicio
            if x.get("outcome") == "JUZGADA" and x.get("criterios") and x.get("id") and not x.get("provisional")]


def huella_candidatas(filas_juicio: list[dict[str, Any]]) -> str:
    """sha256 de las candidatas de la segunda opinión (ver candidatas), ordenadas por id, con
    (id, dudosa, respuesta_sha256) de cada una. Si cambia, el juicio ya no es el que vio la
    segunda opinión guardada (p. ej. se repitieron las saturadas y se volvió a juzgar): su
    muestra y sus pesos ya no valen. segunda_opinion.json la guarda en candidatas_sha256."""
    filas = sorted(([str(x["id"]), bool(x.get("dudosa")), x.get("respuesta_sha256") or ""]
                    for x in candidatas(filas_juicio)), key=lambda f: f[0])
    contenido = json.dumps(filas, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(contenido.encode("utf-8")).hexdigest()


def porcentaje(valor: float | None, decimales: int = 1) -> str:
    """Formato colombiano: coma decimal y espacio antes del signo («93,3 %»)."""
    if valor is None:
        return "sin dato"
    return f"{valor * 100:.{decimales}f}".replace(".", ",") + " %"


def porcentaje_meta(meta: float) -> str:
    """La meta sin decimales si es un entero de por ciento («85 %»)."""
    return porcentaje(meta, 0 if abs(meta * 100 - round(meta * 100)) < 1e-9 else 1)


def _norm(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto.strip().lower())
                   if unicodedata.category(c) != "Mn")


def _filas(ruta: str | Path) -> tuple[list[str], list[tuple[int, dict[str, str]]]]:
    with open(ruta, encoding="utf-8", newline="") as f:
        lector = csv.DictReader(f)
        columnas = [c.strip() for c in (lector.fieldnames or [])]
        filas = [(n, {k.strip(): (v or "") for k, v in fila.items() if k}) for n, fila in enumerate(lector, start=2)]
    return columnas, filas


def leer_muestra(ruta: str | Path) -> dict[str, bool | str]:
    columnas, filas = _filas(ruta)
    if not {"id", "resultado"} <= set(columnas):
        raise ErrorMuestra("la muestra necesita las columnas «id» y «resultado»")
    muestra: dict[str, bool | str] = {}
    for n, fila in filas:
        i, valor = fila["id"].strip(), _norm(fila["resultado"])
        if not i:
            continue
        if i in muestra:
            raise ErrorMuestra(f"fila {n}: el id {i} está repetido")
        if valor in _RESULTADOS:
            muestra[i] = valor
        elif valor in _SI:
            muestra[i] = True
        elif valor in _NO:
            muestra[i] = False
        else:
            raise ErrorMuestra(f"fila {n}: resultado {fila['resultado']!r} no es correcta/parcial/"
                               "incorrecta ni si/no")
    if not muestra:
        raise ErrorMuestra("la muestra está vacía")
    return muestra


def leer_pesos(ruta: str | Path) -> dict[str, float]:
    """Los pesos de la columna opcional ``peso`` (``{}`` si el CSV no la trae). Si la columna
    está, cada fila con id debe traer un número mayor que 0 (punto o coma decimal)."""
    columnas, filas = _filas(ruta)
    if "peso" not in columnas:
        return {}
    pesos: dict[str, float] = {}
    for n, fila in filas:
        i = (fila.get("id") or "").strip()
        if not i:
            continue
        texto = fila["peso"].strip().replace(",", ".")
        try:
            peso = float(texto)
        except ValueError:
            raise ErrorMuestra(f"fila {n}: peso {fila['peso']!r} no es un número") from None
        if not math.isfinite(peso) or peso <= 0:
            raise ErrorMuestra(f"fila {n}: el peso debe ser un número mayor que 0 (vino {fila['peso']!r})")
        pesos[i] = peso
    return pesos


def _acuerdo(juez_resultado: str | None, segunda: bool | str) -> bool:
    """Con un resultado de la rúbrica se compara tal cual; con un sí o no, si es aceptable."""
    if isinstance(segunda, str):
        return juez_resultado == segunda
    return (juez_resultado in _ACEPTABLES) == segunda


def wilson(p: float, n: float, z: float = Z_95) -> tuple[float, float]:
    """Intervalo de Wilson para una proporción ``p`` con tamaño (efectivo) ``n`` > 0."""
    z2 = z * z
    centro = (p + z2 / (2 * n)) / (1 + z2 / n)
    medio = z * math.sqrt(max(p * (1 - p) / n + z2 / (4 * n * n), 0.0)) / (1 + z2 / n)
    bajo, alto = max(0.0, centro - medio), min(1.0, centro + medio)
    # En los extremos el límite es exacto (evita 0,9999… por redondeo).
    return (0.0 if p <= 0 else bajo), (1.0 if p >= 1 else alto)


def _estrato(comparadas: int, acuerdos: int) -> dict[str, Any]:
    return {"comparadas": comparadas, "acuerdos": acuerdos,
            "valor": round(acuerdos / comparadas, 4) if comparadas else None}


def _ponderado(filas: list[tuple[float, bool]]) -> tuple[float, float]:
    """(proporción ponderada de los ``True``, n efectivo de Kish) de pares (peso, valor)."""
    suma_w = sum(w for w, _ in filas)
    suma_w2 = sum(w * w for w, _ in filas)
    return sum(w for w, v in filas if v) / suma_w, suma_w * suma_w / suma_w2


def concordancia(juez: dict[str, Any], muestra: dict[str, bool | str], meta: float = META,
                 pesos: dict[str, float] | None = None) -> dict[str, Any]:
    """Compara el juez con la segunda opinión. Con ``pesos`` (id → peso) estima el acuerdo de
    toda la corrida; sin pesos, cada fila pesa 1. Ver el docstring del módulo."""
    por_id = {r["id"]: r for r in juez.get("resultados", [])}
    desacuerdos, sin_juicio, fuera, en_prueba = [], [], [], []
    acuerdos = 0
    filas: list[tuple[float, bool]] = []              # (peso, acuerdo)
    binarias: list[tuple[float, bool, bool]] = []     # (peso, juez correcta, segunda correcta)
    estratos = {"dudosas": [0, 0], "no_dudosas": [0, 0]}
    for i, segunda in muestra.items():
        r = por_id.get(i)
        if r is None:
            fuera.append(i)
            continue
        if r.get("provisional"):
            en_prueba.append(i)
            continue
        if r["outcome"] != "JUZGADA":
            sin_juicio.append({"id": i, "outcome": r["outcome"]})
            continue
        if pesos:
            if i not in pesos:
                raise ErrorMuestra(f"falta el peso de {i}: o todas las filas comparadas traen peso o ninguna")
            w = float(pesos[i])
        else:
            w = 1.0
        estrato = estratos["dudosas" if r.get("dudosa") else "no_dudosas"]
        estrato[0] += 1
        acuerdo = _acuerdo(r.get("resultado"), segunda)
        filas.append((w, acuerdo))
        if isinstance(segunda, str):
            binarias.append((w, r.get("resultado") == "correcta", segunda == "correcta"))
        if acuerdo:
            acuerdos += 1
            estrato[1] += 1
        else:
            desacuerdos.append({"id": i, "juez": r.get("resultado"), "segunda_opinion": segunda,
                                "dudosa": bool(r.get("dudosa")), "motivo": r.get("motivo", ""),
                                "peso": round(w, 4)})
    comparables = len(filas)
    valor = round(acuerdos / comparables, 4) if comparables else None
    ic95: list[float] | None
    if comparables:
        ponderada, n_efectivo = _ponderado(filas)
        bajo, alto = wilson(ponderada, n_efectivo)
        ic95 = [round(bajo, 4), round(alto, 4)]
        ponderada, n_efectivo = round(ponderada, 4), round(n_efectivo, 2)
    else:
        ponderada = n_efectivo = ic95 = None
    sesgo: float | None = None
    binario: dict[str, Any] = {"valor": None, "ic95": None, "comparadas": len(binarias)}
    if binarias:
        tasa_juez, _ = _ponderado([(w, j) for w, j, _ in binarias])
        tasa_segunda, _ = _ponderado([(w, s2) for w, _, s2 in binarias])
        sesgo = round(tasa_juez - tasa_segunda, 4)
        p_bin, n_bin = _ponderado([(w, j == s2) for w, j, s2 in binarias])
        b_bajo, b_alto = wilson(p_bin, n_bin)
        binario.update(valor=round(p_bin, 4), ic95=[round(b_bajo, 4), round(b_alto, 4)])
    return {"comparadas": comparables, "acuerdos": acuerdos, "concordancia": valor,
            "concordancia_estimada": ponderada, "ponderada": ponderada, "con_pesos": bool(pesos),
            "n_efectivo": n_efectivo, "ic95": ic95, "sesgo_neto": sesgo, "acuerdo_binario": binario,
            "por_estrato": {k: _estrato(*v) for k, v in estratos.items()},
            "meta": meta, "cumple_meta": ponderada is not None and ponderada >= meta,
            "desacuerdos": desacuerdos, "sin_juicio_del_juez": sin_juicio, "ids_fuera_de_la_corrida": fuera,
            "en_prueba": en_prueba}


def texto_sesgo(sesgo: float | None) -> str | None:
    """El sesgo neto en lenguaje llano (puntos porcentuales), o None si no hay dato."""
    if sesgo is None:
        return None
    puntos = f"{abs(sesgo) * 100:.1f}".replace(".", ",")
    if puntos == "0,0":
        return "El juez califica como correctas la misma proporción de respuestas que la segunda opinión."
    unidad = "punto" if puntos == "1,0" else "puntos"
    lado = "más" if sesgo > 0 else "menos"
    return f"El juez califica como correctas {puntos} {unidad} {lado} que la segunda opinión."


def resumen(informe: dict[str, Any], hechas: int | None = None, total: int | None = None) -> list[str]:
    """Las líneas de consola de un informe de concordancia (sin los desacuerdos).

    Con ``hechas`` < ``total`` (muestra incompleta) no se da veredicto: se dice cuántas van."""
    c, p, ic = informe["concordancia"], informe.get("concordancia_estimada", informe["ponderada"]), informe["ic95"]
    meta = porcentaje_meta(informe["meta"])
    incompleta = hechas is not None and total is not None and hechas < total
    if p is None:
        if incompleta:
            return [f"Concordancia estimada: sin dato todavía; muestra incompleta ({hechas} de {total}): "
                    "todavía no hay veredicto"]
        return ["Concordancia estimada: sin dato (ninguna respuesta comparable)"]
    if incompleta:
        veredicto = f"muestra incompleta ({hechas} de {total}): todavía no hay veredicto"
    else:
        veredicto = "CUMPLE" if informe["cumple_meta"] else "NO CUMPLE"
    lineas = [f"Concordancia estimada {porcentaje(p)} (IC 95 %: {porcentaje(ic[0])} a {porcentaje(ic[1])}) "
              f"frente a la meta de {meta}: {veredicto}"]
    if informe.get("con_pesos") and p != c:
        lineas.append(f"  En la muestra, sin pesos: {porcentaje(c)} ({informe['acuerdos']} de {informe['comparadas']})")
    elif incompleta:
        lineas.append(f"  Acuerdos hasta ahora: {informe['acuerdos']} de {informe['comparadas']}")
    else:
        lineas[0] += f" ({informe['acuerdos']} de {informe['comparadas']})"
    if not incompleta:
        lineas.append(f"  {NOTA_META}")
    sesgo = texto_sesgo(informe.get("sesgo_neto"))
    if sesgo:
        lineas.append(f"  Sesgo neto: {sesgo[0].lower()}{sesgo[1:]}")
    binario = informe.get("acuerdo_binario") or {}
    if binario.get("valor") is not None:
        b_ic = binario["ic95"]
        lineas.append(f"  Acuerdo en «correcta sí o no»: {porcentaje(binario['valor'])} "
                      f"(IC 95 %: {porcentaje(b_ic[0])} a {porcentaje(b_ic[1])})")
    for nombre, texto in (("dudosas", "dudosas del juez"), ("no_dudosas", "no dudosas")):
        e = informe["por_estrato"][nombre]
        if e["comparadas"]:
            lineas.append(f"  {texto.capitalize()}: {porcentaje(e['valor'])} ({e['acuerdos']} de {e['comparadas']})")
    return lineas


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--juez", type=Path, required=True, help="<corrida>.juez.json")
    parser.add_argument("--muestra", type=Path, required=True,
                        help="CSV con id, resultado (correcta/parcial/incorrecta, o si/no) y, opcional, peso")
    parser.add_argument("--meta", type=float, default=META, help="concordancia mínima (0.85 = 85 %%)")
    a = parser.parse_args(argv)
    try:
        juez = json.loads(a.juez.read_text(encoding="utf-8"))
        informe = concordancia(juez, leer_muestra(a.muestra), a.meta, leer_pesos(a.muestra))
    except FileNotFoundError as exc:
        print(f"No se pudo calcular la concordancia: no existe el archivo {exc.filename}. Revisa la ruta.",
              file=sys.stderr)
        return 2
    except OSError as exc:
        mensaje = mensaje_error_so(exc)
        print(f"No se pudo calcular la concordancia: {mensaje[:1].lower()}{mensaje[1:]}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"No se pudo calcular la concordancia: {exc}. Revisa el archivo del juez y el CSV de la muestra.",
              file=sys.stderr)
        return 2
    if informe["concordancia_estimada"] is None:
        print(TEXTO_SIN_COMPARABLES, file=sys.stderr)
        return 2
    for linea in resumen(informe):
        print(linea)
    for d in informe["desacuerdos"]:
        segunda = d["segunda_opinion"]
        texto = segunda if isinstance(segunda, str) else ("aceptable" if segunda else "no aceptable")
        print(f"  Desacuerdo en {d['id']}: juez {d['juez']}{' (dudosa)' if d['dudosa'] else ''}, "
              f"segunda opinión {texto}")
    for s in informe["sin_juicio_del_juez"]:
        print(f"  Sin juicio del juez en {s['id']}: {s['outcome']}")
    if informe["ids_fuera_de_la_corrida"]:
        print(f"  Ids que no están en la corrida: {', '.join(informe['ids_fuera_de_la_corrida'])}")
    if informe["en_prueba"]:
        print(f"  Preguntas en prueba (no cuentan): {', '.join(informe['en_prueba'])}")
    if not informe["cumple_meta"]:
        print(TEXTO_NO_CUMPLE)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
