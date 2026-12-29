"""Reconoce, sin modelo, cuando la persona dicta una medición de gases para que se registre.

Solo acepta lo evidente: pide anotar o dice que midió, con un valor y un gas (o su unidad), y no
pregunta, niega, filtra ni pide otra cosa además. Ante la duda responde que no, y la pregunta sigue al clasificador: no
reconocer un dictado cuesta una llamada; confundir una consulta con un dictado la deja en un agente
que no la sabe contestar.
"""
import re
import unicodedata

MAX_CARACTERES = 300  # un mensaje más largo trae algo más que una medición

_ANOTAR = r"(?:registr|anot|apunt|guard|report)"
# Con la tilde todavía puesta: «qué» pregunta, «que» no siempre.
_INTERROGATIVA = re.compile(r"[¿?]|\b(?:qué|cuál|cuáles|cuánt[oa]s?|cómo|dónde|cuándo|quién|quiénes)\b")
_CORTESIA = r"(?:hola|buenas|buenos dias|buenas tardes|por favor|porfa|hoy|ayer|ok|listo|entonces|y|tambien|ahora)"
_PIDE_ANOTAR = re.compile(
    rf"\b{_ANOTAR}(?:a|e|ar)(?:me|nos|(?:me|nos)?l[oa]s?)\b"   # regístralo, anóteme, guardármela
    rf"|^\W*(?:{_CORTESIA}\W+)*{_ANOTAR}[ae]\b"                 # «guarda 3…»; en medio sería «el suelo guarda…»
    rf"|\b(?:quiero|kiero|quisiera|necesito|voy a|puedes?|podrias?)\s+{_ANOTAR}ar\b"
    r"|\b(?:medi|medimos|tome|registre|anote)\b")
# Pregunta, compara, niega o da órdenes sobre otra cosa: ya no es solo un dictado.
_ALGO_MAS = re.compile(
    r"\b(?:no|nunca|pero|di|dime|dig\w*|dice\w*|cuent\w*|muestr\w*|compar\w*|busc\w*|explic\w*|consult\w*"
    r"|signific\w*|promedi\w*|[ck]ual\w*|[ck]uant\w*|[ck]omo|donde|cuando|quien\w*|porque|saber|ver|resum\w*"
    r"|lista\w*|descarg\w*|borr\w*|elimin\w*|olvid\w*|ignor\w*|normal|alt[oa]|baj[oa]|malo|bueno|raro|mucho"
    r"|anterior\w*|antes|document\w*|archiv\w*|protocol\w*|que|ke"
    r"|entre|desde|hasta|ultim[oa]s?|mayor\w*|menor\w*|superior\w*|inferior\w*"    # un rango o un filtro
    r"|mas|menos|sobre|encima|debajo|a partir|super[aeo]\w*|exced\w*)\b|[<>]")
# Un segundo pedido tras el dictado: «…y sube la foto», «…y envíamelo».
_OTRO_PEDIDO = re.compile(
    r"\b(?:(?:sub[eai]|mand[ae]|envi[ae]|adjunt[ae]|anex[ae]|compart[ei]|carg(?:a|ue)|gener[ae]|cre[ae]|exporta"
    r"|grafica|calcula|avisa|revisa|corrige|corrija|actualiza|modifica|cambia)(?:r|n)?(?:me|nos|se)?(?:l[oa]s?)?"
    r"|pasa(?:me|nos|l[oa]s?)(?:l[oa]s?)?|haz(?:me|l[oa]s?)?)\b")
_ANOTA_QUE = re.compile(rf"(\b{_ANOTAR}\w*(?:\s+(?:ahi|alli|aqui|porfa|por favor))?)\s+(?:que|ke)\b")
_GAS = re.compile(r"\b(?:co2|ch4|n2o|metano|dioxido de carbono|gas carbonico|oxido nitroso)\b")
_UNIDAD = re.compile(r"(?:umol|nmol|micromol(?:es)?|nanomol(?:es)?|g(?=\s*/\s*m))(?![a-z])"
                     r"[\s/.*]*(?:m\^?-?2)?[\s/.*]*(?:[sh]\^?(?:-?1)?\b)?")
