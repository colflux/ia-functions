"""Entrega al modelo, antes de preguntarle, los términos del diccionario de campo que nombra la pregunta."""
import logging
import re
import unicodedata
from functools import partial

from app.domain.arquitectura.catalogo import TEMA_CAMPO
from app.domain.models import Message, ToolCall
from app.domain.services.piezas.turno import PasoPrevio, Turno
from app.domain.services.tool_registry import ToolRegistry

logger = logging.getLogger("uvicorn.error")

HERRAMIENTA_DICCIONARIO = "buscar_diccionario"
# Palabras de los títulos del diccionario que no identifican un término por sí solas.
PALABRAS_GENERICAS = {"olor", "color", "agua", "suelo", "zona", "esta", "sigue", "igual", "noche", "entre"}


def _normalizar_termino(texto: str) -> str:
    """Minúsculas, sin tildes, comillas ni signos: «“El humedal está hirviendo”» → «el humedal esta hirviendo»."""
    base = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", base).split())


# ── el mismo término o solo parecido (opción `marcar_parecidos`) ──
EL_MISMO, PARECIDO, DUDOSO = "el mismo", "parecido", "puede ser el mismo"
NOTA = "Términos del diccionario de campo muy parecidos a la pregunta. Si aplican, úsalos y cítalos."
NOTA_NO_ESTA = ("La expresión que preguntan NO está en el diccionario de campo. Lo que sigue son otros términos, "
                "solo parecidos: di primero que esa expresión exacta no está en el diccionario y, si sirve, presenta "
                "el parecido con su nombre («termino»). No des su definición como si fuera la de la preguntada.")
NOTA_HAY_PARECIDOS = (" Los marcados «el mismo» son lo que se nombró y los marcados «parecido», otros términos: "
                      "si preguntan por una expresión que no es «el mismo» de ninguno, di que esa exacta no está en "
                      "el diccionario y presenta el parecido con su nombre («termino»), sin darle su definición a "
                      "la preguntada.")
NOTA_DUDOSA = (" Los marcados «puede ser el mismo» aparecen en la pregunta junto con otras palabras. Si esas palabras "
               "no cambian de qué se habla, es el mismo término: respóndelo. Si nombran otra expresión, di que esa "
               "exacta no está en el diccionario y presenta el término con su nombre («termino»).")
NOTA_CERCANOS = ("La persona describe algo que observó en campo: es una pregunta del proyecto, no la rechaces. Esa descripción "
                 "no está tal cual en el diccionario de campo; estos son los términos más cercanos, y puede que alguno no "
                 "sirva. Di «No está tal cual en el diccionario de campo, pero se parece a…» y presenta con su nombre uno o "
                 "dos que coincidan con lo que describe y qué significan según el diccionario, en palabras sencillas y sin "
                 "cifras ni reglas. Después di que el diccionario no explica lo que observó y pregunta qué más nota. Aquí no "
                 "vale el conocimiento general: no digas a qué puede deberse lo que observó, qué lo causa ni qué indica, y no "
                 "le apliques el significado del término parecido. Si ninguno coincide, dilo y pregunta qué más nota.")
NOTA_SIN_CERCANOS = ("La persona describe algo que observó en campo: es una pregunta del proyecto, no la rechaces. Ni esa "
                     "descripción ni otra parecida están en el diccionario de campo: dilo así, sin decir que se parece a otra, "
                     "y pregunta qué más nota. Aquí no "
                     "vale el conocimiento general: no digas a qué puede deberse ni qué indica.")
