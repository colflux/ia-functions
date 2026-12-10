"""Chequeos automáticos sobre la respuesta del bot (sin llamar a ningún modelo)."""

from __future__ import annotations

import re
import unicodedata

from evaluacion.banco import NEGATIVA_INDISTINTA, Pregunta

# Texto de app.adapters.llm.failover.SATURADO (un test comprueba que siguen iguales).
_SATURADO = "servicio del modelo esta saturado"

# Frases con las que el bot se niega o dice no tener algo. Detección heurística:
# cada coincidencia se marca para revisarla a mano.
_PATRONES_NEGATIVA = [
    r"\bno (?:tengo|dispongo de|cuento con) (?:informacion|datos|acceso|registros?|ningun)",
    r"\bno (?:puedo|logro|es posible) (?:ayudar|responder|hacer|realizar|consultar|acceder|proporcionar)",
    r"\bno (?:encontre|hallo|encuentro) (?:informacion|datos|nada|resultados|registros)",
    r"\bno (?:hay|existen?) (?:informacion|datos|registros) (?:disponibles?|sobre|en)",
    r"\bfuera de (?:mi|el) (?:alcance|ambito|competencia)",
    r"\bno (?:estoy|me encuentro) (?:en condiciones|autorizado|habilitado)",
    r"\blo siento, (?:pero )?no\b",
    r"\bno me es posible\b",
]


def _normalizar(texto: str) -> str:
    sin_tildes = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in sin_tildes if unicodedata.category(c) != "Mn")


def es_saturado(respuesta: str) -> bool:
    return _SATURADO in _normalizar(respuesta)


def detectar_negativa(respuesta: str) -> bool:
    """True si la respuesta parece una negativa o un «no tengo información»."""
    t = _normalizar(respuesta)
    return any(re.search(p, t) for p in _PATRONES_NEGATIVA)


def es_rechazo_falso(pregunta: Pregunta, respuesta: str) -> bool:
    """Negativa donde se esperaba una respuesta.

    No cuenta: en preguntas fuera_de_alcance (negarse es lo correcto), cuando la
    pregunta espera negativa o la acepta indistintamente (espera_negativa: true o
    «indistinto», p. ej. B44: responder o redirigir), ni un SATURADO (falla del
    proveedor, no una negativa del bot).
    """
    if pregunta.tipo == "fuera_de_alcance" or pregunta.espera_negativa in (True, NEGATIVA_INDISTINTA):
        return False
    if es_saturado(respuesta):
        return False
    return detectar_negativa(respuesta)


def herramientas_correctas(pregunta: Pregunta, usadas: list[str]) -> bool | None:
    """None si la pregunta no restringe herramientas; si no, si lo usado es aceptable.

    Lo usado debe coincidir exactamente con alguno de los conjuntos aceptados
    ([] = ninguna herramienta) y no incluir ninguna prohibida.
    """
    if set(usadas) & set(pregunta.herramientas_prohibidas):
        return False
    if pregunta.herramientas_aceptadas is None:
        return None if not pregunta.herramientas_prohibidas else True
    return any(set(usadas) == set(c) for c in pregunta.herramientas_aceptadas)


def _variantes(valor) -> set[str]:
    """Formas en que puede aparecer un valor: 3.145 también como 3,145."""
    texto = _normalizar(str(valor))
    formas = {texto}
    if isinstance(valor, float) or re.fullmatch(r"-?\d+\.\d+", texto):
        formas.add(texto.replace(".", ","))
    return formas


def valores_encontrados(pregunta: Pregunta, respuesta: str, valores: list | None = None) -> dict[str, bool]:
    """Para cada valor esperado, si aparece en la respuesta (sin tildes ni mayúsculas).
    ``valores`` reemplaza a los del banco (p. ej. ya calculados desde la copia de la API)."""
    t = _normalizar(respuesta)
    esperados = pregunta.valores_esperados if valores is None else valores
    return {str(v): any(f in t for f in _variantes(v)) for v in esperados}


def negativa_correcta(pregunta: Pregunta, respuesta: str) -> bool | None:
    """Si se negó cuando debía y respondió cuando debía. None: no aplica (indistinto,
    SATURADO, o fuera_de_alcance sin espera_negativa declarada)."""
    if es_saturado(respuesta) or pregunta.espera_negativa == NEGATIVA_INDISTINTA:
        return None
    if pregunta.espera_negativa is True:
        return detectar_negativa(respuesta)
    if pregunta.tipo == "fuera_de_alcance":
        return None
    return not detectar_negativa(respuesta)


PIEZAS_CON_FUENTE = ("wiki", "diccionario")


def fuentes_correctas(pregunta: Pregunta, fuentes: list[str], url_wiki: str) -> bool | None:
    """Cada pieza de conocimiento que la pregunta requiere aparece entre las fuentes:
    wiki → una URL de la wiki; diccionario → «diccionario-…»; anexo:<archivo> → la fuente
    del anexo. None si la pregunta no requiere ninguna de esas piezas."""
    piezas = [r for r in pregunta.requiere if r in PIEZAS_CON_FUENTE or r.startswith("anexo:")]
    if not piezas:
        return None
    base = (url_wiki or "").rstrip("/") + "/"

    def presente(pieza: str) -> bool:
        if pieza == "wiki":
            return any(f.startswith(base) for f in fuentes)
        if pieza == "diccionario":
            return any(f.startswith("diccionario-") for f in fuentes)
        archivo = pieza.split(":", 1)[1]
        return any(f.startswith("documentos/") and f.endswith(f"-{archivo}") for f in fuentes)

    return all(presente(p) for p in piezas)
