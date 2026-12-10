"""Concordancia del juez con una muestra revisada a mano (el control del juez en la v0).

    python -m evaluacion.concordancia --juez <corrida>.juez.json --muestra muestra.csv [--meta 0.85]

La muestra es un CSV con las columnas ``id`` y ``resultado``: ``si``/``pasa`` (la respuesta es
consistente con la esperada) o ``no``/``falla``. Solo se comparan las preguntas que el juez calificó
(SCORED o NOT_ANSWERED); las demás se listan aparte. No llama a ningún modelo.
Sale con código 0 si la concordancia alcanza la meta (85 % por defecto) y 1 si no.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import unicodedata
from pathlib import Path
from typing import Any

META = 0.85
_SI = {"si", "pasa", "paso", "true", "1", "ok", "aceptada"}
_NO = {"no", "falla", "fallo", "false", "0", "rechazada"}


class ErrorMuestra(ValueError):
    pass


def _norm(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto.strip().lower())
                   if unicodedata.category(c) != "Mn")


def leer_muestra(ruta: str | Path) -> dict[str, bool]:
    with open(ruta, encoding="utf-8", newline="") as f:
        lector = csv.DictReader(f)
        if not lector.fieldnames or not {"id", "resultado"} <= {c.strip() for c in lector.fieldnames}:
            raise ErrorMuestra("la muestra necesita las columnas «id» y «resultado»")
        muestra: dict[str, bool] = {}
        for n, fila in enumerate(lector, start=2):
            fila = {k.strip(): (v or "") for k, v in fila.items() if k}
            i, valor = fila["id"].strip(), _norm(fila["resultado"])
            if not i:
                continue
            if i in muestra:
                raise ErrorMuestra(f"fila {n}: el id {i} está repetido")
            if valor in _SI:
                muestra[i] = True
            elif valor in _NO:
                muestra[i] = False
            else:
                raise ErrorMuestra(f"fila {n}: resultado {fila['resultado']!r} no es si/no")
    if not muestra:
        raise ErrorMuestra("la muestra está vacía")
    return muestra


def concordancia(juez: dict[str, Any], muestra: dict[str, bool], meta: float = META) -> dict[str, Any]:
    por_id = {r["id"]: r for r in juez.get("resultados", [])}
    comparables, desacuerdos, sin_juicio, fuera = 0, [], [], []
    acuerdos = 0
    for i, humano in muestra.items():
        r = por_id.get(i)
        if r is None:
            fuera.append(i)
        elif r["outcome"] not in ("SCORED", "NOT_ANSWERED"):
            sin_juicio.append({"id": i, "outcome": r["outcome"]})
        else:
            comparables += 1
            if bool(r["passed"]) == humano:
                acuerdos += 1
            else:
                desacuerdos.append({"id": i, "juez": bool(r["passed"]), "persona": humano,
                                    "outcome": r["outcome"], "motivo": r.get("motivo", "")})
    valor = round(acuerdos / comparables, 4) if comparables else None
    return {"comparadas": comparables, "acuerdos": acuerdos, "concordancia": valor, "meta": meta,
            "cumple_meta": valor is not None and valor >= meta, "desacuerdos": desacuerdos,
            "sin_juicio_del_juez": sin_juicio, "ids_fuera_de_la_corrida": fuera,
            "juez_igual_al_bot": juez.get("juez_igual_al_bot")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--juez", type=Path, required=True, help="<corrida>.juez.json")
    parser.add_argument("--muestra", type=Path, required=True, help="CSV con id y resultado (si/no)")
    parser.add_argument("--meta", type=float, default=META)
    a = parser.parse_args(argv)
    try:
        juez = json.loads(a.juez.read_text(encoding="utf-8"))
        informe = concordancia(juez, leer_muestra(a.muestra), a.meta)
    except (OSError, ValueError) as exc:
        print(f"No se pudo calcular: {exc}", file=sys.stderr)
        return 2
    c = informe["concordancia"]
    print(f"Concordancia {'-' if c is None else f'{c:.1%}'} ({informe['acuerdos']}/{informe['comparadas']}) "
          f"frente a la meta de {a.meta:.0%}: {'CUMPLE' if informe['cumple_meta'] else 'NO CUMPLE'}")
    for d in informe["desacuerdos"]:
        print(f"  desacuerdo {d['id']}: juez {'pasa' if d['juez'] else 'no pasa'}, "
              f"persona {'pasa' if d['persona'] else 'no pasa'}")
    for s in informe["sin_juicio_del_juez"]:
        print(f"  sin juicio {s['id']}: {s['outcome']}")
    if informe["ids_fuera_de_la_corrida"]:
        print(f"  ids que no están en la corrida: {', '.join(informe['ids_fuera_de_la_corrida'])}")
    if informe["juez_igual_al_bot"]:
        print("  Aviso: el juez es el mismo proveedor y modelo que el bot.")
    return 0 if informe["cumple_meta"] else 1


if __name__ == "__main__":
    sys.exit(main())
