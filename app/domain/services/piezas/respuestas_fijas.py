"""Saludos, qué puede hacer el asistente, cómo subir y cómo descargar: se contestan sin modelo."""
from app.domain.services.bienvenida import respuesta_fija
from app.domain.services.piezas.turno import PasoEntrada, Responder, Turno


class RespuestasFijas(PasoEntrada):
    def decidir(self, turno: Turno) -> Responder | None:
        # «sí, descárgalos» justo después de ofrecer el Excel es pedir el Excel,
        # no la respuesta fija sobre cómo descargar archivos subidos.
        fija = "" if turno.acepta_excel else respuesta_fija(turno.texto)
        return Responder(fija) if fija else None
