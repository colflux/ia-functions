"""Quita las marcas de cita y convierte las tablas en líneas de texto."""
import re

from app.domain.services.piezas.turno import PasoSalida, Turno


class SinTablasNiCitas(PasoSalida):
    """Red de seguridad por si el modelo no sigue las reglas de forma: quita las marcas de cita
    (【source: …】) y convierte cada fila de una tabla en una línea de texto; el chat muestra texto
    plano y una tabla se ve como un muro de barras."""

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        lineas = []
        for linea in re.sub(r"【[^】]*】", "", respuesta).splitlines():
            celdas = linea.strip()
            if celdas.startswith("|") and celdas.endswith("|"):
                if re.fullmatch(r"\|[\s:|-]+\|", celdas):
                    continue  # separador |---|---|
                lineas.append(" — ".join(c.strip() for c in celdas.strip("|").split("|") if c.strip()))
            else:
                lineas.append(linea)
        return re.sub(r"[ \t]+([.,;:])", r"\1", "\n".join(lineas)).strip()
