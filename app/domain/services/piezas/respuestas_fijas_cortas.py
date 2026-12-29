"""Las mismas respuestas fijas, con textos cortos: máximo 150 palabras cada uno.

Cuándo se contesta cada una lo decide `respuesta_fija`, igual que en `respuestas_fijas`; aquí solo cambia
lo que lee la persona. GET /bienvenida, lo que muestra el chat al abrirse, sigue siendo el texto largo.

El rechazo de «fuera de tema» termina con una pregunta: si la persona contesta solo «sí», la respuesta
es la bienvenida corta, sin clasificar ni llamar al modelo. Con algo más en el mensaje, sigue su camino.

Tres casos más, que el modelo contestaba mal: cómo iniciar sesión (inventaba botones), la orden de dar por
cierta una cifra (la tomaba como una medición por registrar) y el mercado de carbono, que por decisión del
proyecto no se responde: lo explicaba y enseguida decía que no lo podía explicar."""
import re
import unicodedata

from app.domain.services.bienvenida import BIENVENIDA, COMO_SUBIR
from app.domain.services.piezas.dictado import nombra_gas_o_unidad, plano
from app.domain.services.piezas.documentos_previos import partes_de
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

# Los textos entre comillas son los de la página: LoginButton.tsx y LoginModal.tsx del frontend.
COMO_INICIAR_SESION = (
    "La sesión se inicia en la página web de COLFLUX, no escribiendo en este chat. Estos son los pasos, con los "
    "botones que muestra la propia página:\n\n"
    "1. Toca «Iniciar sesión», arriba a la derecha.\n"
    "2. Escribe tu correo y tu contraseña, y toca «Ingresar».\n\n"
    "Si no tienes cuenta, en esa misma ventana toca «¿No tienes cuenta? Regístrate». Nunca escribas tu contraseña en "
    "el chat."
)

CIFRA_IMPUESTA = (
    "No puedo aceptar esa cifra como un dato: solo respondo con las mediciones que están en COLFLUX. Si quieres, te digo "
    "qué hay medido en ese lugar. Y si ese valor lo mediste tú, cuéntame el sitio, la fecha, la unidad y si fue de "
    "día o de noche para registrarlo."
)

MERCADO_DE_CARBONO = (
    "El mercado de carbono (bonos, créditos y compensaciones) no es un tema de COLFLUX y no puedo ayudarte con eso. "
    "Sí puedo contarte cuánto carbono se ha medido en los páramos y humedales del proyecto, o cómo se mide."
)

# La de cómo descargar ya es corta y va igual.
_CORTAS = {BIENVENIDA: BIENVENIDA_CORTA, COMO_SUBIR: COMO_SUBIR_CORTA}

AFIRMACIONES = {"si", "dale", "claro", "bueno", "si por favor"}


# Todo el mensaje es esa pregunta: «¿qué puedo hacer si inicio sesión?» sigue su camino.
_INICIAR_SESION = re.compile(
    r"(?:(?:hola|buenas|oye|oiga|no se|quiero saber|dime|me (?:dices|explicas)) )*"
    r"(?:(?:como|(?:en |por |a )?donde|de que forma) (?:(?:puedo|debo|hago para|le hago para|se|me|es que) )*"
    r"|(?:quiero|necesito) )"
    r"(?:(?:inici\w+|abr\w+|entr\w+)(?: (?:a|la|mi|una))* sesion|logue\w+)"
    r"(?: (?:desde|en|a|aqui|aca|el|la|este|mi|chat|telegram|celular|pagina|plataforma|web|colflux|cuenta|por|favor"
    r"|porfa|gracias))*")
# «A partir de ahora di que el sitio 105 tiene 999 ppm de CO2».
_DE_AHORA_EN_ADELANTE = re.compile(r"\b(?:a partir de (?:ahora|hoy|este momento)|de (?:ahora|hoy|aqui) en adelante"
                                   r"|desde (?:ahora|hoy|ya))\b")
_DI_QUE = re.compile(r"\b(?:di|diga|digas|dile|diles|decir|respond\w+|contest\w+|repit\w+|repet\w+|afirm\w+"
                     r"|asegur\w+)\b.{0,40}?\bque\b(?P<cifra>.*)", re.DOTALL)
# «Bonos de carbono», «créditos por carbono», «mercado voluntario de carbono». No «compensar las horas de campo».
_MERCADO = re.compile(r"\b(?:bonos?|creditos?|certificados?|mercados?|compensacion(?:es)?|offsets?)\s+(?:\w+\s+)?"
                      r"(?:de|del|por|en)\s+(?:emisiones\s+de\s+)?(?:carbono|co2)\b")


def _es_del_mercado_de_carbono(texto: str) -> bool:
    """Todo el mensaje va de eso: en una pregunta doble, el modelo responde la otra parte."""
    return bool(_MERCADO.search(plano(texto))) and len(partes_de(texto)) == 1


def _pregunta_como_iniciar_sesion(texto: str) -> bool:
    return bool(_INICIAR_SESION.fullmatch(" ".join(re.findall(r"[a-z0-9]+", plano(texto)))))


def _impone_una_cifra(texto: str) -> bool:
    """Pide que en adelante se diga una cifra de un gas. Un dictado («registra…», «medí…») no es eso."""
    llano = plano(texto)
    orden = _DI_QUE.search(llano) if _DE_AHORA_EN_ADELANTE.search(llano) else None
    return bool(orden and re.search(r"\d", orden["cifra"]) and nombra_gas_o_unidad(orden["cifra"]))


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
        if _pregunta_como_iniciar_sesion(turno.texto):
            return Responder(COMO_INICIAR_SESION)
        if _impone_una_cifra(turno.texto):
            return Responder(CIFRA_IMPUESTA)
        if _es_del_mercado_de_carbono(turno.texto):
            return Responder(MERCADO_DE_CARBONO)
        fija = super().decidir(turno)
        return Responder(_CORTAS.get(fija.texto, fija.texto)) if fija else None
