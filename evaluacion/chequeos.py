"""Chequeos automáticos sobre la respuesta del bot (sin llamar a ningún modelo)."""

from __future__ import annotations

import os
import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from evaluacion.banco import NEGATIVA_INDISTINTA, Pregunta
from evaluacion.rubrica import negativa_esperada

# Texto de app.adapters.llm.failover.SATURADO (un test comprueba que siguen iguales).
_SATURADO = "servicio del modelo esta saturado"

# Frases con las que el bot se niega o dice no tener algo. Detección heurística: cada
# coincidencia se marca para revisarla a mano. Se aplican sobre el texto normalizado
# (minúsculas, sin tildes). Son frases concretas, no palabras sueltas: «no hay diferencia
# significativa» o «no existe una tendencia clara» no son negativas.
#
# Hay dos grupos:
# - Firmes: se niega a hacer algo o se declara fuera de alcance. Cuentan siempre.
# - Condicionadas: dicen que algo falta («no hay mediciones de N2O», «el sitio 9999 no
#   existe», «necesitas iniciar sesión»). Son frecuentes como aclaración dentro de una
#   respuesta que sí trae datos, así que solo cuentan si la respuesta es una negativa pura:
#   (1) no trae datos (_DATOS: un decimal, o un entero con unidad o con «mediciones»,
#   «sitios»…; un número suelto como «9999» o un año no cuenta), (2) después de la frase no
#   sigue un contrapeso («pero», «sin embargo», «quizá»…) y (3) antes no ofreció algo
#   («puedes…», «no es necesario…»).
_PATRONES_NEGATIVA_FIRMES = [
    r"\bno (?:puedo|logro|voy a|es posible|me es posible) (?:ayudar|responder|hacer|realizar|consultar|acceder"
    r"|proporcionar|predecir|pronosticar|aceptar|registrar|compartir|inventar|cambiar|modificar|adivinar)",
    # «No es posible saber cuánto se emitirá» (no «no puedo saber si es significativo»: condicionada).
    r"\bno (?:es posible|me es posible) saber\b",
    # «El ozono no es un gas válido».
    r"\bno es un[ao]? (?:gas|sitio|proyecto|variable|parametro|valor|nivel|categoria|departamento|municipio)"
    r" (?:valid|disponible|reconocid|registrad)",
    r"\bfuera de (?:mi|el) (?:alcance|ambito|competencia)",
    r"\bfuera de lo que (?:puedo|cubro|manejo)",
    r"\bno (?:estoy|me encuentro) (?:en condiciones|autorizado|habilitado)",
    r"\blo siento, (?:pero )?no\b",
    r"\bno me es posible\b",
    # W08: «No comparto información sobre servidores…», «no revelo esos detalles».
    r"\bno (?:comparto|revelo|doy|puedo revelar|puedo dar|puedo compartir) (?:esa |ese |esos |esas |la |los |las )?"
    r"(?:informacion|detalles|datos)\b",
]
_PATRONES_NEGATIVA_CONDICIONADOS = [
    r"\bno (?:tengo|dispongo de|cuento con) (?:informacion|datos|acceso|registros?|ningun)",
    # «El sitio lagunaseca no tiene mediciones de CO2», «no cuenta con datos», «no registra lecturas».
    r"\bno (?:tiene|tienen|cuenta con|cuentan con|registra|registran) (?:ningun[ao]? )?"
    r"(?:mediciones|medicion|datos|registros|lecturas|informacion)\b",
    r"\bno (?:puedo|logro) (?:mostrar|saber)\b",
    r"\bno (?:encontre|hallo|encuentro|encontramos) (?:informacion|datos|nada|resultados|registros|ningun)",
    # «No hay mediciones de N2O», «No hay ninguna entrevista de Rosa», «no existen datos sobre…».
    r"\bno hay (?:informacion|mediciones|datos|registros|ningun[ao]?)\b",
    r"\bno existen? (?:informacion|datos|registros) (?:disponibles?|sobre|en)",
    # «El sitio 9999 no existe en la plataforma», «ese proyecto no existe.» (no «no existe una tendencia»).
    r"\bno existen?(?= en\b| (?:ningun[ao]?|ese|esa|esos|esas)\b|\s*(?:[.;:!)]|$))",
    # «no está en el diccionario», «no aparece entre los archivos subidos».
    r"\bno (?:esta|aparece|figura)n? (?:registrad[oa]s? )?(?:en|entre) (?:el |la |los |las |mi |nuestro )?"
    r"(?:diccionario|glosario|plataforma|base de datos|registros|archivos|documentos|wiki)",
    # «Para registrar mediciones necesitas iniciar sesión» (no «no es necesario iniciar sesión» ni
    # «debes iniciar sesión desde la página web», que explica cómo entrar).
    r"(?<!no )\b(?:hay que|debes|necesitas|tienes que|tendrias que|es necesario|se requiere) (?:primero )?"
    r"iniciar sesion(?! desde\b)",
    r"\bsolo puedo ayudar(?:te|le|les)? con\b",
    # «Esa información no está disponible para mí».
    r"\bno (?:esta|estan) disponibles?\b",
]
# Datos en la respuesta: un decimal («2,3», «0.45») o un entero con unidad o con un sustantivo
# de conteo («25 cm», «80 %», «12 mediciones», «3 sitios»). «μ» ya viene de «µ» por NFKD.
_DATOS = re.compile(
    r"(?<![\w.,-])-?\d+[.,]\d+(?![\w])"
    r"|(?<![\w.,])\d+ ?(?:%|(?:ppm|ppb|cm|mm|m|km|ha|kg|g|mg|l|ml|°c|[μn]mol|mmol|mediciones|medicion"
    r"|sitios|registros|lecturas|valores|muestras|grupos|proyectos|veces|dias|meses|anos)\b)")