# De qué habla una observación. Un término cercano por significado podía ser de otra cosa: ante «el musgo está morado»
# salía «Suelo negro».
_DE_QUE_HABLA = {
    "agua": re.compile(r"\b(?:aguas?|quebradas?|rios?|lagunas?|lagos?|pozos?|charcos?|arroyos?|canos?|humedal(?:es)?)\b"),
    "suelo": re.compile(r"\b(?:suelos?|tierra|lodos?|barro|turba|piso|terreno)\b"),
    "plantas": re.compile(r"\b(?:vegetacion|plantas?|hojas?|hojarasca|musgos?|pastos?|pajonal(?:es)?|frailejon(?:es)?|"
                          r"arbol(?:es)?|matas?|palmas?|juncos?)\b"),
    "olor": re.compile(r"\b(?:olor(?:es)?|huelen?|huelan?|oler)\b"),
    "aire": re.compile(r"\b(?:aire|neblina|niebla|bochorno|vientos?)\b"),
}
# Cómo se cuenta algo que se vio, se olió o se sintió. «¿Qué es un bono de carbono?» no describe nada.
_DESCRIBE = re.compile(r"\b(?:estan?|huelen?|huelan?|olor|se (?:ven?|sienten?|oyen?|nota)|parecen?|suenan?)\b")
# Lo que va antes de la expresión en una pregunta de definición.
_PIDE_DEFINICION = re.compile(r"\b(?:que (?:es|son|significan?|quieren? decir|se entiende por)|a que se refieren?|"
                              r"(?:definicion|significado) de|define(?:me)?)\b")
_ENVOLTURA = re.compile(r"^(?:(?:eso de|lo que llaman|lo que|cuando|si|que|"
                        r"(?:(?:la|el) )?(?:expresion|termino|frase|palabra))\b ?)+")
# Donde empieza otra cosa: otra pregunta, una cortesía o para quién. No hace parte de la expresión.
_COLA = re.compile(r" (?:(?:y|e|o|pero|ademas) (?:que|para|por|como|donde|cuando|cual|quien|a que|en que|de que|si)|"
                   r"para que|por que|por favor|porfa(?:vor)?|gracias|en colflux|como (?:se|le|lo|dicen)|"
                   r"para (?:el|la|los|las|un|una|mi))\b.*$")
# Palabras al final que no cambian de qué se habla (además de las terminadas en «mente»).
_RELLENO = frozenset((
    "y o pues entonces ahora hoy aqui aca ahi alli alla por colflux "
    "profe profesor profesora maestro maestra doctor doctora ingeniero ingeniera senor senora amigo amiga compa "
    "mucho muchisimo poco un bastante demasiado harto tanto ya tambien todavia siempre seguido").split())
_MAX_EXPRESION = 300  # más larga no es un término que se pueda marcar
# Dónde o según quién: no hace parte de la expresión. «en llamas» sí.
_CONTEXTO = re.compile(r" (?:en (?:el|la|un|una|este|esta) (?:diccionario|paramo|humedal|turbera|sabana|campo|sitio|"
                       r"lugar)|en campo|segun)\b.*$")
# De qué se dice que huele: «que el agua huela a X» pregunta por «Olor a X».
_SUJETO_DEL_OLOR = re.compile(r"^(?:(?:el|la|este|esta) )?(?:agua|suelo|zona|sitio|lugar|humedal|paramo) "
                              r"(?:(?:tiene|tenga|da|de|despide|suelta|presenta) (?:un )?(?=olor\b)|"
                              r"(?:este |esta )?(?=(?:huele|huela|oliendo|olor)\b))")
_VACIAS = {"el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "a", "al", "como", "que", "se",
           "es", "esta", "estan", "este", "esten", "esto", "eso", "hay", "cuando"}
_OLER = {"huele", "huelen", "huela", "huelan", "oler", "olia", "oliendo", "olor", "olores"}


def _titulo(fila: dict) -> str:
    return re.sub(r"^diccionario-\d+\s*", "", str(fila.get("source", "")))


def _de_que_habla(texto: str) -> set[str]:
    texto = _normalizar_termino(texto)
    return {cosa for cosa, palabras in _DE_QUE_HABLA.items() if palabras.search(texto)}


def _de_lo_mismo(filas: list[dict], texto: str) -> list[dict]:
    """Los términos que hablan de algo que nombra la observación; todos si no nombra nada conocido. «Olor a tierra
    mojada» es un olor, no un suelo."""
    observado = _de_que_habla(texto)
    if not observado:
        return filas
    return [f for f in filas if ({"olor"} if "olor" in (t := _de_que_habla(_titulo(f))) else t) & observado]


