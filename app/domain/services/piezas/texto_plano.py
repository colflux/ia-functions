"""Quita el énfasis de Markdown de la respuesta."""
import re

from app.domain.services.piezas.turno import PasoSalida, Turno


class TextoPlano(PasoSalida):
    """El modelo añade énfasis pese a pedírsele texto plano en el prompt. El widget del chat no lo
    interpreta, así que los asteriscos se verían tal cual en pantalla. Las instrucciones de formato
    son de las que peor obedecen los modelos: sale más fiable limpiarlo aquí."""

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        limpio = re.sub(r"\*\*(.+?)\*\*", r"\1", respuesta or "")
        limpio = re.sub(r"(?<!\*)\*(?!\s)([^*\n]+?)\*", r"\1", limpio)
        return re.sub(r"^\s{0,3}#{1,6}\s+", "", limpio, flags=re.MULTILINE)