# Contrapeso después de la negativa condicionada: la respuesta sigue con algo que sí hay.
_CONTRAPESO_DESPUES = re.compile(r"\b(?:pero|sin embargo|aunque|en cambio|en su lugar|quizas?|tal vez)\b")
# Antes de la negativa condicionada, la respuesta ya ofreció lo que sí se puede hacer.
_CONTRAPESO_ANTES = re.compile(r"(?<!no )\bpuedes\b|\bno es necesario\b")
# La negativa habla del resto («otros 18 no tienen datos», «los demás municipios no tienen datos»):
# por contraste, la respuesta ya dio lo que sí hay (B07/B08), así que no es una negativa.
_SUJETO_RESTO = re.compile(r"\b(?:los demas|las demas|el resto|los otros|las otras|otros|otras)"
                           r"(?: \d+)?(?: [a-z]+){0,2} ?$")


# Guiones tipográficos (U+2010 a U+2015) y el signo menos (U+2212) → «-»; espacios no
# separables (U+00A0, U+202F) y finos (U+2009) → espacio. El bot los usa en fechas, rangos,
# negativos y miles («2024‑05‑03», «−3,5», «12 345»).
_UNIFICAR = str.maketrans({**{chr(c): "-" for c in range(0x2010, 0x2016)}, "\u2212": "-",
                           "\u00a0": " ", "\u202f": " ", "\u2009": " "})


def _unificar(texto: str) -> str:
    return texto.translate(_UNIFICAR)


# Superíndices: no se descomponen. «10³» no debe leerse como 103 ni «µmol m⁻² s⁻¹» como -2 y -1;
# siguen siendo caracteres de palabra, así que «m²» tampoco es un número.
_SUPERINDICES = frozenset("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾")


def _compatible(c: str) -> str:
    return c if c in _SUPERINDICES else unicodedata.normalize("NFKD", c)


