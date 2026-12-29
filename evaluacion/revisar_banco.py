"""Revisión del banco sin gastar: formato, referencias a la copia y preguntas puntuales del juez.

    .venv/bin/python -m evaluacion.revisar_banco                 # todo el banco
    .venv/bin/python -m evaluacion.revisar_banco --estricto      # falta de puntuales = error
    .venv/bin/python -m evaluacion.revisar_banco --mostrar B07   # lo que recibirá JEV en B07
    .venv/bin/python -m evaluacion.revisar_banco --mostrar B07 --json

No llama a ningún modelo, no usa la red ni el bot y no importa ``app``: lee el banco
(``evaluacion/banco/`` por defecto) y la copia de la API (``evaluacion/datos/copia_api.json`` si
existe, o la de ``--copia``).

Qué revisa, en este orden:

1. El formato del banco (``evaluacion.banco.cargar_banco``): campos, tipos, marcadores con su
   parámetro y la forma de ``debe``/``no_debe``/``omitir_generales``. Con errores no sigue.
2. Qué preguntas que se juzgan no tienen puntuales todavía (no depende de la copia). **Modo de
   transición**: mientras se escriben, es un aviso (código 0); con ``--estricto`` es un error
   (código 1). El juez, en cambio, no arranca si a alguna pregunta por juzgar le faltan.
3. Contra la copia, cada pregunta que se juzga: que sus referencias ``copia:`` resuelvan, que la
   respuesta esperada quede sin marcadores y que sus preguntas puntuales se armen con todos los
   marcadores llenos (``rubrica.puntuales_de``, lo mismo que hace el juez). Sin la copia esas
   preguntas quedan «sin comprobar»: es un aviso, y con ``--estricto`` un error (no se puede
   garantizar lo que exige el juez).
4. Avisa las ``omitir_generales`` que sobran: quitan una general que la regla ya no aplica.

No necesitan puntuales las que no se juzgan: pendientes (texto null), con ``falta_insumo``, las
que requieren ``telegram_grupo`` (prueba manual) y las que envían una confirmación («confirmo»,
«confirmar»…: nunca corren). Esta revisión busca la confirmación en el texto sin resolver; el
ejecutor la busca en el texto ya resuelto con ``guardias.es_confirmacion``, que además acepta las
``CONFIRMATIONS`` de la app: todas contienen «confirmo» o «confirmar» (lo comprueba una prueba),
así que solo difieren si un marcador introduce la palabra, y entonces esta revisión pide
puntuales de más, nunca de menos. Las respuestas fijas del bot sí se juzgan y sí las necesitan.

``--mostrar <id>`` imprime, ya resueltas con la copia, exactamente las preguntas que recibirá JEV
por esa pregunta (las de ``debe`` y ``no_debe`` y las generales que aplican, cada una con lo que
significa «sí» y «no»), las generales omitidas y el estado que acompaña la llamada. ``--json`` da
el mismo contenido como JSON (``preguntas`` es literalmente lo que va en los ``Noul``).

Código de salida: 0 sin errores (puede haber avisos); 1 errores del banco (o, con ``--estricto``,
preguntas sin puntuales o sin comprobar contra la copia); 2 no se pudo leer el banco o la copia,
o el id de ``--mostrar`` no existe.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from evaluacion.banco import CARPETA_BANCO, Banco, ErrorBanco, Pregunta, cargar_banco, marcadores
from evaluacion.copia_api import CopiaApi, ErrorCopia, Relleno, cargar_copia, rellenar
from evaluacion.esquema import motivo_error_so
from evaluacion.guardias import menciona_confirmacion
from evaluacion.rubrica import (
    AISLAMIENTO, ORIGEN_GENERAL, PREAMBULO, MarcadorSinValor, SinPuntuales, estado_jev,
    generales_que_aplican, preguntas_jev, puntuales_de,
)

REPO = Path(__file__).resolve().parents[1]
COPIA_POR_DEFECTO = REPO / "evaluacion" / "datos" / "copia_api.json"
RESPUESTA_DE_EJEMPLO = "«aquí va la respuesta del bot»"

AYUDA = """Revisa el banco sin gastar (sin red, sin modelos, sin el bot): formato, referencias a la
copia de la API y las preguntas puntuales del juez. Con --mostrar <id> imprime exactamente las
preguntas que recibirá JEV por esa pregunta, ya resueltas con la copia.

    .venv/bin/python -m evaluacion.revisar_banco
    .venv/bin/python -m evaluacion.revisar_banco --estricto
    .venv/bin/python -m evaluacion.revisar_banco --mostrar B07

