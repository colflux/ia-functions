"""Las mismas respuestas fijas, con textos cortos: máximo 150 palabras cada uno.

Cuándo se contesta cada una lo decide `respuesta_fija`, igual que en `respuestas_fijas`; aquí solo cambia
lo que lee la persona. GET /bienvenida, lo que muestra el chat al abrirse, sigue siendo el texto largo.

El rechazo de «fuera de tema» termina con una pregunta: si la persona contesta solo «sí», la respuesta
es la bienvenida corta, sin clasificar ni llamar al modelo. Con algo más en el mensaje, sigue su camino."""
import re
import unicodedata

from app.domain.services.bienvenida import BIENVENIDA, COMO_SUBIR
from app.domain.services.piezas.respuestas_fijas import RespuestasFijas
from app.domain.services.piezas.turno import Responder, Turno

BIENVENIDA_CORTA = (
    "Hola, soy el asistente de COLFLUX, el proyecto que estudia el carbono en los páramos, humedales, sabanas "
    "inundables y morichales de Colombia.\n\n"
    "Puedes preguntarme por:\n"
    "- Mediciones de gases, como CO2 y CH4: fecha, valor y unidad.\n"
    "- Carbono del suelo, biomasa (las plantas y sus raíces) y materia orgánica muerta (hojas y restos secos).\n"
    "- Temperatura del suelo y del aire, humedad, presión y nivel de agua.\n"
    "- Los sitios de monitoreo, su ubicación y sus coordenadas.\n"
    "- Lo que significa una expresión de campo, como «el suelo está respirando fuerte».\n\n"
    "Dime un lugar y un dato, o un término que no conozcas."
)

COMO_SUBIR_CORTA = (
    "Sí. Para subir archivos tienes que iniciar sesión con una cuenta de nivel reportador. Si todavía no lo tienes, "
    "pídeselo a un administrador de la plataforma.\n\n"
    "1. Inicia sesión: se activa el botón 📎, junto a la caja de texto.\n"
    "2. Toca 📎 y cuéntame qué tipo de archivo es y de qué trata.\n"
    "3. Toca 📎 otra vez (ahora en verde) y elige el archivo.\n"
    "4. Lo reviso. Si trae datos y le falta algo, como la unidad o las coordenadas, te lo pregunto aquí; puedes "
    "responder o escribir «cancelar».\n\n"
    "Sirven entrevistas, términos del diccionario, datos, documentos e imágenes que tengan relación con COLFLUX. "
    "Formatos: PDF, Word, Excel, CSV, texto, JPG, PNG o WebP. Tamaño máximo: 25 MB; las imágenes, 15 MB."
)

# La de cómo descargar ya es corta y va igual.
_CORTAS = {BIENVENIDA: BIENVENIDA_CORTA, COMO_SUBIR: COMO_SUBIR_CORTA}

AFIRMACIONES = {"si", "dale", "claro", "bueno", "si por favor"}


def _es_afirmacion(texto: str) -> bool:
    """Solo una afirmación corta, sin nada más: «sí, ¿cuánto metano hay?» no lo es."""
    plano = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", plano)) in AFIRMACIONES  # con números: «sí, 105» no es solo un sí


def _tras_rechazo(turno: Turno) -> bool:
    """La última respuesta del chat fue el rechazo de la ruta «fuera». Quien no tiene conversación
    propia no cuenta: su historial no es suyo."""
    if not turno.texto_fuera or turno.sin_conversacion_propia or not turno.historial:
        return False
    ultimo = turno.historial[-1]
    return ultimo.role == "assistant" and ultimo.text == turno.texto_fuera


class RespuestasFijasCortas(RespuestasFijas):
    def decidir(self, turno: Turno) -> Responder | None:
        # El «sí» al Excel tiene prioridad: se decide después, en el paso que lo atiende.
        if not turno.acepta_excel and _tras_rechazo(turno) and _es_afirmacion(turno.texto):
            return Responder(BIENVENIDA_CORTA)
        fija = super().decidir(turno)
        return Responder(_CORTAS.get(fija.texto, fija.texto)) if fija else None
