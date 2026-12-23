"""Fragmentación de texto para RAG.

Hay dos entradas:

- `partir_apartados`, para lo que ya viene dividido en apartados (la wiki): cada
  apartado es un fragmento con su título; los muy cortos se juntan y uno largo se
  parte repitiendo su título.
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
from dataclasses import dataclass

TARGET_SIZE = 900
MAX_SIZE = 1400
OVERLAP = 150
MIN_USEFUL = 60
MUY_CORTO = 200  # un apartado de una línea: se junta con sus vecinos también cortos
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
    """Un fragmento por apartado; solo se juntan los muy cortos. Un título sin texto
    encabeza a los que le siguen, así que va con el siguiente."""
    fragmentos = []
    for grupo in _agrupar_apartados(apartados):
        bloques = [f"{a.titulo}\n{a.texto}".strip() for a in grupo]
        if sum(map(len, bloques)) > MAX_SIZE:
            bloques = _partir_grupo(grupo, bloques)
            apartado = max(grupo, key=lambda a: len(a.texto)).titulo
        else:
            bloques = ["\n\n".join(bloques)]
            apartado = _nombrar([a.titulo for a in grupo])
        fragmentos += [Fragmento(_con_encabezado(encabezado, b), apartado) for b in bloques]
    return fragmentos


# --- apartados -----------------------------------------------------------------

def _agrupar_apartados(apartados: Sequence[Apartado]) -> list[list[Apartado]]:
    grupos: list[list[Apartado]] = []
    cortos: list[Apartado] = []

    def cerrar() -> list[Apartado]:
        """Cierra el grupo de cortos y devuelve lo que debe ir con el siguiente: los
        títulos sin texto del final o, si casi no hay texto, todo el grupo."""
        nonlocal cortos
        fin = len(cortos)
        while fin and not cortos[fin - 1].texto:
            fin -= 1
        if _largo(cortos[:fin]) < MIN_USEFUL:
            fin = 0
        cerrados, siguen, cortos = cortos[:fin], cortos[fin:], []
        if cerrados:
            grupos.append(cerrados)
        return siguen

    for apartado in apartados:
        if len(apartado.texto) > MUY_CORTO:
            grupos.append([*cerrar(), apartado])
            continue
        if _largo(cortos) + _largo([apartado]) > TARGET_SIZE:
            cortos = cerrar()
        cortos.append(apartado)
    resto = cerrar()
    if resto and grupos:
        grupos[-1] = [*grupos[-1], *resto]
    elif resto:
        grupos.append(resto)
    return grupos


def _largo(apartados: Sequence[Apartado]) -> int:
    return sum(len(a.titulo) + len(a.texto) for a in apartados)


def _partir_grupo(grupo: list[Apartado], bloques: list[str]) -> list[str]:
    """El grupo tiene un apartado largo y, a lo sumo, unos títulos o líneas sueltas
    alrededor: el largo se parte repitiendo su título y lo demás va en las puntas."""
    i = max(range(len(grupo)), key=lambda n: len(grupo[n].texto))
    largo = grupo[i]
    partes = [f"{largo.titulo}\n{_unir(g)}".strip() for g in _agrupar(_unidades(largo.texto))]
    partes[0] = "\n\n".join([*bloques[:i], partes[0]])
    partes[-1] = "\n\n".join([partes[-1], *bloques[i + 1:]])
    return partes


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


def _partir_linea(linea: _Unidad) -> list[_Unidad]:
    if linea.fila or len(linea.texto) <= MAX_SIZE:
        return [linea]
    unidades, separador = [], linea.separador
    for frase, siguiente in _trozos(linea.texto, _FRASE):
        for parte in _por_palabras(frase):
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