Modo de transición: una pregunta que se juzga sin preguntas puntuales es un aviso; con --estricto
es un error (el juez no arranca mientras falte alguna). Guía para escribirlas:
evaluacion/banco/LEEME.txt, «Preguntas puntuales del juez».
Con --estricto también es un error no poder comprobarlas contra la copia (sin la copia).
Código de salida: 0 sin errores (puede haber avisos); 1 errores del banco (o, con --estricto,
preguntas sin puntuales o sin comprobar); 2 no se pudo leer el banco o la copia, o el id no existe.
"""


class ErrorRevision(Exception):
    """No se pudo revisar (banco o copia ilegibles, id inexistente): código 2."""


@dataclass
class Revision:
    """Lo que encontró la revisión. ``con_puntuales`` y ``sin_puntuales`` reparten todas las que se
    juzgan; ``sin_copia``: las que se juzgan y no se pudieron comprobar contra la copia;
    ``exentas``: id → por qué no se juzga; ``omisiones_de_mas``: id → generales que
    ``omitir_generales`` quita sin que la regla las aplique."""
    total: int = 0
    errores: list[str] = field(default_factory=list)
    con_puntuales: list[str] = field(default_factory=list)
    sin_puntuales: list[str] = field(default_factory=list)
    exentas: dict[str, str] = field(default_factory=dict)
    sin_copia: list[str] = field(default_factory=list)
    omisiones_de_mas: dict[str, list[str]] = field(default_factory=dict)

    @property
    def juzgables(self) -> int:
        return len(self.con_puntuales) + len(self.sin_puntuales)


def exencion(pregunta: Pregunta) -> str | None:
    """Por qué la pregunta no se juzga (no necesita puntuales), o None si se juzga."""
    if pregunta.pendiente:
        return "pendiente (texto null)"
    if pregunta.falta_insumo:
        return "falta de insumo"
    if "telegram_grupo" in pregunta.requiere:
        return "prueba manual: requiere telegram_grupo"
    turnos = [t["texto"] for t in pregunta.conversacion if t["rol"] == "usuario"]
    if any(menciona_confirmacion(t) for t in [*turnos, pregunta.texto or ""]):
        return "envía «confirmo»: nunca corre"
    return None


def _sustituir(texto: str, datos: dict[str, Any]) -> str:
    for nombre in marcadores(texto):
        if nombre in datos:
            texto = texto.replace("{" + nombre + "}", str(datos[nombre]))
    return texto


def preparar(pregunta: Pregunta, copia: CopiaApi | None) -> Relleno:
    """Los parámetros y valores calculados de la copia, como los calcula el ejecutor."""
    return rellenar(pregunta.parametros, pregunta.valores_esperados, pregunta.dato, copia)


def revisar(banco: Banco, copia: CopiaApi | None) -> Revision:
    """Revisa cada pregunta contra la copia (ver el docstring del módulo)."""
    rev = Revision(total=len(banco.preguntas))
    for p in banco.preguntas:
        motivo = exencion(p)
        if motivo:
            rev.exentas[p.id] = motivo
            continue
        # Si tiene puntuales no depende de la copia: se cuenta siempre.
        (rev.con_puntuales if p.tiene_puntuales else rev.sin_puntuales).append(p.id)
        relleno = preparar(p, copia)
        valores = p.valores_esperados if relleno.falta else relleno.valores_esperados
        de_mas = sorted(set(p.omitir_generales) - set(generales_que_aplican(replace(p, omitir_generales={}),
                                                                           valores)))
        if de_mas:
            rev.omisiones_de_mas[p.id] = de_mas
        if relleno.falta:
            if relleno.error_banco:
                rev.errores.append(f"{p.id}: la referencia a la copia de la API no resuelve: {relleno.falta}")
            else:
                rev.sin_copia.append(p.id)
            continue
        datos = {**p.parametros, **relleno.parametros}
        sueltos = sorted(marcadores(_sustituir(p.respuesta_esperada or "", datos)))
        if sueltos:
            rev.errores.append(f"{p.id}: la respuesta esperada usa {', '.join('{' + m + '}' for m in sueltos)} "
                               "sin valor en parametros")
        if p.tiene_puntuales:
            try:
                puntuales_de(p, relleno.parametros, relleno.valores_esperados)
            except MarcadorSinValor as exc:
                rev.errores.append(str(exc))
    return rev


def _ruta(ruta: str | Path) -> str:
    """La ruta relativa al repositorio (donde se corren los comandos), o tal cual."""
    try:
        return str(Path(ruta).resolve().relative_to(REPO))
    except (ValueError, OSError):
        return str(ruta)


def _lista(ids: list[str]) -> str:
    return ", ".join(ids)


def informe_revision(rev: Revision, ruta_banco: Path, copia: CopiaApi | None, estricto: bool) -> tuple[str, int]:
    """El texto para la persona y el código de salida."""
    lineas = [f"Banco {_ruta(ruta_banco)}: {rev.total} preguntas, formato válido."]
    if copia is None:
        lineas.append("  Sin copia de la API: las referencias «copia:» no se comprobaron (indica una con --copia).")
    else:
        lineas.append(f"  Copia de la API: {_ruta(copia.ruta)} (fecha {copia.fecha or 'desconocida'}).")
    if rev.errores:
        lineas.append(f"  Errores del banco ({len(rev.errores)}):")
        lineas += [f"    - {e}" for e in rev.errores]
    elif copia is None:
        lineas.append("  Sin copia: no se comprobaron las referencias ni los marcadores contra la copia.")
    else:
        lineas.append("  Sin errores contra la copia.")
    lineas.append(f"  Preguntas puntuales del juez: {len(rev.con_puntuales)} de {rev.juzgables} preguntas que se "
                  "juzgan las tienen.")
    if rev.sin_puntuales:
        etiqueta = "ERROR" if estricto else "Aviso (modo de transición)"
        lineas.append(f"    {etiqueta}: {len(rev.sin_puntuales)} sin puntuales; el juez no arranca mientras falte "
                      f"alguna: {_lista(rev.sin_puntuales)}")
    if rev.sin_copia:
        etiqueta = "ERROR: sin comprobar" if estricto else "Sin comprobar"
        lineas.append(f"    {etiqueta} (necesitan la copia; indícala con --copia) {len(rev.sin_copia)}: "
                      f"{_lista(rev.sin_copia)}")
    if rev.exentas:
        lineas.append(f"    No se juzgan (no necesitan puntuales) {len(rev.exentas)}: "
                      + "; ".join(f"{i} ({m})" for i, m in rev.exentas.items()))
    if rev.omisiones_de_mas:
        lineas.append(f"  Aviso: omitir_generales quita generales que ya no aplican (bórralas) en "
                      f"{len(rev.omisiones_de_mas)}: "
                      + "; ".join(f"{i} ({', '.join(g)})" for i, g in rev.omisiones_de_mas.items()))
    codigo = 1 if rev.errores or (estricto and (rev.sin_puntuales or rev.sin_copia)) else 0
    if codigo:
        lineas.append("Corrige lo anterior y repite la revisión. Para ver lo que recibirá JEV en una pregunta: "
                      ".venv/bin/python -m evaluacion.revisar_banco --mostrar <id>")
    elif rev.sin_copia:
        lineas.append(f"Revisión sin errores, pero {len(rev.sin_copia)} sin comprobar contra la copia: repítela con "
                      "--copia <copia_api.json> (o con la copia en evaluacion/datos/) antes de juzgar.")
    else:
        lineas.append("Revisión sin errores. Siguiente: --mostrar <id> en las preguntas que cambiaste, luego las "
                      "pruebas del banco (evaluacion/banco/LEEME.txt).")
    return "\n".join(lineas), codigo


def mostrar(banco: Banco, copia: CopiaApi | None, id_pregunta: str) -> dict[str, Any]:
    """Lo que recibirá JEV por una pregunta: puntuales resueltas, generales y estado de ejemplo.
    Lanza ``ErrorRevision`` si no existe o no se puede resolver."""
    try:
        p = banco.por_id(id_pregunta)
    except KeyError:
        raise ErrorRevision(f"el banco no tiene la pregunta {id_pregunta}") from None
    motivo = exencion(p)
    if motivo and not p.tiene_puntuales:
        return {"id": p.id, "tipo": p.tipo, "no_se_juzga": motivo, "generales": [],
                "generales_omitidas": dict(p.omitir_generales), "puntuales": [], "preguntas": {}, "estado": None}
    relleno = preparar(p, copia)
    if relleno.falta:
        raise ErrorRevision(f"{p.id}: no se pueden calcular sus marcadores ({relleno.falta})")
    datos = {**p.parametros, **relleno.parametros}
    texto = _sustituir(p.texto or "", datos)
    try:
        puntuales = puntuales_de(p, relleno.parametros, relleno.valores_esperados)
    except (SinPuntuales, MarcadorSinValor) as exc:
        raise ErrorRevision(f"{exc}. Revisa la pregunta con la guía de evaluacion/banco/LEEME.txt") from None
    estado = estado_jev(p, {"texto_enviado": texto, "respuesta": RESPUESTA_DE_EJEMPLO}, relleno.valores_esperados,
                        parametros=relleno.parametros)
    return {"id": p.id, "tipo": p.tipo, "no_se_juzga": motivo,
            "generales": generales_que_aplican(p, relleno.valores_esperados),
            "generales_omitidas": dict(p.omitir_generales),
            "puntuales": [{"id": x.id, "categoria": x.categoria, "origen": x.origen, "padre": x.padre} for x in puntuales],
            "preguntas": preguntas_jev(puntuales), "estado": estado}


def texto_mostrar(m: dict[str, Any]) -> str:
    """``mostrar`` legible para quien edita el banco."""
    if m["estado"] is None:
        return (f"{m['id']} ({m['tipo']}) no se juzga ({m['no_se_juzga']}): no necesita preguntas puntuales y JEV "
                "no recibe nada por ella.")
    lineas = [f"{m['id']} ({m['tipo']}): lo que recibirá JEV, en UNA sola llamada (sin gastar)."]
    if m["no_se_juzga"]:
        lineas.append(f"  Ojo: esta pregunta no se juzga ({m['no_se_juzga']}).")
    e = m["estado"]
    lineas += ["", f"Pregunta de la persona: {e['pregunta']}", f"Respuesta esperada (resuelta): {e['respuesta_esperada']}"]
    if e.get("valores_esperados"):
        lineas.append(f"Valores esperados: {', '.join(e['valores_esperados'])}")
    negativa = e['espera_negativa']
    lineas.append(f"Espera negativa: {'sí' if negativa is True else 'no' if negativa is False else negativa}")
    lineas.append(f"Generales que aplican: {', '.join(m['generales']) or 'ninguna'}")
    for nombre, motivo in m["generales_omitidas"].items():
        lineas.append(f"  omitida {nombre}: {motivo}")
    lineas += ["", "Cada instrucción es: el preámbulo, la línea de aislamiento y «Pregunta: …».",
               f"  Preámbulo: {PREAMBULO}", f"  Aislamiento: {AISLAMIENTO}", "",
               f"{len(m['puntuales'])} preguntas puntuales («sí» = bueno):"]
    for x in m["puntuales"]:
        datos = m["preguntas"][x["id"]]
        pregunta = datos["instructions"].rsplit("Pregunta: ", 1)[1]
        marca = f"{x['categoria']}, {'general' if x['origen'] == ORIGEN_GENERAL else x['origen']}"
        if x["padre"]:
            marca += f", alternativa de {x['padre']}: basta que cumpla una"
        lineas += [f"  {x['id']} [{marca}]", f"    Pregunta: {pregunta}",
                   f"    Sí: {datos['criteria']['true']}", f"    No: {datos['criteria']['false']}"]
    lineas += ["", "Veredicto: incorrecta si falla una de contenido, unidades o alcance (o la herramienta); parcial "
               "si solo falla claridad o pasa del largo máximo; correcta si no. Generales: evaluacion/rubrica.py."]
    return "\n".join(lineas)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluacion.revisar_banco", description=AYUDA,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--banco", type=Path, default=CARPETA_BANCO, help="YAML o carpeta del banco (evaluacion/banco)")
    parser.add_argument("--copia", type=Path, help=f"copia de la API (por defecto {_ruta(COPIA_POR_DEFECTO)}, si existe)")
    parser.add_argument("--estricto", action="store_true",
                        help="una pregunta que se juzga sin preguntas puntuales es un error (código 1)")
    parser.add_argument("--mostrar", metavar="ID", help="imprime lo que recibirá JEV por esa pregunta")
    parser.add_argument("--json", action="store_true", help="con --mostrar: la salida en JSON")
    a = parser.parse_args(argv)
    if a.json and not a.mostrar:
        parser.error("--json va con --mostrar <id>")
    try:
        try:
            banco = cargar_banco(a.banco)
        except ErrorBanco as exc:
            print(f"El banco {a.banco} tiene errores de formato:\n- " + "\n- ".join(exc.errores), file=sys.stderr)
            return 1
        except OSError as exc:
            raise ErrorRevision(f"no se pudo leer el banco {a.banco}: {motivo_error_so(exc)}") from None
        ruta_copia = a.copia or (COPIA_POR_DEFECTO if COPIA_POR_DEFECTO.is_file() else None)
        try:
            copia = cargar_copia(ruta_copia) if ruta_copia else None
        except ErrorCopia as exc:
            raise ErrorRevision(str(exc)) from None
        if a.mostrar:
            m = mostrar(banco, copia, a.mostrar)
            print(json.dumps(m, ensure_ascii=False, indent=2) if a.json else texto_mostrar(m))
            return 0
        texto, codigo = informe_revision(revisar(banco, copia), a.banco, copia, a.estricto)
        print(texto)
        return codigo
    except ErrorRevision as exc:
        print(f"No se pudo revisar: {exc}.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
