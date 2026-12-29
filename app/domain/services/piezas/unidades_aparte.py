"""Dos mediciones en unidades distintas no se presentan como la misma.

De un sitio con 8,99 µmol/m²/s y 0,62 g/m²/h, que son dos mediciones diferentes, escribía «8,99 µmol/m²/s (≈ 0,62 g/m²/h)».
Aquí queda «8,99 µmol/m²/s y, en otra medición, 0,62 g/m²/h». Si la segunda cifra no está en ninguna medición, es una
conversión que hizo el modelo, y se quita. Los límites del diccionario sí traen el mismo valor en dos
unidades: si una entrada da las dos cifras juntas, no se toca."""
import json
import re

from app.domain.services.piezas.turno import PasoSalida, Turno

_ESP = r"[^\S\n]*"
_UNIDAD = (rf"(?:[µμun]mol|g)(?:{_ESP}/{_ESP}m[²2]{_ESP}/{_ESP}[sh]|{_ESP}m[⁻\-‑−][²2]{_ESP}[·]?{_ESP}[sh][⁻\-‑−][¹1])")
_CIFRA = r"[\-‑−]?\d(?:[\d.,\s]*\d)?"
_NEXO = r"(?:lo )?que equivalen? a(?: unos)?|≈|~|=|es decir|o sea|equivalen?(?: a)?|equivalentes? a|tambi[eé]n|aproximadamente|lo que equivale a|unos"
_PAR = re.compile(
    rf"(?P<uno>(?P<v1>{_CIFRA}){_ESP}(?P<u1>{_UNIDAD})){_ESP}"
    rf"(?:,?{_ESP}\({_ESP}(?:{_NEXO})?{_ESP}(?P<dos>(?P<v2>{_CIFRA}){_ESP}(?P<u2>{_UNIDAD})){_ESP}\)"
    rf"|,?{_ESP}(?:{_NEXO}){_ESP}(?P<dos_b>(?P<v2b>{_CIFRA}){_ESP}(?P<u2b>{_UNIDAD})))", re.IGNORECASE)


class UnidadesAparte(PasoSalida):
    def aplicar(self, turno: Turno, respuesta: str) -> str:
        entradas = [json.dumps(r, ensure_ascii=False, default=str)
                    for m in turno.mensajes if m.role == "tool" and m.tool_name in ("buscar_diccionario", "buscar_documentos")
                    for r in (m.tool_result or {}).get("resultados") or []]

        medido = "\n".join(json.dumps(m.tool_result, ensure_ascii=False, default=str) for m in turno.mensajes
                           if m.role == "tool" and m.tool_name not in ("buscar_diccionario", "buscar_documentos"))

        def separar(m: re.Match) -> str:
            v2, u2, dos = m["v2"] or m["v2b"], m["u2"] or m["u2b"], m["dos"] or m["dos_b"]
            if _clase(m["u1"]) == _clase(u2) or any(_esta(m["v1"], e) and _esta(v2, e) for e in entradas):
                return m[0]
            if not _esta(v2, medido):
                return m["uno"]
            return f"{m['uno']} y, en otra medición, {dos}"

        return _PAR.sub(separar, respuesta)


def _clase(unidad: str) -> str:
    return "nmol" if unidad.lower().startswith("n") else "g" if unidad.lower().startswith("g") else "umol"


def _esta(cifra: str, texto: str) -> bool:
    """«3,145» también es «3.145», y «3» es «3.0». Con redondeo: 66,5 vale por 66.48."""
    buscada = _numero(cifra)
    return any(abs(n - buscada) <= 0.01 * abs(buscada) for n in map(_numero, re.findall(r"-?\d[\d.,]*", texto)))


def _numero(cifra: str) -> float:
    limpia = re.sub(r"[\s\u202f]", "", re.sub(r"[‑−]", "-", cifra)).rstrip(".,")
    if "," in limpia and "." in limpia:  # «1.086,85» o «1,086.85»: decide la última
        limpia = limpia.replace("." if limpia.rfind(",") > limpia.rfind(".") else ",", "")
    limpia = limpia.replace(",", ".")
    return float(limpia) if limpia.count(".") <= 1 else float(limpia.replace(".", ""))
