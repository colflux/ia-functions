"""Compara las mediciones con el límite de la expresión de campo preguntada, sin decir más de lo que muestran.

A «el humedal está hirviendo, ¿es cierto según los datos?» contestaba «sí, los datos lo confirman» porque el valor más
alto de una vereda pasaba el límite. Unos valores altos no describen todo el lugar. Si la regla es solo de noche o de
día, se compara con las mediciones de esa hora, y si no la traen, se dice. También en qué días se pasó. El código hace la comparación, unidad por unidad, y se la entrega al
modelo con el resultado; si aun así lo da por confirmado, quita esa afirmación y pone la conclusión.

Con un solo sitio no hace falta: a «¿qué tanto CO2 sale del sitio 105?», que sus valores pasan el límite es el dato. Y
nunca quita una cifra: de «el máximo fue 8,99, lo que confirma una emisión alta» queda «el máximo fue 8,99».

Si juzga el lugar por el límite sin haber consultado las mediciones, se le pide que lo haga: con solo la última, que era
baja, decía que el olor «no se esperaría» en un sitio que ha pasado el límite varias veces."""
import re
from typing import Any

from app.domain.services.piezas.diccionario_previo import EL_MISMO, HERRAMIENTA_DICCIONARIO, dice_la_expresion
from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.frases import quitar_frases
from app.domain.services.piezas.turno import PasoSalida, Turno
from app.domain.services.reglas_diccionario import unidad_normalizada

HERRAMIENTA_MEDICIONES = "consultar_mediciones"
NO_LO_CONFIRMES = "No respondas «sí» ni digas que los datos lo confirman o lo demuestran."
CUENTA_LAS_FECHAS = "Cuenta todas las mediciones y no solo las que se muestran: dilo así, con esas fechas."
_REGLA = re.compile(r"Regla cuantitativa:\s*(.+?)(?:\.\s+Interpretación:|$)", re.DOTALL)
# Solo «desde este valor». Las de un rango o de un máximo no se resuelven con el valor más alto.
_LIMITE = re.compile(r"Flujo de (CO2|CH4) ≥ (-?[\d.]+) µmol/m²/s \(≥ (-?[\d.]+) (nmol/m²/s|g/m²/h)\)")
INDICACION = """\
(Nota del chat, no de la persona: comparas el lugar con el límite del diccionario sin haber consultado sus mediciones, y un \
solo valor no alcanza. Llama ahora a consultar_mediciones con {gas} y ese lugar, y responde de nuevo la pregunta completa: lo que \
significa la expresión y si ese límite se ha pasado allí y en qué fechas. No menciones esta nota.)"""
# «con 0,0039 no se esperaría ese olor», «está por debajo del límite»
_JUZGA = re.compile(r"\bno se esper\w+|\b(?:no )?(?:llega|alcanza|supera|cumple)\w*\b[^.\n]{0,40}\b(?:limite|umbral|regla|nivel)\b"
                    r"|\bpor (?:debajo|encima)\b")
_MAX_FECHAS = 3
_LUZ = re.compile(r"Condición de luz = (Noche|Día)")
_SI = re.compile(r"^\s*s[ií]\s*[,.:;]\s*(?:es cierto\s*[,.:;]\s*)?", re.IGNORECASE)
_CONFIRMA = re.compile(r"\b(?:confirma|demuestra|comprueba|corrobora|respalda|evidencia)\w*\b|\bes cierto\b"
                       r"|\bconsistentes? con\b", re.IGNORECASE)
# «…, lo que confirma una emisión alta.», después de una cifra: se quita solo esa parte.
_CONFIRMA_AL_FINAL = re.compile(r"(\d[^.?!\n]*(?:[.,]\d[^.?!\n]*)*?),\s(?:(?:lo que|lo cual|que)\s)?"
                                r"(?:confirma|demuestra|comprueba|corrobora|respalda|evidencia)\w*\b[^.?!\n]*\.", re.IGNORECASE)
_CIFRA = re.compile(r"\d[\d.,]*\s*(?:[µu]?mol|nmol|mg|g\b|°|%|m\b|cm)")
_NIEGA = re.compile(r"\b(?:no|ni|tampoco|sin)\b", re.IGNORECASE)
_YA_ACOTA = re.compile(r"\b(?:no|ni)\b[^.\n]*\b(?:todo|general)\b|\b(?:solo )?algunas mediciones\b|\bpuntual(?:es)?\b")
_ACLARA_LA_LUZ = re.compile(r"\b(?:no|ni|siempre que|solo si|falta)\b[^.\n]*\b(?:noche|dia|luz|nocturn\w+|diurn\w+)\b")