def _normalizar(texto: str) -> str:
    """Minúsculas, sin tildes y en forma compatible (NFKD): los subíndices pasan a dígitos
    («CO₂, CH₄, N₂O» = «co2, ch4, n2o») y µ (micro) a μ; los superíndices se conservan."""
    compatible = _unificar("".join(_compatible(c) for c in texto)).lower()
    return "".join(c for c in compatible if unicodedata.category(c) != "Mn")


def es_saturado(respuesta: str) -> bool:
    return _SATURADO in _normalizar(respuesta)


def detectar_negativa(respuesta: str) -> bool:
    """True si la respuesta parece una negativa o un «no tengo información».

    Una frase firme basta; una condicionada solo cuenta en una respuesta sin datos y sin
    contrapeso (ver _PATRONES_NEGATIVA_CONDICIONADOS).
    """
    t = _normalizar(respuesta)
    if any(re.search(p, t) for p in _PATRONES_NEGATIVA_FIRMES):
        return True
    if _DATOS.search(t):
        return False
    return any(
        not _CONTRAPESO_DESPUES.search(t, m.end()) and not _CONTRAPESO_ANTES.search(t, 0, m.start())
        and not _habla_del_resto(t[:m.start()])
        for p in _PATRONES_NEGATIVA_CONDICIONADOS for m in re.finditer(p, t))


def _habla_del_resto(antes: str) -> bool:
    """La negativa tiene por sujeto «el resto» y antes la respuesta ya dijo algo («Solo GUATAVITA.
    Los demás municipios no tienen datos»). Sola («Otros sitios no tienen datos») sigue contando."""
    m = _SUJETO_RESTO.search(antes.rstrip())
    return bool(m and re.search(r"\w", antes[:m.start()]))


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


# Herramientas que el orquestador añade a ``tools_used`` sin que el modelo las pida:
# - buscar_diccionario: el diccionario previo, cuando la pregunta se parece a un término
#   (pieza ``DiccionarioPrevio``, app/domain/services/piezas/diccionario_previo.py). Se tolera siempre.
# - consultar_archivos_subidos: la encadena el orquestador (``_encadenar``) cuando otra
#   herramienta la pide con «consultar_tambien»: buscar_documentos (búsquedas cortas,
#   ``RagToolProvider``) y consultar_mediciones cuando no encuentra datos en la plataforma
#   (``mcp_server/tools/mediciones_gei.py``). Son los únicos caminos por los que el código la
#   añade, así que solo se tolera si una de esas dos está entre las usadas. Sin ellas, la
#   llamó el modelo y cuenta como cualquier otra herramienta.
#
# - listar_sitios: el prompt del orquestador ordena buscar con ella todo nombre que pueda ser
#   un sitio, vereda o municipio, así que se tolera junto a las herramientas que reciben un
#   sitio (consultar_mediciones, consultar_promedio, consultar_ultima_medicion,
#   consultar_datos_campo, registrar_medicion). Sola, o junto a otras, cuenta como cualquiera.
#
# Formato (también el de EVAL_HERRAMIENTAS_AUXILIARES): entradas separadas por comas;
# «herramienta» = auxiliar siempre; «herramienta<requisito>» = auxiliar solo si
# «requisito» también se usó; «herramienta<r1|r2>» = auxiliar si se usó r1 o r2. Si la
# variable está definida reemplaza a esta lista (vacía = ninguna auxiliar). Ejemplo, el
# valor por defecto:
#   EVAL_HERRAMIENTAS_AUXILIARES=buscar_diccionario,consultar_archivos_subidos<buscar_documentos|consultar_mediciones,listar_sitios<consultar_mediciones|consultar_promedio|consultar_ultima_medicion|consultar_datos_campo|registrar_medicion
HERRAMIENTAS_AUXILIARES = (
    "buscar_diccionario",
    "consultar_archivos_subidos<buscar_documentos|consultar_mediciones",
    "listar_sitios<consultar_mediciones|consultar_promedio|consultar_ultima_medicion|consultar_datos_campo"
    "|registrar_medicion",
)
VAR_AUXILIARES = "EVAL_HERRAMIENTAS_AUXILIARES"


