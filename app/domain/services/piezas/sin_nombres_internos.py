"""Quita de la respuesta los nombres que solo existen dentro del sistema: herramientas, parámetros, códigos de
unidad, entradas del diccionario y códigos de sitio.

El modelo los citaba como fuente («Fuente: consulta consultar_mediciones») aunque se le pidiera no hacerlo. La fuente
se conserva, dicha con palabras; las cifras no se tocan."""
import re

from app.domain.services.piezas.turno import PasoSalida, Turno

_EN_PALABRAS = {
    "listar_sitios": "la lista de sitios", "consultar_mediciones": "las mediciones",
    "consultar_ultima_medicion": "las mediciones", "consultar_promedio": "las mediciones",
    "consultar_datos_campo": "los datos de campo", "buscar_diccionario": "el diccionario de campo",
    "buscar_documentos": "los documentos", "consultar_archivos_subidos": "los archivos subidos",
    "consultar_mediciones_chat": "las mediciones dictadas en el chat",
    "consultar_observaciones_grupo": "los grupos de observación", "registrar_medicion": "el registro de mediciones",
}
_HERRAMIENTA = rf"(?:{'|'.join(sorted(_EN_PALABRAS, key=len, reverse=True))})\b(?:\(\))?"
# Con lo que la rodea: «los resultados de la herramienta `consultar_mediciones`».
_CITADA = re.compile(
    rf"(?:(?:los\s|el\s)?resultados?\sde\s)?(?:(?:la\s|una\s)?(?:herramienta|consulta|función)(?:\s(?:a|de))?\s)?[`«\"]?"
    rf"(?P<nombre>{_HERRAMIENTA})[`»\"]?", re.IGNORECASE)
# «con las herramientas consultar_mediciones, consultar_promedio, listar_sitios, etc.»: una sola mención de cada fuente.
_SEPARA = r"(?:\s*,\s*(?:(?:y|o|e)\s)?|\s+(?:y|o|e)\s+)"
_VARIAS = re.compile(
    rf"(?:(?:las\s)?(?:herramientas|consultas|funciones)(?:\sde)?:?\s*)?[`«\"]?{_HERRAMIENTA}[`»\"]?"
    rf"(?:{_SEPARA}[`«\"]?{_HERRAMIENTA}[`»\"]?)+(?P<etc>\s*,?\s*(?:etc\.?|entre otras))?", re.IGNORECASE)
_DE_COLFLUX = re.compile(r"\s+(?:de|del|en)\b[^.;,()\[\]]*COLFLUX")
_VALOR_INTERNO = r"\b\w+\s*=\s*(?:true|false|none|null)\b|\b[a-z]+_[a-z_]+\s*=\s*[\w'\"]+"
_ENTRE_SIGNOS = re.compile(r"(?P<antes>[^\S\n]*)(?:\((?P<a>[^()\[\]\n]*)\)|\[(?P<b>[^()\[\]\n]*)\])")
_ES_FUENTE = re.compile(r"\b(?:fuentes?|datos|wiki|informaci[oó]n)\b", re.IGNORECASE)
_VALOR_SUELTO = re.compile(rf"\s*(?:\b(?:con|campo|usando)\s+)?(?:{_VALOR_INTERNO})", re.IGNORECASE)
_ENTRADA = re.compile(r"\bdiccionario\s?[-\u2010-\u2015]\s?\d+\b(?P<sigue>\s(?=[A-ZÁÉÍÓÚÑ«“]))?")

_UNIDADES = {"umol_m2_s": "µmol/m²/s", "nmol_m2_s": "nmol/m²/s", "g_m2_h": "g/m²/h"}
_CODIGO_UNIDAD = re.compile(rf"\b(?:{'|'.join(_UNIDADES)})\b")
_CON_ESPACIOS = re.compile(r"\b(?P<que>[µμun]mol|g)\s*/\s*m²\s*/\s*(?P<tiempo>[sh])\b")
_UNIDAD_DOBLE = re.compile(r"(?P<unidad>(?:[µn]mol|g)/m²/[sh])\s*\((?P=unidad)\)")

