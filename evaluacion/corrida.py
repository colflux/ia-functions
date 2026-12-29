"""Selección de preguntas para una corrida, chequeos de cada respuesta y métricas.

El formato del resultado está en ``evaluacion/esquema.py`` (único para ejecutor y juez).
"""

from __future__ import annotations

import math
import os
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from evaluacion.banco import PIEZAS, PREFIJO_ANEXO, Banco, Pregunta
from evaluacion.chequeos import (
    detectar_negativa, es_rechazo_falso, es_saturado, fuentes_correctas, herramientas_correctas,
    negativa_correcta, valores_encontrados, valores_prohibidos_encontrados,
)
from evaluacion.esquema import METRICAS, ResultadoPregunta, clases_llamadas, sumar_libro

VAR_ANEXOS = "EVALUACION_ANEXOS"
ANEXOS_POR_DEFECTO = Path(__file__).parent / "anexos"

# Preguntas que citan la entrevista de ejemplo: se reportan aparte, fuera de la precisión global.
PROVISIONALES_FIJAS = frozenset({"B36", "M08"})


def resolver_anexos(valor: str | None = None) -> dict[str, Path] | Path:
    """Interpreta EVALUACION_ANEXOS: carpeta, o mapa ``id=ruta`` separado por comas."""
    valor = os.environ.get(VAR_ANEXOS, "") if valor is None else valor
    valor = valor.strip()
    if not valor:
        return ANEXOS_POR_DEFECTO
    if "=" not in valor:
        return Path(valor)
    mapa: dict[str, Path] = {}
    for par in valor.split(","):
        if "=" in par:
            clave, ruta = par.split("=", 1)
            if clave.strip() and ruta.strip():
                mapa[clave.strip()] = Path(ruta.strip())
    return mapa


def ruta_anexo(archivo: str, anexos: dict[str, Path] | Path | None = None) -> Path | None:
    """Ruta local del anexo, o None si no está."""
    anexos = resolver_anexos() if anexos is None else anexos
    if isinstance(anexos, dict):
        ruta = anexos.get(archivo) or anexos.get(Path(archivo).stem)
        return Path(ruta) if ruta and Path(ruta).is_file() else None
    nombre = Path(archivo).name  # nunca sale de la carpeta de anexos
    if nombre != archivo or not (anexos / nombre).is_file():
        return None
    return anexos / nombre


def anexo_disponible(archivo: str, anexos: dict[str, Path] | Path | None = None) -> bool:
    return ruta_anexo(archivo, anexos) is not None


def es_provisional(pregunta: Pregunta) -> bool:
    return pregunta.provisional or pregunta.id in PROVISIONALES_FIJAS


# Las preguntas de grupos de Telegram nunca se corren en la línea base: no escriben en
# grupos_observacion ni observaciones_grupo; se prueban a mano.
MOTIVO_MANUAL = "prueba manual: requiere un grupo de Telegram real (telegram_grupo)"


@dataclass
class Seleccion:
    ejecutar: list[Pregunta] = field(default_factory=list)
    pendientes: list[str] = field(default_factory=list)
    excluidas_por_sesion: list[str] = field(default_factory=list)
    omitidas_por_pieza: dict[str, list[str]] = field(default_factory=dict)
    # Motivo de cada omitida (pieza que falta, «confirmo»...)
    motivos: dict[str, str] = field(default_factory=dict)
    # Errores del banco: preguntas que no se pudieron preparar por un defecto del banco (una
    # referencia a la copia que no resuelve, un marcador sin valor). No son falta de insumo.
    errores_banco: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def pruebas_manuales(self) -> list[str]:
        return list(self.omitidas_por_pieza.get("telegram_grupo", []))

    def omitir(self, pregunta: Pregunta, pieza: str, motivo: str) -> None:
        if pregunta in self.ejecutar:
            self.ejecutar.remove(pregunta)
        self.omitidas_por_pieza.setdefault(pieza, []).append(pregunta.id)
        self.motivos[pregunta.id] = motivo

    def error_banco(self, pregunta: Pregunta, pieza: str, motivo: str) -> None:
        """La pregunta no corre por un defecto del banco (va a ``errores_banco``, no a falta de insumo)."""
        if pregunta in self.ejecutar:
            self.ejecutar.remove(pregunta)
        self.errores_banco[pregunta.id] = {"pieza": pieza, "motivo": motivo}