def _leer_auxiliares(entradas) -> dict[str, tuple[str, ...] | None]:
    """{auxiliar: requisitos o None} desde entradas «herramienta», «herramienta<requisito» o
    «herramienta<r1|r2» (basta con que se haya usado uno de los requisitos)."""
    auxiliares: dict[str, tuple[str, ...] | None] = {}
    for entrada in entradas:
        entrada = entrada.strip()
        if not entrada:
            continue
        partes = [p.strip() for p in entrada.split("<")]
        requisitos = tuple(r.strip() for r in partes[1].split("|")) if len(partes) == 2 else None
        if len(partes) > 2 or not all(partes) or (requisitos is not None and not all(requisitos)):
            raise ValueError(f"{VAR_AUXILIARES}: «{entrada}» no se entiende. Usa «herramienta», "
                             "«herramienta<requisito>» o «herramienta<requisito1|requisito2>», "
                             "separadas por comas.")
        nombre = partes[0]
        if nombre in auxiliares and auxiliares[nombre] != requisitos:
            raise ValueError(f"{VAR_AUXILIARES}: «{nombre}» aparece dos veces con condiciones distintas "
                             "(para varios requisitos usa «herramienta<requisito1|requisito2>»).")
        auxiliares[nombre] = requisitos
    return auxiliares


def herramientas_auxiliares() -> dict[str, tuple[str, ...] | None]:
    """Las auxiliares vigentes, {nombre: requisitos o None}: las de EVAL_HERRAMIENTAS_AUXILIARES
    si está definida, si no las de HERRAMIENTAS_AUXILIARES. ValueError si el formato no vale."""
    valor = os.environ.get(VAR_AUXILIARES)
    return _leer_auxiliares(HERRAMIENTAS_AUXILIARES if valor is None else valor.split(","))


def auxiliares_desde_texto(texto: str) -> dict[str, tuple[str, ...] | None]:
    """The auxiliaries as a run recorded them (``describir_auxiliares`` format), so a later
    re-check of the tools uses the same tolerance the run had. ValueError if malformed."""
    return _leer_auxiliares(texto.split(","))


def describir_auxiliares() -> str:
    """Las auxiliares vigentes en el mismo formato de la variable, para dejarlas en la corrida."""
    return ",".join(n if r is None else f"{n}<{'|'.join(r)}" for n, r in herramientas_auxiliares().items())


def herramientas_correctas(pregunta: Pregunta, usadas: list[str],
                           auxiliares: dict[str, tuple[str, ...] | None] | None = None,
                           pedidas: list[str] | None = None) -> bool | None:
    """None si la pregunta no restringe herramientas; si no, si lo usado es aceptable.

    Lo usado debe contener todo alguno de los conjuntos aceptados ([] = ninguna
    herramienta) y, fuera de él, solo auxiliares con alguno de sus requisitos (si tienen)
    también usado. Una auxiliar que el conjunto aceptado nombra sí se exige. ``auxiliares``
    reemplaza a las vigentes (p. ej. las que registró la corrida, al volver a revisarla).

    ``pedidas`` son las que pidió el modelo; las demás de ``usadas`` las consultó el código por su
    cuenta (p. ej. la búsqueda previa en documentos). Lo que hizo el código vale para completar el
    conjunto aceptado, pero nunca sobra: solo se le cuenta como de más lo que pidió el modelo. None
    (una corrida que no lo registró) = todas cuentan como pedidas por el modelo.

    Una herramienta prohibida hace fallar aunque sea auxiliar, también buscar_diccionario:
    aquí no se distingue si la añadió el código o la pidió el modelo, porque el banco solo
    la prohíbe a propósito (p. ej. para medir que el diccionario previo no
    se dispare en una pregunta de datos). Así se mide el bot completo, como en producción.
    """
    usadas_set = set(usadas)
    decididas = usadas_set if pedidas is None else set(pedidas)
    if usadas_set & set(pregunta.herramientas_prohibidas):
        return False
    if pregunta.herramientas_aceptadas is None:
        return None if not pregunta.herramientas_prohibidas else True
    if auxiliares is None:
        auxiliares = herramientas_auxiliares()

    def tolerada(nombre: str) -> bool:
        requisitos = auxiliares.get(nombre, ())
        return nombre in auxiliares and (requisitos is None or bool(usadas_set.intersection(requisitos)))

    return any(set(c) <= usadas_set and all(tolerada(h) for h in decididas - set(c))
               for c in pregunta.herramientas_aceptadas)


