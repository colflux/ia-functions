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


def valores_encontrados(pregunta: Pregunta, respuesta: str) -> dict[str, bool]:
    """Para cada valor esperado, si aparece en la respuesta (sin tildes ni mayúsculas)."""
    t = _normalizar(respuesta)
    return {str(v): _normalizar(str(v)) in t for v in pregunta.valores_esperados}