def seleccionar(banco: Banco, *, excluir_sesiones: Iterable[str] = (),
                piezas_disponibles: Iterable[str] | None = None,
                anexos: dict[str, Path] | Path | None = None,
                sesiones_disponibles: Iterable[str] | None = None) -> Seleccion:
    """Decide qué preguntas se ejecutan.

    - Las de texto nulo son pendientes y no se ejecutan.
    - ``excluir_sesiones``: p. ej. ``{"reportador"}`` deja fuera esas sesiones.
    - ``sesiones_disponibles``: si se indica, toda sesión que no esté se excluye.
    - ``piezas_disponibles``: piezas del entorno (wiki, diccionario, ...); ``None`` supone
      que todas lo están. Los anexos se comprueban en disco. Una pregunta con una pieza
      ausente se omite y se anota bajo cada pieza que le falta.
    """
    excluir = set(excluir_sesiones)
    sesiones = None if sesiones_disponibles is None else set(sesiones_disponibles)
    disponibles = set(PIEZAS) if piezas_disponibles is None else set(piezas_disponibles)
    sel = Seleccion()
    omitidas: dict[str, list[str]] = defaultdict(list)
    for p in banco.preguntas:
        if p.pendiente:
            sel.pendientes.append(p.id)
            continue
        if p.sesion is not None and (p.sesion in excluir or (sesiones is not None and p.sesion not in sesiones)):
            sel.excluidas_por_sesion.append(p.id)
            sel.motivos[p.id] = f"sesión «{p.sesion}» no disponible en esta corrida"
            continue
        faltan = [
            r for r in p.requiere
            if not (anexo_disponible(r[len(PREFIJO_ANEXO):], anexos) if r.startswith(PREFIJO_ANEXO)
                    else r in disponibles)
        ]
        if faltan:
            for r in faltan:
                omitidas[r].append(p.id)
            sel.motivos[p.id] = ", ".join(MOTIVO_MANUAL if r == "telegram_grupo" else f"falta {r}" for r in faltan)
            continue
        sel.ejecutar.append(p)
    sel.omitidas_por_pieza = dict(omitidas)
    return sel


def evaluar_respuesta(pregunta: Pregunta, respuesta: str, herramientas_usadas: list[str] | None = None, *,
                      fuentes: list[str] | None = None, valores: list | None = None,
                      url_wiki: str = "", pedidas: list[str] | None = None) -> ResultadoPregunta:
    """Chequeos automáticos de una respuesta. ``valores`` son los esperados ya calculados
    (si no, los del banco). ``pedidas``: las herramientas que pidió el modelo. Un SATURADO no se califica: enrutamiento_ok queda en None."""
    usadas = list(herramientas_usadas or [])
    negativa = detectar_negativa(respuesta)
    saturado = es_saturado(respuesta)
    encontrados = valores_encontrados(pregunta, respuesta, valores)
    r = ResultadoPregunta(
        id=pregunta.id, tipo=pregunta.tipo, respuesta=respuesta, herramientas_usadas=usadas,
        herramientas_pedidas=None if pedidas is None else list(pedidas),
        saturado=saturado, negativa_por_patron=negativa, revisar_a_mano=negativa,
        rechazo_falso=es_rechazo_falso(pregunta, respuesta),
        herramientas_ok=herramientas_correctas(pregunta, usadas, pedidas=pedidas),
        valores=encontrados, provisional=es_provisional(pregunta), fuentes=list(fuentes or []),
        falta_insumo=pregunta.falta_insumo,
    )
    if not saturado:
        r.negativa_ok = negativa_correcta(pregunta, respuesta)
        r.valores_ok = all(encontrados.values()) if encontrados else None
        if pregunta.valores_prohibidos:
            r.prohibidos = valores_prohibidos_encontrados(pregunta, respuesta)
            r.valores_ok = r.valores_ok is not False and not r.prohibidos
        r.fuentes_ok = fuentes_correctas(pregunta, r.fuentes, url_wiki) if fuentes is not None else None
    marcar_saturado(r, saturado)
    return r