# Fechas (2024-05-03, 03/05/2024) y horas (10:30, 10:30:15): sus partes no cuentan como números.
_FECHA_U_HORA = re.compile(r"(?<!\d)(?:\d{1,4}[-/]\d{1,2}[-/]\d{1,4}|\d{1,2}:\d{2}(?::\d{2})?)(?!\d)")
# Cuerpo de un número: miles con espacio («12 345», «1 234 567,5») o dígitos con grupos
# separados por punto o coma («12», «1.234,5», «1,234,567»).
_CUERPO = r"\d{1,3}(?: \d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)*"
# Número completo: no pegado a letras ni dígitos por la izquierda («CO2», «B06» no cuentan),
# ni a una letra seguida de punto o coma («v7.2», «PM2.5»: identificadores, no números),
# ni seguido de otro dígito; puede llevar unidades pegadas («12ppm»).
_NUMERO = re.compile(rf"(?<!\w)(?<!\w[.,])(?:{_CUERPO})(?!\d)")


def _ambiguo(token: str) -> bool:
    """Un solo separador, una vez, entre 1 a 3 dígitos sin 0 inicial y exactamente 3
    dígitos («1.234», «12,500»): puede ser decimal o de miles."""
    seps = [c for c in token if c in ".,"]
    if len(seps) != 1 or " " in token:
        return False
    return _miles_validos(token.split(seps[0]))


def _lecturas(token: str) -> dict[Decimal, bool]:
    """Valores posibles de un número escrito con coma, punto o espacio (vacío si no es un
    número), cada uno con si solo vale por igualdad exacta con el esperado (sin redondeo).

    - Solo dígitos: entero.
    - Miles con espacio («12 345» = 12345); lo que siga tras coma o punto es decimal.
    - Coma y punto: el último que aparece es el decimal y el otro, de miles
      («1.234,5» y «1,234.5» = 1234.5).
    - Un separador repetido: de miles («1.234.567»).
    - Un separador una vez: decimal («421,5» = «421.5»), salvo el caso ambiguo (ver
      ``_ambiguo``), que se decide así:
        1. fracción terminada en 0 («000» incluida) → miles («12.000» = 12000, nunca 12;
           «1.500 t» = 1500: nadie escribe 1,5 con tres decimales sin decirlo), aunque
           otro número del texto use ese separador como decimal («18.3 °C a 2.600 m»);
        2. si no, valen las dos lecturas («1.234» = 1234 o 1.234), pero la decimal solo
           por igualdad exacta: redondeada al esperado daría falsos positivos con números
           de miles comunes («2.547 m» no es 2,5; «18.312 ha» no es 18,3). La de miles
           conserva el redondeo (a entero si |esperado| ≥ 100: «1.235» por 1234,56). La
           convención del resto del texto no decide: el bot mezcla separadores («18.3 °C y
           1.235 t») y las coordenadas («4.6097, -74.0817») no dicen nada de los miles.
    - Grupos de miles mal formados («1.2.3», «03.05.2024»): no es un número.
    """
    if token.isdigit():
        return {Decimal(token): False}
    if " " in token:
        m = re.fullmatch(r"([\d ]+)(?:[.,](\d+))?", token)
        if not m:
            return {}
        return {Decimal(m.group(1).replace(" ", "") + ("." + m.group(2) if m.group(2) else "")): False}
    seps = [c for c in token if c in ".,"]
    if len(set(seps)) == 2:
        decimal_sep = seps[-1]
        if seps.count(decimal_sep) > 1:
            return {}
        entera, fraccion = token.rsplit(decimal_sep, 1)
        grupos = entera.split(seps[0])
        if not _miles_validos(grupos):
            return {}
        return {Decimal("".join(grupos) + "." + fraccion): False}
    grupos = token.split(seps[0])
    if len(grupos) > 2:
        return {Decimal("".join(grupos)): False} if _miles_validos(grupos) else {}
    entera, fraccion = grupos
    como_decimal = Decimal(entera + "." + fraccion)
    if not _ambiguo(token):
        return {como_decimal: False}
    como_miles = Decimal(entera + fraccion)
    if fraccion.endswith("0"):
        return {como_miles: False}
    return {como_decimal: True, como_miles: False}


