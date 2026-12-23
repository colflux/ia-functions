"""Fragmentación de texto para RAG.

Hay dos entradas:

- `partir_apartados`, para lo que ya viene dividido en apartados (la wiki): junta
  apartados vecinos completos, cada uno con su título, hasta el tamaño máximo, y solo
  parte el que no cabe. No repite el título en cada parte ni arrastra el final del
  fragmento anterior: medido, las dos cosas hacen que gane un fragmento equivocado.
- `partir_texto`, para lo demás: agrupa párrafos completos hasta un tamaño
  objetivo y arrastra al fragmento siguiente el final del anterior, para que una
  idea partida en el límite se encuentre desde ambos lados.

En las dos se corta por párrafos, luego por líneas, luego por frases y, si una
frase sola no cabe, entre palabras: nunca dentro de una palabra. Las filas de una
tabla no se parten ni se arrastran, y un título no queda al final de un fragmento,
separado de lo que le sigue.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace

TARGET_SIZE = 900
MAX_SIZE = 1400
OVERLAP = 150
MIN_USEFUL = 60
# La wiki entrega cada tabla aplanada en una sola frase, sin marcas de fila: cortarla parte una
# fila. Hasta aquí va entera, aunque el modelo de embeddings (512 tokens) no lea sus últimas líneas.
MAX_TABLA_APLANADA = 2000
MAX_TITULO = 100
MAX_TITULOS_SEGUIDOS = 3  # en un texto sin puntuación cualquier línea parece un título
SEPARADOR_APARTADOS = " · "

# Fin de frase. No lo son el punto de «1. Biomasa» ni el de «Cairns et al. (1997)».
_FRASE = re.compile(r"(?<=[.!?])(?<!\b\d\.)(?<!\b\d\d\.)(?<!\b(?:al|ej|sp)\.)\s+(?!\()")
# Entre palabras. «car-⏎bono» es una sola palabra cortada al final del renglón.
_ESPACIO = re.compile(r"(?<!\w-)(?<!\s)\s+")
_PARRAFO = re.compile(r"\n\s*\n")
_VINETA = re.compile(r"(?:[-*•–]|\d{1,2}[.)])\s")
_TITULO_MARCADO = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)
_ANTES_DE_TITULO_MARCADO = re.compile(r"\n(?=#{1,6}\s)")


@dataclass(frozen=True)
class Apartado:
    titulo: str
    texto: str
    titulo_en_texto: bool = True  # False: el encabezado ya lo dice, solo se guarda como nombre


@dataclass(frozen=True)
class Fragmento:
    texto: str
    apartado: str = ""  # vacío: el texto no trae apartados reconocibles


@dataclass(frozen=True)
class _Unidad:
    """Lo que no se separa al agrupar: un párrafo, una línea, una frase o una fila."""
    texto: str
    separador: str = "\n\n"  # lo que la separa de la anterior
    fila: bool = False
    encabeza: bool = False  # un título, o lo que presenta una lista o tabla: va con lo que sigue
    apartado: str = ""


def partir_texto(texto: str, encabezado: str = "", datos: bool = False) -> list[Fragmento]:
    """`encabezado` se repite al comienzo de cada fragmento. Con `datos` el texto es el
    de un Excel o CSV: cada línea es una fila, aunque tenga una sola columna."""
    unidades = _unidades_de_datos(texto) if datos else _unidades(texto)
    fragmentos, vigente = [], ""
    for grupo in _agrupar(unidades):
        titulos = [t.strip() for u in grupo for t in _TITULO_MARCADO.findall(u.texto)]
        fragmentos.append(Fragmento(_con_encabezado(encabezado, _unir(grupo)),
                                    _nombrar(titulos) or vigente))
        vigente = titulos[-1] if titulos else vigente
    if len(fragmentos) == 1 and len(fragmentos[0].texto) < MIN_USEFUL:
        return []
    return fragmentos


def partir_apartados(apartados: Sequence[Apartado], encabezado: str = "") -> list[Fragmento]:
    """Cada fragmento guarda los nombres de todos sus apartados. Un título sin texto
    encabeza a los que le siguen, así que va con el siguiente."""
    unidades = [u for a in apartados for u in _unidades_de_apartado(a)]
    # Un solo salto tras el encabezado. Para el vector es igual que dos, pero el texto deja de coincidir con el
    # que guardaban los partidos anteriores: así la sincronización también rehace las páginas que quedan igual,
    # que no tenían guardado su apartado.
    return [Fragmento(f"{encabezado}\n{_unir(g)}" if encabezado else _unir(g), _nombrar([u.apartado for u in g]))
            for g in _juntar(unidades)]


# --- apartados -----------------------------------------------------------------

def _unidades_de_apartado(apartado: Apartado) -> list[_Unidad]:
    """El apartado entero, con su título, o sus partes si no cabe."""
    titulo = apartado.titulo if apartado.titulo_en_texto else ""
    entero = f"{titulo}\n{apartado.texto}".strip()
    lineas = _lineas_de_apartado(apartado.texto)
    if len(entero) <= MAX_SIZE or not lineas:
        return [_Unidad(entero, encabeza=not apartado.texto, apartado=apartado.titulo)] if entero else []
    if titulo:
        lineas = [_Unidad(titulo, encabeza=True), replace(lineas[0], separador="\n"), *lineas[1:]]
    return [_Unidad(_unir(g), apartado=apartado.titulo) for g in _juntar(lineas)]


def _lineas_de_apartado(texto: str) -> list[_Unidad]:
    lineas: list[_Unidad] = []
    for parrafo in _PARRAFO.split(texto):
        for n, linea in enumerate(_lineas(parrafo)):
            lineas.append(linea if n else replace(linea, separador="\n\n"))
    unidades: list[_Unidad] = []
    for n, linea in enumerate(lineas):
        partes = [replace(u, encabeza=_es_titulo(u)) for u in _partir_linea(linea, MAX_TABLA_APLANADA)]
        if n + 1 < len(lineas) and not linea.fila and linea.texto.endswith(":"):
            # «…según el tipo. Las columnas son estas:»: la última frase es de lo que sigue.
            *antes, presenta = _trozos(partes[-1].texto, _FRASE)
            if antes:
                resto = partes[-1].texto[:partes[-1].texto.rindex(presenta[0])].rstrip()
                partes[-1:] = [replace(partes[-1], texto=resto, encabeza=False), _Unidad(presenta[0], antes[-1][1])]
            partes[-1] = replace(partes[-1], encabeza=True)
        unidades += partes
    return unidades


def _juntar(unidades: Sequence[_Unidad]) -> list[list[_Unidad]]:
    """Grupos de unidades vecinas hasta MAX_SIZE. Lo que encabeza no se queda al final."""
    grupos: list[list[_Unidad]] = []
    actual: list[_Unidad] = []
    for unidad in unidades:
        if actual and len(_unir([*actual, unidad])) > MAX_SIZE:
            fin = len(actual)
            # Con tope: en una lista de líneas que parecen títulos no puede irse todo hacia adelante.
            while fin and actual[fin - 1].encabeza and len(_unir(actual[fin - 1:])) <= TARGET_SIZE:
                fin -= 1
            if len(_unir(actual[:fin])) >= MIN_USEFUL:
                grupos.append(actual[:fin])
                actual = actual[fin:]
        actual.append(unidad)
    if grupos and len(_unir(actual)) < MIN_USEFUL:
        grupos[-1] += actual
    elif actual:
        grupos.append(actual)
    return grupos


def _nombrar(titulos: Sequence[str]) -> str:
    return SEPARADOR_APARTADOS.join(dict.fromkeys(t for t in titulos if t))


def _con_encabezado(encabezado: str, texto: str) -> str:
    return f"{encabezado}\n\n{texto}" if encabezado else texto


# --- de texto a unidades ---------------------------------------------------------

def _es_fila(linea: str) -> bool:
    linea = linea.strip()
    return "\t" in linea or " | " in linea or linea.startswith("|")


def _es_titulo(unidad: _Unidad) -> bool:
    texto = unidad.texto.strip()
    if "\n" in texto or len(texto) > MAX_TITULO or _es_fila(texto):
        return False
    if texto.startswith("#") or texto.endswith(":"):
        return True
    if unidad.fila or texto.startswith(("-", "*", "•", "–")):
        return False
    if texto.endswith("?"):
        return texto.startswith("¿")
    return texto[-1:] not in tuple(".,;!…") and any(c.isalpha() for c in texto)


def _unidades(texto: str) -> list[_Unidad]:
    unidades: list[_Unidad] = []
    for parrafo in _PARRAFO.split(texto or ""):
        parrafo = parrafo.strip()
        if not parrafo:
            continue
        lineas = _lineas(parrafo)
        if len(parrafo) > MAX_SIZE:
            nuevas = [u for linea in lineas for u in _partir_linea(linea)]
        elif len(lineas) > 1 and _es_titulo(lineas[-1]):
            # El párrafo termina en un título: es de lo que sigue.
            nuevas = [_Unidad(_unir(lineas[:-1]), fila=lineas[-2].fila), lineas[-1]]
        else:
            nuevas = [_Unidad(parrafo, fila=lineas[-1].fila)]
        unidades.append(_Unidad(nuevas[0].texto, "\n\n", nuevas[0].fila))
        unidades += nuevas[1:]
    return unidades


def _lineas(parrafo: str) -> list[_Unidad]:
    """Las líneas del párrafo. Los renglones de una misma frase (un PDF los corta al
    ancho de la página) quedan juntos; las filas de tabla, cada una aparte."""
    grupos: list[list[str]] = []
    for linea in parrafo.split("\n"):
        if not linea.strip():
            continue
        anterior = grupos[-1][-1].strip() if grupos else ""
        aparte = (not grupos or _es_fila(linea) or _es_fila(anterior) or anterior[-1] in ".:;!?…"
                  or linea.lstrip().startswith("#") or _VINETA.match(linea.lstrip()))
        if aparte:
            grupos.append([linea])
        else:
            grupos[-1].append(linea)
    return [_Unidad("\n".join(g), "\n", _es_fila(g[0])) for g in grupos]


def _partir_linea(linea: _Unidad, frase_entera: int = MAX_SIZE) -> list[_Unidad]:
    """Las frases de una línea que no cabe. Una de hasta `frase_entera` no se corta."""
    if linea.fila or len(linea.texto) <= MAX_SIZE:
        return [linea]
    unidades, separador = [], linea.separador
    for frase, siguiente in _trozos(linea.texto, _FRASE):
        for parte in [frase] if len(frase) <= frase_entera else _por_palabras(frase):
            unidades.append(_Unidad(parte, separador))
            separador = " "
        separador = siguiente
    return unidades


def _trozos(texto: str, corte: re.Pattern) -> list[tuple[str, str]]:
    """Los trozos entre cortes, cada uno con lo que lo separa del siguiente."""
    trozos, inicio = [], 0
    for m in corte.finditer(texto):
        trozos.append((texto[inicio:m.start()], "\n" if "\n" in m.group() else " "))
        inicio = m.end()
    trozos.append((texto[inicio:], " "))
    return [(t, s) for t, s in trozos if t.strip()]


def _por_palabras(frase: str) -> list[str]:
    """Una frase que no cabe se corta entre palabras. Una palabra que no cabe va entera."""
    if len(frase) <= MAX_SIZE:
        return [frase]
    partes, inicio, corte = [], 0, None
    for m in _ESPACIO.finditer(frase):
        if m.start() - inicio > TARGET_SIZE and corte:
            partes.append(frase[inicio:corte.start()])
            inicio = corte.end()
        corte = m
    if len(frase) - inicio > TARGET_SIZE and corte and corte.end() > inicio:
        partes.append(frase[inicio:corte.start()])
        inicio = corte.end()
    return [p for p in (*partes, frase[inicio:]) if p.strip()]


def _unidades_de_datos(texto: str) -> list[_Unidad]:
    """Cada hoja o bloque va entero si es de números: sus filas solo se encuentran con la
    búsqueda exacta, y partirlo llenaría la búsqueda por significado de fragmentos casi
    iguales. Si trae frases (observaciones, términos), se parte entre filas."""
    bloques = [b.strip("\n") for p in _PARRAFO.split(texto or "") for b in _ANTES_DE_TITULO_MARCADO.split(p)]
    bloques = [b for b in bloques if b.strip()]
    unidades: list[_Unidad] = []
    for i, bloque in enumerate(bloques):
        lineas = [linea for linea in bloque.split("\n") if linea.strip()]
        if i == 0 and len(bloques) > 1 and not any(map(_es_fila, lineas)):
            unidades += _unidades(bloque)  # lo que se dijo del archivo al subirlo
        elif len(bloque) > MAX_SIZE and any(_FRASE.search(linea.strip()) for linea in lineas):
            unidades += [_Unidad(linea, "\n" if n else "\n\n", fila=True) for n, linea in enumerate(lineas)]
        else:
            unidades.append(_Unidad(bloque, fila=True))
    return unidades


# --- de unidades a fragmentos -----------------------------------------------------

def _unir(unidades: Sequence[_Unidad]) -> str:
    return "".join((u.separador if n else "") + u.texto for n, u in enumerate(unidades)).strip()


def _cola(texto: str) -> str:
    """Las últimas frases completas que caben en OVERLAP o, si no cabe ninguna, las
    últimas palabras completas."""
    if len(texto) <= OVERLAP:
        return texto
    inicio = len(texto) - OVERLAP
    for corte in (_FRASE, _ESPACIO):
        # Se busca desde un carácter antes: el corte puede caer justo en el límite.
        m = corte.search(texto, inicio - 1)
        if m and m.end() < len(texto):
            return texto[m.end():]
    return ""


def _agrupar(unidades: list[_Unidad]) -> list[list[_Unidad]]:
    grupos: list[list[_Unidad]] = []
    actual: list[_Unidad] = []
    propias = 0  # cuántas de `actual` no son la cola del fragmento anterior
    for unidad in unidades:
        largo, propio = len(_unir(actual)), len(_unir(actual[len(actual) - propias:]))
        # Una tabla se corta lo menos posible.
        limite = MAX_SIZE if actual and actual[-1].fila and unidad.fila else TARGET_SIZE
        if propio >= MIN_USEFUL and largo + len(unidad.separador) + len(unidad.texto) > limite:
            fin = len(actual)
            primera = fin - propias
            while fin > primera and len(actual) - fin < MAX_TITULOS_SEGUIDOS and _es_titulo(actual[fin - 1]):
                fin -= 1
            if fin > primera:
                titulos = actual[fin:]
                actual = actual[:fin]
                grupos.append(actual)
                cola = "" if actual[-1].fila else _cola(_unir(actual))
                actual = [*([_Unidad(cola)] if cola else []), *titulos]
                propias = len(titulos)
        actual.append(unidad)
        propias += 1
    if not actual:
        return grupos
    if grupos and len(_unir(actual[len(actual) - propias:])) < MIN_USEFUL:
        grupos[-1] = [*grupos[-1], *actual[len(actual) - propias:]]
    else:
        grupos.append(actual)
    return grupos