def marcar_saturado(r: ResultadoPregunta, saturado: bool) -> None:
    """Fija ``saturado`` y recalcula ``enrutamiento_ok`` (None si está saturada o con error;
    False si es una respuesta fallida del bot)."""
    r.saturado = saturado
    if saturado:
        r.rechazo_falso = False
        r.negativa_ok = r.valores_ok = r.fuentes_ok = None
        r.herramientas_ok = None
    chequeos = [c for c in (r.herramientas_ok, r.negativa_ok, r.valores_ok, r.fuentes_ok) if c is not None]
    r.enrutamiento_ok = None if (saturado or r.error or not chequeos) else all(chequeos)
    if r.fallo_bot and not saturado and not r.error:
        r.enrutamiento_ok = False


def marcar_fallo_bot(r: ResultadoPregunta, causa: str) -> None:
    """Respuesta fallida por culpa de la petición del bot (HTTP 400, 413, 422, o sin respuesta a
    tiempo por segunda vez; también en un turno previo, «turno previo: …»): no es
    SATURADO, entra en el denominador y cuenta como incorrecta. Los chequeos de contenido no
    aplican (no hubo respuesta que revisar)."""
    r.fallo_bot = causa
    r.causa_saturado = None
    r.rechazo_falso = False
    r.negativa_ok = r.valores_ok = r.fuentes_ok = None
    r.herramientas_ok = None
    marcar_saturado(r, False)


def marcar_falla_tecnica(r: ResultadoPregunta, causa: str) -> None:
    """Falla técnica (``error``): la pregunta no se pudo atender por infraestructura ajena al bot
    (p. ej. una herramienta MCP falló por transporte). Queda fuera de la precisión, el juez la marca
    ERROR_CORRIDA y se repite con --repetir-saturadas. No es falla del bot ni pide revisión a mano:
    lo que haya respondido no dice nada del bot."""
    r.error = causa
    r.fallo_bot = None
    r.rechazo_falso = r.revisar_a_mano = False
    r.negativa_ok = r.valores_ok = r.fuentes_ok = None
    r.herramientas_ok = None
    marcar_saturado(r, r.saturado)


def _percentil(valores: list[float], q: float) -> float | None:
    if not valores:
        return None
    orden = sorted(valores)
    k = (len(orden) - 1) * q
    abajo, arriba = math.floor(k), math.ceil(k)
    if abajo == arriba:
        return round(orden[int(k)], 3)
    return round(orden[abajo] + (orden[arriba] - orden[abajo]) * (k - abajo), 3)


