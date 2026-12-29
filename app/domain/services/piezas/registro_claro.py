"""Cuando falta algo para registrar una medición, la respuesta empieza diciendo eso y lo que ya se entendió.

El modelo preguntaba «¿Podrías indicarme la condición de luz?» sin decir para qué, y la persona no sabía si se había
entendido el resto. Lo entendido sale de registrar_medicion, nunca del modelo. Si el nombre es de varios sitios, cuál es
lo pregunta el código: el modelo lo omitía, o lo pedía sin dar opciones."""
import re
from datetime import date
from typing import Any

from app.domain.arquitectura.catalogo import HERRAMIENTA_DE_CARGA
from app.domain.services.piezas.dictado import es_dictado_evidente, plano
from app.domain.services.piezas.fecha_de_hoy import en_palabras
from app.domain.services.piezas.frases import quitar_frases
from app.domain.services.piezas.sin_nombres_internos import en_palabras as sin_codigos
from app.domain.services.piezas.turno import PasoSalida, Turno
from app.domain.services.reglas_diccionario import unidad_normalizada

APERTURA = "Para registrar tu medición me falta lo siguiente:"
# Con tildes: «para que la registre» no es «ya la registré».
_REGISTRADA = re.compile(r"\b(?:registré|guardé|anoté)\b|\b(?:qued[oó]|ha sido|fue) (?:registrad|guardad|anotad)[oa]\b"
                         r"|^\W*(?:registrad|guardad|anotad)[oa]\b", re.IGNORECASE)
_MAX_OPCIONES = 4
_LUZ = {"dia": "de día", "noche": "de noche"}


class RegistroClaro(PasoSalida):
    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        if nombre == HERRAMIENTA_DE_CARGA:  # vale la última vez que se llamó
            turno.registro_incompleto = resultado if resultado.get("completa") is False else None

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        incompleto = turno.registro_incompleto
        # Sin la herramienta solo se sabe que falta algo si lo pregunta y el mensaje es claramente un dictado.
        sin_herramienta = (turno.con_sesion and HERRAMIENTA_DE_CARGA not in turno.herramientas_usadas
                           and es_dictado_evidente(turno.texto) and "?" in respuesta)
        if turno.propuesta or not (incompleto or sin_herramienta):
            return respuesta
        # Mientras falte algo no hay nada guardado, aunque el modelo lo dé por hecho («Anotado: registré 3,2…»).
        antes, apertura, resto = quitar_frases(respuesta, _da_por_registrada).partition(APERTURA)
        cual = _preguntar_sitio((incompleto or {}).get("opciones_de_sitio") or [], respuesta)
        if cual:
            antes, resto = (quitar_frases(t, _pregunta_el_sitio) for t in (antes, resto))
        partes = [APERTURA, cual, resto, antes]
        if "entendi" not in plano(respuesta):
            partes.append(_entendido((incompleto or {}).get("recibido") or {}))
        salida = "\n\n".join(p.strip() for p in partes if p.strip())
        return _con_lo_dicho(salida, ((incompleto or {}).get("recibido") or {}).get("valor"), turno.unidad_a_medias)


def _con_lo_dicho(texto: str, valor: float | None, unidad: str | None) -> str:
    """Le devuelve al valor lo que la persona dijo de su unidad: «25» era «25 nmol», aunque falte el área y el tiempo.
    Solo en lo que ya se entendió, y sin tocar un 25 que sea del día, del sitio o de otra cifra."""
    antes, entendi, resto = texto.partition("Hasta ahora entendí")
    if valor is None or not unidad or not entendi:
        return texto
    numero = re.escape(f"{valor:g}").replace(r"\.", "[.,]")
    suelto = re.compile(rf"(?<![\w.,/-])(?<!sitio )(?<!número )(?<!id )(?<!el ){numero}"
                        r"(?![\w/:-]|[.,]\d|\s*(?:[nuµμ]mol|g/|de (?!CO|CH|N2|di[óo]x|met|[óo]xido)))", re.IGNORECASE)
    return antes + entendi + suelto.sub(lambda m: f"{m[0]} {unidad}", resto, count=1)


def _preguntar_sitio(opciones: list[str], respuesta: str) -> str:
    """«¿En cuál sitio fue? Por ejemplo: lagunaseca 10, PNN Chingaza (número 430)…»; vacío si no hay que elegir
    o si el modelo ya dio opciones con su número."""
    numeros = {m[1] for o in opciones if (m := re.search(r"\(id (\d+)", o))}
    if not opciones or numeros & set(re.findall(r"\d+", respuesta)):
        return ""
    dichas = "; ".join(sin_codigos(o) for o in opciones[:_MAX_OPCIONES])
    if len(opciones) <= _MAX_OPCIONES:
        return f"¿En cuál sitio fue: {dichas}?"
    return f"¿En cuál sitio fue? Hay {len(opciones)} con ese nombre, por ejemplo: {dichas}. Dime el número del tuyo."


def _pregunta_el_sitio(frase: str) -> bool:
    return "?" in frase and bool(re.search(r"\b(?:sitios?|cu[aá]l(?:es)?)\b", frase, re.IGNORECASE)) \
        and not re.search(r"\b(?:unidad|fecha|d[ií]a|noche|gas|valor)\b", frase, re.IGNORECASE)


def _da_por_registrada(frase: str) -> bool:
    return "?" not in frase and bool(_REGISTRADA.search(frase))


def _entendido(recibido: dict[str, Any]) -> str:
    """«Hasta ahora entendí: 25 de CH4, el 27 de diciembre…»; vacío si no se entendió nada."""
    partes = []
    if "valor" in recibido:
        unidad = unidad_normalizada(recibido.get("unidad"))
        partes.append(f"{recibido['valor']:g}{' ' + unidad if unidad else ''}")
    if "gas" in recibido:
        partes.append(f"{partes.pop()} de {recibido['gas']}" if partes else recibido["gas"])
    if "sitio" in recibido:
        partes.append(f"en {recibido['sitio']}")
    if "fecha" in recibido:
        partes.append(f"el {en_palabras(date.fromisoformat(recibido['fecha']))}")
    if "condicion_luz" in recibido:
        partes.append(_LUZ[recibido["condicion_luz"]])
    return f"Hasta ahora entendí: {', '.join(partes)}. Si algo está mal, dímelo." if partes else ""