# «IDEAM_Humedales_Flujos_PNN Chingaza_lagunaseca_10»: el lugar es el final, dentro del parque.
_CODIGO_SITIO = re.compile(
    r"\b[A-ZÁÉÍÓÚ]{3,}\w*?\s?_(?:\w|[^\S\n])*?PNN(?:_|[^\S\n])(?P<parque>[A-Za-zÁ-ú]+)(?:_|[^\S\n])(?P<lugar>[A-Za-zÁ-ú]+)"
    r"(?:(?:_|[^\S\n]){1,2}\.?(?P<numero>P?\d+)\b)?_?")
_ID = re.compile(r"\b(?:sitio_)?id(?P<signo> |: ?)(?=\d)")


class SinNombresInternos(PasoSalida):
    def aplicar(self, turno: Turno, respuesta: str) -> str:
        return en_palabras(respuesta)


def en_palabras(texto: str) -> str:
    texto = _ENTRE_SIGNOS.sub(_parentesis, texto)
    texto = _VARIAS.sub(_herramientas, texto)
    texto = _CITADA.sub(_herramienta, texto)
    texto = _VALOR_SUELTO.sub("", texto)
    texto = _ENTRADA.sub(lambda m: "diccionario de campo" + (", " if m["sigue"] else ""), texto)
    texto = _CODIGO_UNIDAD.sub(lambda m: _UNIDADES[m[0]], texto)
    texto = _CON_ESPACIOS.sub(lambda m: f"{re.sub('[uμ]', 'µ', m['que'])}/m²/{m['tiempo']}", texto)
    texto = _UNIDAD_DOBLE.sub(lambda m: m["unidad"], texto)
    texto = _CODIGO_SITIO.sub(_sitio, texto)
    return _ID.sub("número ", texto)


def _parentesis(m: re.Match) -> str:
    """Una aclaración que solo nombra algo interno sobra entera; la que cita la fuente se dice con palabras."""
    dentro = m["a"] if m["a"] is not None else m["b"]
    nombradas = [_EN_PALABRAS[n["nombre"].rstrip("()").lower()] for n in _CITADA.finditer(dentro)]
    if not nombradas:
        return "" if re.search(_VALOR_INTERNO, dentro, re.IGNORECASE) else m[0]
    if not _ES_FUENTE.search(dentro):
        return ""
    if not re.sub(r"\bfuentes?\b|[\s:;,.y]", "", _CITADA.sub("", dentro), flags=re.IGNORECASE):
        return f"{m['antes']}(fuente: {' y '.join(dict.fromkeys(nombradas))} de COLFLUX)"
    return m[0]


def _herramienta(m: re.Match) -> str:
    dicho = _EN_PALABRAS[m["nombre"].rstrip("()").lower()]
    ya_lo_dice = _DE_COLFLUX.match(m.string, m.end())
    return dicho if ya_lo_dice else f"{dicho} de COLFLUX"


def _herramientas(m: re.Match) -> str:
    nombres = re.findall(_HERRAMIENTA, m[0], re.IGNORECASE)
    dichos = list(dict.fromkeys(_EN_PALABRAS[n.rstrip("()").lower()] for n in nombres))
    juntos = " y ".join(filter(None, [", ".join(dichos[:-1]), dichos[-1]]))
    fin = "." if (m["etc"] or "").endswith(".") and not m.string[m.end():].strip(" ").startswith((".", ",")) else ""
    return f"{juntos}{'' if _DE_COLFLUX.match(m.string, m.end()) else ' de COLFLUX'}{fin}"


def _sitio(m: re.Match) -> str:
    return f"{m['lugar']}{' ' + m['numero'] if m['numero'] else ''}, PNN {m['parque']}"