def metricas(resultados: list[dict[str, Any]]) -> dict[str, Any]:
    """Métricas de un grupo de resultados (dicts de ResultadoPregunta)."""
    validos = [r for r in resultados if not r.get("error")]
    calificables = [r for r in validos if not r.get("saturado") and r.get("enrutamiento_ok") is not None]
    aciertos = sum(1 for r in calificables if r["enrutamiento_ok"])
    base_rechazo = [r for r in validos if r.get("tipo") != "fuera_de_alcance" and not r.get("saturado")]
    falsos = sum(1 for r in base_rechazo if r.get("rechazo_falso"))
    latencias = [r.get("latencia_s") or 0.0 for r in validos if not r.get("saturado")]
    m = {
        "preguntas": len(resultados),
        "con_chequeo": len(calificables),
        "enrutamiento_ok": aciertos,
        "precision_enrutamiento": round(aciertos / len(calificables), 4) if calificables else None,
        "saturadas": sum(1 for r in resultados if r.get("saturado")),
        "errores": sum(1 for r in resultados if r.get("error")),
        "fallos_bot": sum(1 for r in resultados if r.get("fallo_bot")),
        "rechazos_falsos": falsos,
        "base_rechazo": len(base_rechazo),
        "tasa_rechazo_falso": round(falsos / len(base_rechazo), 4) if base_rechazo else None,
        "negativas_a_revisar": sum(1 for r in resultados if r.get("revisar_a_mano")),
        "respuestas_fijas": sum(1 for r in resultados if r.get("respuesta_fija")),
        "llamadas_llm": sum(r.get("llamadas_llm") or 0 for r in resultados),
        "tokens_entrada": sum(r.get("tokens_entrada") or 0 for r in resultados),
        "tokens_salida": sum(r.get("tokens_salida") or 0 for r in resultados),
        "tokens_total": sum(r.get("tokens_total") or 0 for r in resultados),
        "latencia_p50_s": _percentil(latencias, 0.5),
        "latencia_p95_s": _percentil(latencias, 0.95),
    }
    assert set(m) == set(METRICAS)
    return m


