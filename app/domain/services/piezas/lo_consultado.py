"""Quita que no hay datos de algo que no se consultó.

De «háblame del sitio 105» consultaba solo el CO2 y agregaba «no aparecen datos de otros gases»: hay 18 mediciones de
metano. Decir que falta algo exige haberlo mirado. La frase se quita si nombra un gas, los demás gases o las demás
categorías y ninguna consulta los tocó; si es toda la respuesta o trae una medida, se queda."""
import json
import re

from app.domain.services.piezas.dictado import plano
from app.domain.services.piezas.frases import quitar_frases
from app.domain.services.piezas.turno import PasoSalida, Turno

# «Producción de biomasa» es una sola categoría, la producción: no nombra también la biomasa.
_COMO_SE_DICEN = {"CO2": r"co2|dioxido de carbono", "CH4": r"ch4|metano", "N2O": r"n2o|oxido nitroso",
                  "cos": r"carbono organico|\bcos\b", "biomasa": r"(?<!produccion de )\bbiomasa", "produccion": r"produccion"}
_OTROS = re.compile(r"\botr[oa]s? (?:gas(?:es)?|variables?|tipos? de (?:datos|mediciones)|categorias?)\b")
_NIEGA = re.compile(r"\b(?:no|ni|tampoco)\s(?:se )?(?:hay|aparec\w+|encontr\w+|exist\w+|registr\w+|tiene\w*|cuenta\w*|han? \w+)\b"
                    r"|\bsin (?:datos|mediciones|registros)\b|\bning[uú]n\w*\b[^.\n]{0,30}\b(?:datos?|medicion(?:es)?|registros?)\b")
_MEDIDA = re.compile(r"\d[\d.,]*\s*(?:[µμu]?mol|nmol|mg\b|g/|°|%)")
_DE_DATOS = ("consultar_mediciones", "consultar_ultima_medicion", "consultar_promedio")


class LoConsultado(PasoSalida):
    def aplicar(self, turno: Turno, respuesta: str) -> str:
        consultas = [m for m in turno.mensajes if m.role == "tool" and m.tool_name in _DE_DATOS]
        if not consultas:
            return respuesta
        visto = _lo_visto(turno)

        def sobra(frase: str) -> bool:
            llana = plano(frase).replace("₂", "2").replace("₄", "4")
            if not _NIEGA.search(llana) or _MEDIDA.search(frase):
                return False
            nombra = {c for c, forma in _COMO_SE_DICEN.items() if re.search(forma, llana)}
            return bool(nombra - visto) or bool(_OTROS.search(llana) and not {"CO2", "CH4", "N2O"} <= visto)

        return quitar_frases(respuesta, sobra) or respuesta


def _lo_visto(turno: Turno) -> set[str]:
    """Los gases y categorías que pidió alguna consulta o que nombra su resultado como válidos."""
    vistos: set[str] = set()
    for mensaje in turno.mensajes:
        pedidos = [c.arguments for c in mensaje.tool_calls or []]
        if mensaje.role == "tool":
            resultado = mensaje.tool_result or {}
            pedidos.append({k: resultado.get(k) for k in ("gas", "variable", "categoria", "tipo", "gases_validos")})
            # «sin mediciones de CH4» lo puede decir la lista de sitios o un documento.
            if mensaje.tool_name not in _DE_DATOS:
                pedidos.append({"texto": plano(json.dumps(resultado, ensure_ascii=False, default=str))})
        texto = plano(json.dumps(pedidos, ensure_ascii=False, default=str))
        vistos |= {c for c, forma in _COMO_SE_DICEN.items() if re.search(forma, texto)}
    return vistos