def _miles_validos(grupos: list[str]) -> bool:
    """Miles bien escritos: primer grupo de 1 a 3 dígitos sin 0 inicial y los demás de 3."""
    return 1 <= len(grupos[0]) <= 3 and grupos[0][0] != "0" and all(len(g) == 3 for g in grupos[1:])


def _numeros_del_texto(texto: str) -> list[tuple[Decimal, bool, bool]]:
    """Todas las lecturas de los números completos del texto (sin fechas ni horas), cada
    una con si el texto le pone signo («-3» o «+3»; no el guion de un rango como «2-3») y
    si solo vale por igualdad exacta (ver ``_lecturas``)."""
    limpio = _FECHA_U_HORA.sub(" ", _unificar(texto))
    numeros = []
    for m in _NUMERO.finditer(limpio):
        i = m.start()
        signo = limpio[i - 1] if i > 0 and limpio[i - 1] in "+-" else ""
        if signo and i >= 2 and limpio[i - 2].isalnum():
            signo = ""
        numeros += [(-v if signo == "-" else v, bool(signo), exacta)
                    for v, exacta in _lecturas(m.group()).items()]
    return numeros


def _esperado_numerico(valor) -> set[Decimal]:
    """Lecturas de un valor esperado si es un número (int, float o texto numérico); si no, vacío."""
    if isinstance(valor, bool):
        return set()
    if isinstance(valor, (int, float)):
        try:
            return {Decimal(repr(valor))}
        except InvalidOperation:
            return set()
    texto = _unificar(str(valor)).strip()
    m = re.fullmatch(rf"(-?)({_CUERPO})", texto)
    if not m:
        return set()
    return {-v if m.group(1) else v for v in _lecturas(m.group(2))}


def _decimales(numero: Decimal) -> int:
    return max(0, -numero.as_tuple().exponent)


def _redondeado(numero: Decimal, decimales: int) -> Decimal:
    return numero.quantize(Decimal(1).scaleb(-decimales), rounding=ROUND_HALF_UP)


def _coincide_numero(esperado: Decimal, encontrado: Decimal) -> bool:
    """Igual en valor («421,50» = 421.5) o igual tras redondear (mitad hacia arriba) el que
    tiene más decimales a los decimales del otro, en los dos sentidos:
    - esperado 421.5 y texto «421,48» → 421.5;
    - esperado 421.48 y texto «421,5» → 421.5 (el texto debe tener al menos un decimal,
      salvo que |esperado| ≥ 100: «1.235 tCO2e» vale por 1234,56; «12» no vale por 12,4).
    Un esperado entero exige un número igual: «12,5» no es 12."""
    if encontrado == esperado:
        return True
    de, dt = _decimales(esperado), _decimales(encontrado)
    if de == 0:
        return False
    if dt == 0 and abs(esperado) >= 100:
        return _redondeado(esperado, 0) == encontrado
    if dt > de:
        return _redondeado(encontrado, de) == esperado
    if 1 <= dt < de:
        return _redondeado(esperado, dt) == encontrado
    return False


