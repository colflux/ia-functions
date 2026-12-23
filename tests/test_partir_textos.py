"""Partir textos en fragmentos: por apartado, sin cortar palabras ni filas y sin dejar un título suelto.

Funciones puras: sin red, base de datos ni modelos."""

import random

import pytest

from app.domain.services import wiki
from app.domain.services.chunking import (
    MAX_SIZE, MAX_TABLA_APLANADA, OVERLAP, Apartado, partir_apartados, partir_texto,
)

FRASE = "El páramo guarda carbono en su suelo durante siglos. "


def palabras_partidas(fragmentos, original):
    """Los fragmentos que empiezan o terminan con algo que no es una palabra del original."""
    palabras = set(original.split())
    return [f.texto[:40] + "…" + f.texto[-40:] for f in fragmentos
            if f.texto.split()[0] not in palabras or f.texto.split()[-1] not in palabras]


def numeradas(cantidad, largo=1):
    """Palabras que no se repiten: media palabra nunca coincide con otra entera."""
    return [f"palabra{'x' * (largo - 1)}{i:05d}" for i in range(cantidad)]


# --- palabras --------------------------------------------------------------------

@pytest.mark.parametrize("texto", [
    " ".join(numeradas(2000)),                              # sin puntuación ni saltos
    "\n".join(numeradas(2000)),                             # un renglón por palabra
    "\n\n".join(" ".join(numeradas(2000)[i:i + 37]) for i in range(0, 2000, 37)),
    " ".join(numeradas(40, largo=300)),                     # palabras más largas que el solapamiento
    " ".join(numeradas(4, largo=2 * MAX_SIZE)),             # y más largas que un fragmento
    ". ".join(" ".join(numeradas(3000)[i:i + 11]) for i in range(0, 3000, 11)),
], ids=["sin-puntuacion", "un-renglon-por-palabra", "parrafos", "palabras-largas", "enormes", "frases"])
def test_no_parte_palabras_ni_pierde_texto(texto):
    fragmentos = partir_texto(texto)
    assert len(fragmentos) > 1
    assert palabras_partidas(fragmentos, texto) == []
    assert {p for f in fragmentos for p in f.texto.split()} == set(texto.split())


def test_no_parte_palabras_en_textos_al_azar():
    azar = random.Random(7)
    for _ in range(150):
        partes = []
        for i in range(azar.randint(50, 600)):
            partes.append(f"p{i}{'z' * azar.choice([1, 4, 9, 9, 200])}{azar.choice(['', '', '', '.', ',', ':', '?'])}")
            partes.append(azar.choice([" ", " ", " ", " ", "\n", "\n\n", "\n- ", "\n# "]))
        texto = "".join(partes)
        fragmentos = partir_texto(texto)
        assert palabras_partidas(fragmentos, texto) == []
        assert {p for f in fragmentos for p in f.texto.split()} == set(texto.split())


def test_palabra_cortada_al_final_del_renglon_sigue_entera():
    texto = "\n".join(f"renglón{i} sin puntuación que termina en car-\nbono" for i in range(200))
    assert not any(f.texto.startswith("bono") or f.texto.endswith("car-") for f in partir_texto(texto))


def test_solapamiento_con_frases_completas():
    texto = "\n\n".join(FRASE * 4 + f"Fin del párrafo {i}." for i in range(12))
    fragmentos = [f.texto for f in partir_texto(texto)]
    for anterior, siguiente in zip(fragmentos, fragmentos[1:]):
        cola = siguiente.split("\n\n")[0]
        assert anterior.endswith(cola) and len(cola) <= OVERLAP
        assert cola.startswith("El páramo") or cola.startswith("Fin")


def test_no_corta_en_numeracion_ni_abreviaturas():
    texto = " ".join(f"La ecuación {i} de Cairns et al. (1997) usa la biomasa aérea y la 1. raíz medida." for i in range(60))
    assert not any(f.texto.startswith(("(1997)", "raíz")) for f in partir_texto(texto))


def test_un_texto_minimo_no_se_indexa_y_uno_corto_queda_entero():
    assert partir_texto("corto") == [] and partir_texto("") == [] and partir_texto(" \n ") == []
    assert [f.texto for f in partir_texto(FRASE * 3)] == [(FRASE * 3).strip()]