def _en_orden(texto: str) -> list[str]:
    palabras = (p for p in _normalizar_termino(texto).split() if p not in _VACIAS)
    return ["olor" if p in _OLER else p[:-1] if len(p) > 3 and p.endswith("s") else p for p in palabras]


def _nucleo(texto: str) -> frozenset[str]:
    """Las palabras que distinguen una expresión: «Huele a X» y «Olor a X» dan las mismas."""
    return frozenset(_en_orden(texto))


def _formas(fila: dict) -> set[frozenset[str]]:
    """El núcleo de cada forma del término: «Agua café / color té» son dos."""
    return {_nucleo(forma) for parte in _titulo(fila).split("/")
            for forma in (parte, re.sub(r"\(.*?\)", " ", parte))} - {frozenset()}


def dice_la_expresion(fila: dict, texto: str) -> bool:
    """El texto trae todas las palabras del término, dos o más, y seguidas: «huele a pantano» es «Olor a pantano».
    Sueltas no cuentan: «la temperatura del suelo en el páramo más frío» no dice «El suelo está frío»."""
    palabras = [p for p in _en_orden(texto) if p != "muy" and p not in _RELLENO]
    return any(frozenset(palabras[i:i + len(forma)]) == forma
               for forma in _formas(fila) if len(forma) >= 2 for i in range(len(palabras) - len(forma) + 1))


def _como_se_escribe(llano: str) -> str:
    """«k significa q», «xq»: como se escribe en el chat."""
    return re.sub(r"\b(?:x|p)(?:q|k)\b", "por que", re.sub(r"\b(?:q|k|ke|qe)\b", "que", llano))


def _preguntadas(texto: str) -> list[str]:
    """Las expresiones cuya definición se pide; vacía si no se pide ninguna o no se puede separar
    (en «turba roja, ¿qué significa?» queda antes)."""
    expresiones = []
    for frase in re.split(r"[?¿!¡.;:,]", texto):
        frase = _como_se_escribe(_normalizar_termino(frase))
        pedidas = list(_PIDE_DEFINICION.finditer(frase))
        for pedida, siguiente in zip(pedidas, [*pedidas[1:], None]):
            hasta = siguiente.start() if siguiente else len(frase)
            expresion = _ENVOLTURA.sub("", frase[pedida.end():hasta].strip())
            if len(expresion) <= _MAX_EXPRESION and _nucleo(expresion):
                expresiones.append(expresion)
    return expresiones


def _sin_relleno(expresion: str) -> str:
    """La expresión sin las palabras de relleno del final; la primera palabra nunca se quita."""
    palabras = expresion.split()
    while len(palabras) > 1 and (palabras[-1] in _RELLENO or (len(palabras[-1]) > 5 and palabras[-1].endswith("mente"))):
        palabras.pop()
    return " ".join(palabras)


def _recortes(expresion: str) -> list[str]:
    """La expresión tal cual y, después, quitándole cada vez más de lo que no es el término. Se
    prueban todas, porque lo que se quita puede ser parte de un término."""
    recortes = [expresion]
    for recortar in (partial(_COLA.sub, ""), partial(_CONTEXTO.sub, ""), _sin_relleno,
                     partial(_SUJETO_DEL_OLOR.sub, "")):
        recortes.append(recortar(recortes[-1]))
    return recortes


def _mas_un_adjetivo(termino: frozenset[str], expresion: str) -> bool:
    """La expresión es el término seguido de una sola palabra más («barro morado»)."""
    palabras = expresion.split()
    return (len(palabras) > 1 and palabras[-2] not in _VACIAS and len(_nucleo(expresion) - termino) == 1
            and _nucleo(" ".join(palabras[:-1])) == termino)