def lista_falta_insumo(banco: Banco, seleccion: Seleccion, filas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Preguntas con falta de insumo, en el orden del banco: ``{"id", "motivo", "corrio"}``.

    - ``corrio: false``: el ejecutor la omitió por una pieza que falta (``omitidas_por_pieza``:
      «confirmo», grupo de Telegram, anexo ausente, copia de la API...), con su motivo de
      ``motivos_omision``.
    - ``corrio: true``: el banco la marca con ``falta_insumo: <motivo>``; corrió (se ve qué hace
      el bot) pero no se juzga ni entra en la precisión.
    No incluye pendientes (texto nulo) ni las excluidas por sesión."""
    omitidas = {i for ids in seleccion.omitidas_por_pieza.values() for i in ids}
    corridas = {r["id"]: r for r in filas}
    lista: list[dict[str, Any]] = []
    for p in banco.preguntas:
        if p.id in omitidas:
            motivo = seleccion.motivos.get(p.id) or "falta una pieza para correrla"
            if p.falta_insumo:
                motivo = f"{motivo}; {p.falta_insumo}"
            lista.append({"id": p.id, "motivo": motivo, "corrio": False})
        elif p.id in corridas and corridas[p.id].get("falta_insumo"):
            lista.append({"id": p.id, "motivo": corridas[p.id]["falta_insumo"], "corrio": True})
    return lista


def totales_bot(filas: list[dict[str, Any]], libro: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Consumo total del bot en la corrida: todas las preguntas que corrieron (provisionales y
    con falta de insumo incluidas) y los turnos previos de las conversaciones, que se pagan
    aunque no se midan. ``llamadas_llm`` se separa en ``llamadas_cobradas``, ``llamadas_rechazadas``
    y ``llamadas_consumo_desconocido`` (``esquema.clases_llamadas``); los tokens son de las
    cobradas (sin costo: lo calcula el informe con los precios). ``consumo_perdido``: ids de las
    preguntas con alguna llamada cuyo consumo no se conoce.

    ``pagado`` (si hay libro): lo sumado desde ``consumo_bot.jsonl``, que además incluye las
    llamadas de preguntas interrumpidas, reintentadas o descartadas con --repetir-saturadas
    (SATURADO y fallas técnicas).
    Es la cifra que se contrasta con el panel del proveedor."""
    m = metricas(filas)
    previas = {
        "llamadas_llm": sum(r.get("llamadas_llm_previas") or 0 for r in filas),
        "tokens_entrada": sum(r.get("tokens_entrada_previos") or 0 for r in filas),
        "tokens_salida": sum(r.get("tokens_salida_previos") or 0 for r in filas),
    }
    entrada = m["tokens_entrada"] + previas["tokens_entrada"]
    salida = m["tokens_salida"] + previas["tokens_salida"]
    return {
        "preguntas": len(filas),
        "llamadas_llm": m["llamadas_llm"] + previas["llamadas_llm"],
        # Las mismas llamadas por clase, como en ``pagado``: las rechazadas sin cobro (p. ej. un
        # HTTP 400) y las de consumo desconocido no son cobradas.
        **clases_llamadas(filas),
        "tokens_entrada": entrada,
        "tokens_salida": salida,
        "tokens_total": entrada + salida,
        "consumo_perdido": [r["id"] for r in filas if r.get("consumo_perdido")],
        "turnos_previos": previas,
        "pagado": sumar_libro(libro) if libro is not None else None,
    }


def lista_errores_banco(banco: Banco, seleccion: Seleccion) -> list[dict[str, str]]:
    """Errores del banco en el orden del banco: ``{"id", "pieza", "motivo"}``."""
    return [{"id": p.id, **seleccion.errores_banco[p.id]} for p in banco.preguntas if p.id in seleccion.errores_banco]


def resumen_corrida(banco: Banco, seleccion: Seleccion, resultados: list[ResultadoPregunta | dict],
                    libro: list[dict[str, Any]] | None = None, **extra: Any) -> dict:
    """Resultado de una corrida (serializable a JSON). Las provisionales (B36, M08 y las
    marcadas ``provisional``) y las que el banco marca con ``falta_insumo`` quedan fuera de la
    precisión global y por categoría; ``totales_bot`` suma el consumo de todo lo que corrió."""
    filas = [asdict(r) if isinstance(r, ResultadoPregunta) else dict(r) for r in resultados]
    provisionales = [r for r in filas if r.get("provisional")]
    medibles = [r for r in filas if not r.get("provisional") and not r.get("falta_insumo")]
    elegibles = [r for r in medibles if r["tipo"] != "fuera_de_alcance" and not r.get("saturado")
                 and not r.get("error")]
    falsos = [r["id"] for r in elegibles if r.get("rechazo_falso")]
    por_tipo: dict[str, list[dict]] = defaultdict(list)
    for r in medibles:
        por_tipo[r["tipo"]].append(r)
    return {
        **extra,
        "total_banco": len(banco.preguntas),
        "ejecutadas": len(filas),
        "pendientes": list(seleccion.pendientes),
        "excluidas_por_sesion": list(seleccion.excluidas_por_sesion),
        "omitidas_por_pieza": {k: list(v) for k, v in seleccion.omitidas_por_pieza.items()},
        "motivos_omision": dict(seleccion.motivos),
        "falta_insumo": lista_falta_insumo(banco, seleccion, filas),
        "errores_banco": lista_errores_banco(banco, seleccion),
        "saturados": [r["id"] for r in filas if r.get("saturado")],
        "causas_saturado": {r["id"]: r.get("causa_saturado") for r in filas if r.get("saturado")},
        "fallos_bot": {r["id"]: r["fallo_bot"] for r in filas if r.get("fallo_bot")},
        "errores": {r["id"]: r["error"] for r in filas if r.get("error")},
        "rechazo_falso": {
            "ids": falsos,
            "cuenta": len(falsos),
            # ejecutadas no provisionales, sin falta de insumo, que no son fuera_de_alcance, SATURADO ni error
            "base": len(elegibles),
            "tasa": (len(falsos) / len(elegibles)) if elegibles else None,
        },
        "negativas_por_patron_a_revisar": [r["id"] for r in filas if r.get("revisar_a_mano")],
        "global": metricas(medibles),
        "por_categoria": {tipo: metricas(rs) for tipo, rs in sorted(por_tipo.items())},
        "provisionales": {"ids": [r["id"] for r in provisionales], "metricas": metricas(provisionales)},
        "totales_bot": totales_bot(filas, libro),
        "resultados": filas,
    }