def test_lo_corto_del_principio_y_del_final_no_se_pierde():
    texto = f"Nota 7\n\n{FRASE * 25}\n\n{FRASE * 25}\n\nFirma: ana"
    fragmentos = [f.texto for f in partir_texto(texto)]
    assert fragmentos[0].startswith("Nota 7\n\n") and fragmentos[-1].endswith("Firma: ana")


# --- títulos -----------------------------------------------------------------------

@pytest.mark.parametrize("titulo", ["# Suelo", "Suelo y raíces", "¿Qué es el suelo?", "Resultados:"])
@pytest.mark.parametrize("salto", ["\n", "\n\n"])
@pytest.mark.parametrize("relleno", range(500, 1000, 45))
def test_un_titulo_no_queda_al_final_del_fragmento_anterior(titulo, salto, relleno):
    antes = (FRASE * 30)[:relleno].rsplit(" ", 1)[0].rstrip(".") + "."
    texto = f"{antes}{salto}{titulo}{salto}{FRASE * 14}"
    fragmentos = [f.texto for f in partir_texto(texto)]
    assert not any(f.endswith(titulo) for f in fragmentos)
    assert any(f"{titulo}{salto}El páramo" in f for f in fragmentos)


def test_el_apartado_de_un_texto_con_titulos_marcados():
    texto = f"{FRASE * 16}\n\n# Suelo\n\n{FRASE * 30}\n\n# Agua\n\n{FRASE * 16}"
    apartados = [f.apartado for f in partir_texto(texto)]
    assert apartados[0] == "" and apartados[-1] == "Agua"
    assert "Suelo" in apartados and apartados == sorted(apartados, key=["", "Suelo", "Suelo · Agua", "Agua"].index)


# --- tablas y archivos de datos ------------------------------------------------------

def filas_partidas(fragmentos, filas):
    lineas = {linea for f in fragmentos for linea in f.texto.split("\n")}
    return [f for f in filas if f not in lineas]


@pytest.mark.parametrize("separador", ["\t", " | "])
@pytest.mark.parametrize("datos", [True, False])
def test_filas_con_frases_no_se_parten(separador, datos):
    filas = [separador.join([f"S{i}", "Suelo rojo. Olor fuerte a podrido. ¿Hay agua? Sí", f"{i}.5"]) for i in range(200)]
    texto = "## Hoja\n" + "\n".join(filas)
    fragmentos = partir_texto(texto, datos=datos)
    assert len(fragmentos) > 5 and filas_partidas(fragmentos, filas) == []
    # Tampoco se repiten: una fila no es una idea que se corte en el límite.
    assert sum(f.texto.count("\n") + 1 for f in fragmentos) == 201
    assert {f.apartado for f in fragmentos} == {"Hoja"}


def test_una_fila_mas_larga_que_un_fragmento_queda_entera():
    larga = "S1\t" + "Suelo rojo. Olor fuerte. " * 100 + "\tfin"
    fragmentos = partir_texto(f"sitio\tnota\tx\n{larga}\nS2\tnada\ty", datos=True)
    assert filas_partidas(fragmentos, [larga, "S2\tnada\ty"]) == []


def test_archivo_de_una_sola_columna():
    filas = [f"Observación {i}. El suelo suena hueco. Huele a hierro" for i in range(100)]
    fragmentos = partir_texto("\n".join(filas), datos=True)
    assert len(fragmentos) > 2 and filas_partidas(fragmentos, filas) == []


def test_una_tabla_de_numeros_queda_en_un_fragmento_por_hoja():
    """Como hasta ahora: la búsqueda exacta cuenta las filas del fragmento y mira 30 fragmentos."""
    filas = [f"2024-05-{i % 28 + 1:02d}\tCO2\t{i}.5" for i in range(3000)]
    texto = ("Archivo: d.xlsx\nDescripción de quien subió el archivo: flujos\n" + "Lugar: vereda El Verjón " * 40
             + "\n\n## Flujos\nfecha\tgas\tvalor\n" + "\n".join(filas) + "\n## Clima\n" + "\n".join(filas))
    fragmentos = partir_texto(texto, datos=True)
    assert [f.apartado for f in fragmentos] == ["", "Flujos", "Clima"]
    assert fragmentos[0].texto.startswith("Archivo: d.xlsx\nDescripción") and "## Flujos" not in fragmentos[0].texto
    assert filas_partidas(fragmentos, filas) == []