def _coincidencia(fila: dict, texto: str, preguntadas: list[str]) -> str:
    """Sin expresión preguntada (una descripción) basta con que la pregunta traiga todas las palabras
    del término. Con ella, es «el mismo» si es esa, y «parecido» solo si está claro que es otra: si el
    término viene entero con palabras que no se sabe qué son, queda en duda."""
    terminos = _formas(fila)
    if not preguntadas:
        return EL_MISMO if any(t <= _nucleo(texto) for t in terminos) else PARECIDO
    recortes = [_recortes(expresion) for expresion in preguntadas]
    if any(_nucleo(recorte) in terminos for varios in recortes for recorte in varios):
        return EL_MISMO
    dudoso = any(t <= _nucleo(varios[-1]) and not _mas_un_adjetivo(t, varios[-1])
                 for t in terminos for varios in recortes)
    return DUDOSO if dudoso else PARECIDO


def _marcar(filas: list[dict], texto: str) -> tuple[list[dict], str]:
    """(filas con su nombre y si son lo preguntado, nota para el modelo). La nota es una
    instrucción: no repite nada de lo que escribió la persona."""
    preguntadas = _preguntadas(texto)
    marcadas = [{**f, "termino": _titulo(f), "coincidencia": _coincidencia(f, texto, preguntadas)} for f in filas]
    marcas = {f["coincidencia"] for f in marcadas}
    if marcas == {EL_MISMO}:
        return marcadas, NOTA
    if DUDOSO in marcas:
        return marcadas, NOTA + NOTA_DUDOSA
    # Con varias preguntadas no se sabe a cuál se parece cada término: no se niega ninguna.
    if len(preguntadas) == 1 and EL_MISMO not in marcas:
        return marcadas, NOTA_NO_ESTA
    return marcadas, NOTA + NOTA_HAY_PARECIDOS


def _nombrado(fila: dict, palabras: set[str], es_definicion: bool) -> bool:
    """La pregunta nombra el término aunque el parecido por significado no llegue al umbral.
    Una expresión de dos o más palabras propias («huela a huevo podrido» → «Olor a huevo
    podrido») cuenta en cualquier pregunta; una sola palabra («¿qué es un páramo?») solo en
    preguntas de definición, para que «mediciones del páramo de Guerrero» no traiga la suya."""
    for parte in _titulo(fila).split("/"):
        propias = {p for p in _normalizar_termino(parte).split() if len(p) >= 4 and p not in PALABRAS_GENERICAS}
        if propias and propias <= palabras and (len(propias) >= 2 or es_definicion):
            return True
    return False