_VALOR_CON_UNIDAD = re.compile(rf"\d\s*{_UNIDAD.pattern}")
_SIN_UNIDAD = rf"\b(?!\s*{_UNIDAD.pattern})"  # tras un número: «2000 umol» es un valor, no un año
_MESES = "enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre"
# Números que no son el valor medido: el sitio, la fecha, la hora, una cantidad de cosas o una distancia.
_OTRO_NUMERO = re.compile(
    rf"\b(?:sitios|puntos|parcelas|estaciones)\s+\d+(?:(?:\s*,\s*|\s+(?:y|e|a|al)\s+)\d+{_SIN_UNIDAD})*"
    r"|\b(?:sitio|punto|parcela|estacion|numero|id)\s*(?:numero|n|#)?\s*\d+"
    rf"|\b(?:semana|mes|dia|trimestre|semestre|ano)\s+\d+{_SIN_UNIDAD}"
    r"|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?"
    rf"|\b\d{{1,2}}\s+(?:de\s+)?(?:{_MESES})|\b(?:19|20)\d{{2}}{_SIN_UNIDAD}"
    r"|\blas?\s+\d{1,2}(?::\d{2})?|\d{1,2}:\d{2}|\d{1,2}\s*[ap]\.?m\b"
    r"|\d+(?:[.,]\d+)?\s*(?:muestras?|mediciones|datos|registros|fotos|veces|sitios|puntos|dias|semanas|meses|anos"
    r"|horas|minutos|cm|m|metros|centimetros|grados)\b")
# «Reporte» también es un sustantivo, y «repórteme», pedir datos: ahí el valor debe traer su unidad.
_REPORTE = re.compile(r"\breport")
_ORDEN = re.compile(
    rf"\W*(?:(?:{_CORTESIA}|si|dale|bueno)\W+)*(?:(?:quiero|puedes|podrias)\s+)?(?:registr|anot|apunt|report)"
    r"(?:[ae]l[oa]s?|arl[oa]s?|[ae]\s+(?:eso|esto|(?:la|esa|esta)\s+medicion))"
    r"(?:\W+(?:asi|ya|por favor|porfa|gracias|ahi|aqui|tambien|en (?:la plataforma|colflux|el sistema)))*\W*")


def plano(texto: str) -> str:
    """Minúsculas, sin tildes y con los símbolos en letras: «µmol/m²» → «umol/m2», «CO₂» → «co2»."""
    texto = texto.lower().replace("\u00b5", "u").replace("\u03bc", "u")  # los dos signos de micro
    texto = texto.replace("\u2265", ">").replace("\u2264", "<")          # «≥» y «≤» no son ascii
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()


def nombra_gas_o_unidad(llano: str) -> bool:
    """`llano` es el texto ya pasado por `plano`."""
    return bool(_GAS.search(llano) or _UNIDAD.search(llano))


def es_dictado_evidente(texto: str) -> bool:
    if len(texto) > MAX_CARACTERES or _INTERROGATIVA.search(unicodedata.normalize("NFC", texto).lower()):
        return False
    llano = plano(texto)
    if not _PIDE_ANOTAR.search(llano) or _OTRO_PEDIDO.search(llano) \
            or _ALGO_MAS.search(_ANOTA_QUE.sub(r"\1", llano)):
        return False
    if not nombra_gas_o_unidad(llano):
        return False
    resto = _OTRO_NUMERO.sub(" ", _GAS.sub(" ", llano))
    if _REPORTE.search(llano):
        return bool(_VALOR_CON_UNIDAD.search(resto))
    return bool(re.search(r"\d", _UNIDAD.sub(" ", resto)))


def es_orden_de_registrar(texto: str) -> bool:
    """El mensaje es solo el pedido de registrar lo que ya se dijo: «regístralo», «anota esa medición»."""
    return bool(_ORDEN.fullmatch(plano(texto)))


def inicia_registro(texto: str) -> bool:
    """La persona quiere registrar una medición, aunque todavía no diga los datos."""
    if es_dictado_evidente(texto) or es_orden_de_registrar(texto):
        return True
    llano = plano(texto)
    return bool(_PIDE_ANOTAR.search(llano)) and not _ALGO_MAS.search(_ANOTA_QUE.sub(r"\1", llano))