def test_la_descripcion_y_una_tabla_pequena_van_juntas():
    texto = "Archivo: d.csv\nDescripción de quien subió el archivo: flujos de mayo\n\nfecha\tgas\n2024-05-01\tCO2"
    assert [f.texto for f in partir_texto(texto, datos=True)] == [texto]


# --- apartados -----------------------------------------------------------------------

def test_junta_apartados_vecinos_completos_con_su_titulo_y_sus_nombres():
    apartados = [Apartado(t, (FRASE * 11).strip()) for t in ("Uno", "Dos", "Tres")]
    fragmentos = partir_apartados(apartados, "Wiki — Página\nurl")
    bloques = [f"{a.titulo}\n{a.texto}" for a in apartados]
    assert [(f.texto, f.apartado) for f in fragmentos] == [
        (f"Wiki — Página\nurl\n{bloques[0]}\n\n{bloques[1]}", "Uno · Dos"), (f"Wiki — Página\nurl\n{bloques[2]}", "Tres")]


def test_solo_se_parte_el_apartado_que_no_cabe():
    """Sin repetir su título ni arrastrar el final del fragmento anterior."""
    cuerpo = "\n".join(FRASE * 5 + f"Parte {i}." for i in range(12))
    apartados = [Apartado("Antes", FRASE * 6), Apartado("Largo", cuerpo), Apartado("Después", FRASE * 6)]
    fragmentos = partir_apartados(apartados, "Wiki — Página")
    assert len(fragmentos) == 4 and all(f.texto.startswith("Wiki — Página\n") for f in fragmentos)
    assert all(len(f.texto) <= MAX_SIZE + len("Wiki — Página\n") for f in fragmentos)
    assert fragmentos[0].apartado == "Antes" and fragmentos[-1].apartado == "Largo · Después"
    partes = [f.texto.removeprefix("Wiki — Página\n") for f in fragmentos]
    assert " ".join(partes).split() == " ".join(f"{a.titulo} {a.texto}" for a in apartados).split()
    assert palabras_partidas(fragmentos, "Wiki " + cuerpo + " Antes") == []


def test_los_muy_cortos_se_juntan_sin_perder_ni_repetir():
    cortos = [Apartado(f"Dato {i}", f"Municipio de prueba con su dato número {i}, en una sola línea.") for i in range(40)]
    fragmentos = partir_apartados(cortos)
    assert 1 < len(fragmentos) < 5 and all(len(f.texto) <= MAX_SIZE for f in fragmentos)
    assert " · ".join(f.apartado for f in fragmentos) == " · ".join(a.titulo for a in cortos)
    texto = "\n".join(f.texto for f in fragmentos)
    assert all(texto.count(f"{a.titulo}\n{a.texto}") == 1 for a in cortos)


def test_el_titulo_que_ya_dice_el_encabezado_solo_se_guarda():
    pagina = [Apartado("Noticias", FRASE.strip(), titulo_en_texto=False)]
    fragmento, = partir_apartados(pagina, "Wiki — Noticias")
    assert (fragmento.texto, fragmento.apartado) == (f"Wiki — Noticias\n{FRASE.strip()}", "Noticias")


@pytest.mark.parametrize("cuerpo", [FRASE * 12, FRASE * 60])
def test_un_titulo_sin_texto_va_con_el_que_le_sigue(cuerpo):
    fragmentos = partir_apartados([Apartado("Inicio", FRASE * 24), Apartado("Biomasa", ""), Apartado("¿Qué es?", cuerpo.strip())])
    assert not fragmentos[0].texto.endswith("Biomasa")
    assert fragmentos[1].texto.startswith("Biomasa\n\n¿Qué es?\nEl páramo")
    assert fragmentos[1].apartado == "Biomasa · ¿Qué es?" and all("¿Qué es?" in f.apartado for f in fragmentos[1:])