class SinConfirmarDeMas(PasoSalida):
    pide_consultar = True

    def pedir_de_nuevo(self, turno: Turno, respuesta: str) -> str | None:
        if HERRAMIENTA_MEDICIONES in turno.herramientas_usadas \
                or HERRAMIENTA_MEDICIONES not in {t.name for t in turno.disponibles}:
            return None
        gases = {gas for _, regla in _preguntadas(turno) for gas, *_ in _LIMITE.findall(regla)}
        return INDICACION.format(gas=" y ".join(sorted(gases))) if gases and _JUZGA.search(plano(respuesta)) else None

    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        if nombre != HERRAMIENTA_MEDICIONES or not resultado.get("mayor_por_unidad"):
            return
        gas = str(resultado.get("gas") or argumentos.get("gas") or "CO2").upper()
        for termino, regla in _preguntadas(turno):
            un_sitio = _es_un_sitio(argumentos, resultado)
            comparada = _comparar(termino, regla, gas, resultado["mayor_por_unidad"], un_sitio,
                                  resultado.get("por_dia") or [])
            if comparada:
                if un_sitio and not comparada[1]:  # sus fechas son el dato: se le entregan, sin corregir lo que diga
                    resultado["comparacion_con_el_diccionario"] = f"{comparada[0]} {CUENTA_LAS_FECHAS}"
                    return
                turno.comparacion = comparada
                resultado["comparacion_con_el_diccionario"] = f"{comparada[0]} {NO_LO_CONFIRMES}"
                return

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        if not turno.comparacion:
            return respuesta
        conclusion, depende_de_la_luz = turno.comparacion
        sin_si = _SI.sub("", respuesta)
        limpia = quitar_frases(_CONFIRMA_AL_FINAL.sub(r"\1.", sin_si), lambda f: bool(
            _CONFIRMA.search(f) and not _NIEGA.search(f) and not _CIFRA.search(f)))
        if limpia == respuesta and not (depende_de_la_luz and not _ACLARA_LA_LUZ.search(plano(respuesta))):
            return respuesta
        limpia = limpia[:1].upper() + limpia[1:]
        if limpia and (_ACLARA_LA_LUZ if depende_de_la_luz else _YA_ACOTA).search(plano(limpia)):
            return limpia  # quitada la afirmación, lo demás ya lo explica
        return f"{limpia}\n\n{conclusion}".strip()


def _preguntadas(turno: Turno) -> list[tuple[str, str]]:
    """(término, regla) de las expresiones que nombró la persona, no de las solo parecidas."""
    return [(re.sub(r"^diccionario-\d+\s*", "", str(f.get("source") or f.get("termino") or "")).split("/")[0].strip("“”\" "), regla[1])
            for m in turno.mensajes if m.role == "tool" and m.tool_name == HERRAMIENTA_DICCIONARIO
            for f in (m.tool_result or {}).get("resultados") or []
            # Las que buscó el modelo vienen sin marcar.
            if f.get("coincidencia") == EL_MISMO or ("coincidencia" not in f and dice_la_expresion(f, turno.texto))
            if (regla := _REGLA.search(str(f.get("content") or "")))]


def _es_un_sitio(argumentos: dict[str, Any], resultado: dict[str, Any]) -> bool:
    """«428,429» es un lugar entero, y «guatavita» en `sitio`, un municipio: la herramienta los consulta completos."""
    sitio = str(argumentos.get("sitio") or "").strip()
    return bool(sitio) and "," not in sitio and len(resultado.get("sitios") or []) <= 1


def _comparar(termino: str, regla: str, gas: str, mayores: dict[str, dict],
              un_sitio: bool = False, por_dia: list[dict] | tuple = ()) -> tuple[str, bool] | None:
    """(la conclusión para la persona, si depende de una hora que los datos no traen); None si no se puede comparar."""
    limites: dict[str, float] = {}
    for de_gas, umol, otro, otra_unidad in _LIMITE.findall(regla):
        if de_gas == gas:  # «fuerte» y «muy fuerte»: el primer límite es el que dice si se cumple
            for unidad, valor in (("µmol/m²/s", float(umol)), (otra_unidad, float(otro))):
                limites[unidad] = min(valor, limites.get(unidad, valor))
    comparados = [m["valor"] >= limites[u] for unidad, m in mayores.items()
                  if (u := unidad_normalizada(unidad)) in limites and m.get("valor") is not None]
    if not comparados:
        return None
    if not any(comparados):
        return f"Ninguna de esas mediciones llega al límite del diccionario para «{termino}».", False
    luz = _LUZ.search(regla)
    if luz:
        cuando = "de noche" if luz[1] == "Noche" else "de día"
        de_esa_hora = [d for d in por_dia if d["luz"] == luz[1].lower()]
        if fechas := _dias_que_pasan(de_esa_hora, limites):
            return _en_fechas(termino, *fechas, cuando), False
        return (f"Hay valores por encima del límite del diccionario para «{termino}», pero esa regla es solo para "
                f"mediciones {cuando} y estos datos no dicen cuáles lo son: no alcanzan para confirmarlo."), True
    if fechas := _dias_que_pasan(por_dia, limites):
        return _en_fechas(termino, *fechas), False
    if un_sitio:
        return None
    return (f"Hay valores por encima del límite del diccionario para «{termino}», pero son algunas mediciones: no quiere "
            "decir que pase en todo el lugar ni en todo momento."), False


def _dias_que_pasan(por_dia: list[dict], limites: dict[str, float]) -> tuple[list[str], int] | None:
    """(los días en que algún valor pasó el límite, los días medidos); None si no hay con qué comparar."""
    medidos = [(d["fecha"], d["mayor"] >= limites[u]) for d in por_dia if (u := unidad_normalizada(d["unidad"])) in limites]
    return (sorted({f for f, pasa in medidos if pasa}), len({f for f, _ in medidos})) if medidos else None


def _en_fechas(termino: str, pasan: list[str], medidos: int, cuando: str = "") -> str:
    hora = f"las mediciones {cuando}, que son las que mira esa regla" if cuando else "las mediciones"
    if not pasan:
        return f"En {hora}, ningún valor llega al límite del diccionario para «{termino}»."
    ultimas = ", ".join(pasan[-_MAX_FECHAS:])
    dias = f"{len(pasan)} de los {medidos} días medidos" if medidos > 1 else "el único día medido"
    return (f"En {hora}, algún valor pasó el límite del diccionario para «{termino}» en {dias} "
            f"({'los más recientes: ' if len(pasan) > _MAX_FECHAS else ''}{ultimas}). No quiere decir que "
            "pase en todo el lugar ni en todo momento.")