class DiccionarioPrevio(PasoPrevio):
    """Si la pregunta se parece mucho a un término del diccionario de campo, su definición se le
    entrega al modelo desde el principio, como si la hubiera pedido. Dejándolo decidir, ante «¿qué
    es la turba desnuda?» respondía de memoria con una definición propia, aunque el término está
    en el diccionario. Con un umbral alto no se cargan definiciones en preguntas de datos.

    Con `marcar_parecidos`, cada término va marcado como el preguntado o solo parecido: sin eso,
    el modelo definía uno parecido como si fuera el que le preguntaron.

    Con `cercanos_si_describe`, si la persona describe algo que observó y ningún término llega al umbral, entrega
    los más cercanos que hablen de lo mismo (agua, suelo, plantas, olor o aire), o dice que no hay: sin ellos, ante «el agua está verdosa y huele feo» el modelo dijo que no era del proyecto."""

    def __init__(self, tools: ToolRegistry, parecido_minimo: float, max_terminos: int,
                 marcar_parecidos: bool = False, cercanos_si_describe: int = 0) -> None:
        self._cercanos_si_describe = cercanos_si_describe
        self._marcar_parecidos = marcar_parecidos
        self._tools = tools
        self._parecido_minimo = parecido_minimo
        self._max_terminos = max_terminos

    def preparar(self, turno: Turno) -> None:
        if HERRAMIENTA_DICCIONARIO not in {t.name for t in turno.disponibles}:
            return
        resultados, fuentes = self.terminos(turno)
        nota = NOTA
        if resultados and self._marcar_parecidos:
            resultados, nota = _marcar(resultados, turno.texto)
        elif not resultados:
            if not self._describe_una_observacion(turno):
                return
            resultados, fuentes = self._los_mas_cercanos(turno)
            nota = NOTA_CERCANOS if resultados else NOTA_SIN_CERCANOS
            if resultados and self._marcar_parecidos and _preguntadas(turno.texto):
                nota = NOTA_NO_ESTA  # pregunta qué significa una expresión: no cuenta algo que vio
        llamada = ToolCall(name=HERRAMIENTA_DICCIONARIO, arguments={"texto": turno.texto})
        turno.mensajes.append(Message(role="assistant", text="", tool_calls=[llamada]))
        turno.agregar_resultado(llamada, {"resultados": resultados, "nota": nota})
        turno.herramientas_usadas.append(HERRAMIENTA_DICCIONARIO)
        turno.fuentes.extend(fuentes)

    def _describe_una_observacion(self, turno: Turno) -> bool:
        """Si cuenta algo que observó y «campo» es el tema más probable. Con la búsqueda caída no se sabe qué hay."""
        temas = turno.clasificacion.temas if turno.clasificacion else {}
        return bool(self._cercanos_si_describe and turno.busqueda_diccionario and TEMA_CAMPO in turno.temas
                    and max(temas, key=temas.get) == TEMA_CAMPO
                    and _DESCRIBE.search(_normalizar_termino(turno.texto)))

    def _los_mas_cercanos(self, turno: Turno) -> tuple[list[dict], list[dict]]:
        """Los más parecidos que hablan de lo mismo que la persona observó."""
        busqueda = turno.busqueda_diccionario or {}
        filas = _de_lo_mismo(busqueda.get("resultados") or [], turno.texto)[:self._cercanos_si_describe]
        elegidas = {f.get("source") for f in filas}
        logger.info("DICCIONARIO PREVIO, cercanos %s", [(r.get("source"), round(r.get("score", 0), 3)) for r in filas])
        return ([{**f, "termino": _titulo(f), "coincidencia": PARECIDO} for f in filas],
                [f for f in busqueda.get("sources") or [] if f.get("source") in elegidas])

    def terminos(self, turno: Turno) -> tuple[list[dict], list[dict]]:
        """(términos que nombra la pregunta, sus fuentes). Busca una sola vez por pregunta: lo que
        trajo la búsqueda queda en el turno para quien lo necesite después."""
        if turno.busqueda_diccionario is None:
            try:
                turno.busqueda_diccionario = self._tools.call_tool(HERRAMIENTA_DICCIONARIO, {"texto": turno.texto})
            except Exception:  # sin diccionario la pregunta se atiende igual
                logger.exception("DICCIONARIO PREVIO falló")
                turno.busqueda_diccionario = {}
        resultados = self._cercanos(turno.texto, turno.busqueda_diccionario.get("resultados"))
        if not resultados:
            return [], []
        turno.hay_terminos = True
        logger.info("DICCIONARIO PREVIO %s", [(r.get("source"), round(r.get("score", 0), 3)) for r in resultados])
        return resultados, self._cercanos(turno.texto, turno.busqueda_diccionario.get("sources"))

    def _cercanos(self, texto: str, filas: list[dict] | None) -> list[dict]:
        pregunta = _normalizar_termino(texto)
        palabras = set(pregunta.split())
        # Solo en preguntas de definición: en «mediciones del páramo de Guerrero»
        # nombrar «páramo» no pide su definición.
        es_definicion = bool(re.search(r"\b(que (es|son|significa|quiere decir)|define|definicion|significado)\b",
                                       pregunta))
        return [f for f in filas or [] if f.get("score", 0) >= self._parecido_minimo
                or _nombrado(f, palabras, es_definicion)
                # Con una sola palabra propia («pantano», «viva») _nombrado no la reconoce fuera de una definición.
                or (self._marcar_parecidos and dice_la_expresion(f, texto))][:self._max_terminos]