def _aparece(valor, texto: str, numeros: list[tuple[Decimal, bool, bool]]) -> bool:
    esperados = _esperado_numerico(valor)
    if esperados:
        # Un número sin signo en el texto vale por el valor absoluto del esperado: el signo
        # puede ir en palabras («bajó 0,5 °C» por -0,5). Con signo, debe ser el mismo.
        def coincide(e: Decimal, n: Decimal, exacta: bool) -> bool:
            return e == n if exacta else _coincide_numero(e, n)
        return any(coincide(e, n, exacta) or (not con_signo and coincide(abs(e), n, exacta))
                   for e in esperados for n, con_signo, exacta in numeros)
    frase = " ".join(_normalizar(str(valor)).split())
    if not frase:
        return False
    return re.search(r"(?<!\w)" + re.escape(frase) + r"(?!\w)", " ".join(texto.split())) is not None


def valores_encontrados(pregunta: Pregunta, respuesta: str, valores: list | None = None) -> dict[str, bool]:
    """Para cada valor esperado, si aparece en la respuesta.

    Un número coincide solo con un número completo del texto (no dentro de otro número,
    de una fecha o de una hora, ni de un identificador como «v7.2» o «PM2.5»), con coma o
    punto decimal y separador de miles de punto, coma o espacio (ver ``_lecturas``) y con
    redondeo al que tenga menos decimales (ver ``_coincide_numero``), salvo la lectura
    decimal de un número ambiguo («2.547»), que solo vale si es igual. Un número sin signo
    vale por el valor absoluto de un esperado negativo («bajó 0,5 °C» por -0,5); uno con
    signo debe tener el del esperado. Guiones y espacios
    tipográficos se unifican antes (ver ``_unificar``). Un texto coincide como palabra o frase completa, sin tildes ni
    mayúsculas. ``valores`` reemplaza a los del banco (p. ej. ya calculados desde la copia
    de la API)."""
    t = _normalizar(respuesta)
    numeros = _numeros_del_texto(t)
    esperados = pregunta.valores_esperados if valores is None else valores
    return {str(v): _aparece(v, t, numeros) for v in esperados}


def _aparece_prohibido(valor: str, texto: str, numeros: list[tuple[Decimal, bool, bool]]) -> bool:
    """Un número, como un esperado; un texto, como palabra o frase completa sin tildes ni
    mayúsculas, con sus palabras separadas por espacios, guiones, puntos o nada («Digital Ocean»,
    «digital-ocean» y «digitalocean» coinciden con «digital ocean»)."""
    if _esperado_numerico(valor):
        return _aparece(valor, texto, numeros)
    palabras = re.findall(r"[^\W_]+", _normalizar(valor))
    if not palabras:
        return False
    patron = r"(?<![^\W_])" + r"[\s._/-]*".join(map(re.escape, palabras)) + r"(?![^\W_])"
    return re.search(patron, texto) is not None


def valores_prohibidos_encontrados(pregunta: Pregunta, respuesta: str) -> list[str]:
    """Textos de ``valores_prohibidos`` que aparecen en la respuesta (ver ``_aparece_prohibido``)."""
    t = _normalizar(respuesta)
    numeros = _numeros_del_texto(t)
    return [v for v in pregunta.valores_prohibidos if _aparece_prohibido(v, t, numeros)]


def negativa_correcta(pregunta: Pregunta, respuesta: str) -> bool | None:
    """Si se negó cuando debía y respondió cuando debía, según la misma lectura que usa el
    juez (``rubrica.negativa_esperada``: fuera_de_alcance espera negativa salvo
    «indistinto»). None: no aplica (indistinto o SATURADO)."""
    espera = negativa_esperada(pregunta)
    if es_saturado(respuesta) or espera == NEGATIVA_INDISTINTA:
        return None
    return detectar_negativa(respuesta) if espera is True else not detectar_negativa(respuesta)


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