@pytest.mark.parametrize("relleno", range(900, 1400, 45))
def test_ni_titulo_ni_presentacion_quedan_al_final_de_una_parte(relleno):
    antes = (FRASE * 30)[:relleno].rsplit(" ", 1)[0].rstrip(".") + "."
    presenta = "La salida trae estas columnas, agrupadas según lo que mide cada una:"
    for titulo, linea in (("Suelo y raíces", "Suelo y raíces"), (presenta, f"{FRASE}{presenta}")):
        fragmentos = [f.texto for f in partir_apartados([Apartado("Largo", f"{antes}\n{linea}\n{FRASE * 14}")])]
        assert not any(f.endswith(titulo) for f in fragmentos)
        assert any(f"{titulo}\nEl páramo" in f for f in fragmentos)


def test_las_filas_de_una_tabla_de_la_wiki_no_se_parten():
    filas = [f"| S{i} | Suelo rojo. Olor fuerte a podrido. ¿Hay agua? | {i}.5" for i in range(80)]
    fragmentos = partir_apartados([Apartado("Tabla", "Estos son los sitios:\n" + "\n".join(filas))], "Wiki")
    assert len(fragmentos) > 2 and filas_partidas(fragmentos, filas) == []


def test_una_tabla_aplanada_va_entera_con_lo_que_la_presenta():
    """La wiki entrega sus tablas en una sola frase: no hay cómo saber dónde termina cada fila."""
    tabla = " ".join(numeradas(140))
    assert MAX_SIZE < len(tabla) <= MAX_TABLA_APLANADA
    presenta = "Las columnas son estas:"
    partes = [f.texto for f in partir_apartados([Apartado("Salida", f"{FRASE * 10}{presenta}\n{tabla}\n- Fin de la tabla.")])]
    assert partes[0].endswith("siglos.") and partes[1].startswith(f"{presenta}\n{tabla}")
    enorme = " ".join(numeradas(2000))
    trozos = partir_apartados([Apartado("Salida", enorme)])
    assert len(trozos) > 5 and palabras_partidas(trozos, "Salida " + enorme) == []


def test_apartados_al_azar_no_parten_palabras_ni_pierden_texto():
    azar = random.Random(11)
    for _ in range(100):
        apartados = [Apartado(f"Título{n}", "".join(
            f"p{n}x{i}{azar.choice(['', '', '', '.', ':', '?', ','])}{azar.choice([' ', ' ', ' ', chr(10), chr(10) * 2, chr(10) + '- '])}"
            for i in range(azar.choice([0, 3, 40, 400]))).strip()) for n in range(azar.randint(1, 9))]
        fragmentos = partir_apartados(apartados)
        todo = " ".join(f"{a.titulo} {a.texto}" for a in apartados).split()
        assert " ".join(f.texto for f in fragmentos).split() == todo and all(f.apartado for f in fragmentos)


def test_titulos_al_final_o_sin_ningun_texto_no_se_pierden():
    assert partir_apartados([Apartado("Uno", FRASE * 26), Apartado("Anexos", "")])[-1].texto.endswith("\n\nAnexos")
    assert [f.texto for f in partir_apartados([Apartado("Solo título", "")])] == ["Solo título"]
    assert partir_apartados([]) == []


def test_el_indice_de_la_wiki_se_lee_por_apartados():
    base = "https://wiki.ejemplo/"
    _, paginas = wiki.paginas_del_indice({"docs": [
        {"location": "faq/", "title": "FAQ", "text": "<p>Preguntas.</p>"},
        {"location": "faq/#bio", "title": "Biomasa", "text": ""},
        {"location": "faq/#dom", "title": "El vocabulario <code>DOM_DIST</code>", "text": "<p>Es una lista.</p>"},
        {"location": "vacia/", "title": "Vacía", "text": ""},
    ]}, base)
    assert paginas == {base + "faq/": wiki.Documento(f"Wiki de COLFLUX — FAQ\n{base}faq/", [
        Apartado("FAQ", "Preguntas.", titulo_en_texto=False), Apartado("Biomasa", ""), Apartado("El vocabulario DOM_DIST", "Es una lista.")])}
