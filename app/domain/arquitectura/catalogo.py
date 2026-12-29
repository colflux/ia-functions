"""El catálogo cerrado con el que se arma una arquitectura.

Un YAML solo combina lo que está aquí: no trae condiciones, fórmulas ni código.
Agregar una pieza es escribirla en el motor y declararla en PIEZAS. Los límites de
cada parámetro evitan que un cero de más dispare el gasto o deje al agente sin nada.
"""
from dataclasses import dataclass

# ── Modelos ────────────────────────────────────────────────────────────────
ENV_TEXTO = "env_texto"        # LLM_PROVIDER y LLM_RESPALDO del .env
ENV_IMAGENES = "env_imagenes"  # Gemini con IMAGE_MODEL del .env
MODELOS_RESERVADOS = (ENV_TEXTO, ENV_IMAGENES)
PROVEEDORES = ("cerebras", "groq", "gemini", "ollama", "anthropic")
PROVEEDOR_IMAGENES = "gemini"  # el código de imágenes solo habla con Gemini

# ── Herramientas ───────────────────────────────────────────────────────────
# Lista escrita a mano y no leída de los servidores: uno puede estar caído al
# arrancar y el chat debe seguir funcionando con las demás.
HERRAMIENTAS = (
    "buscar_documentos", "buscar_diccionario", "consultar_archivos_subidos",
    "registrar_medicion", "consultar_mediciones_chat", "consultar_observaciones_grupo",
    "listar_sitios", "consultar_mediciones", "consultar_datos_campo",
    "consultar_promedio", "consultar_ultima_medicion",
)
# Solo las ejecuta el código (guardar_medicion, tras «confirmo»; agrupar_sitios, en todo_el_lugar): ningún agente
# las puede tener.
HERRAMIENTAS_OCULTAS = ("guardar_medicion", "agrupar_sitios")
# La que propone guardar una medición. El agente que la tiene no trabaja a la vez con otros.
HERRAMIENTA_DE_CARGA = "registrar_medicion"
HERRAMIENTA_SITIOS = "listar_sitios"
# Las que devuelven filas para el Excel. Solo tras una de ellas, con datos, el chat lo ofrece.
HERRAMIENTAS_EXPORTABLES = ("consultar_mediciones", "consultar_datos_campo", "consultar_mediciones_chat",
                            "consultar_observaciones_grupo")
TODAS = "todas"

# ── Clasificador de tema e intención ───────────────────────────────────────
# Proveedor → forma de su modelo. Solo versiones fijas: con un nombre que cambie solo, los
# umbrales medidos dejarían de valer sin aviso.
CLASIFICADORES = {"jev": r"jev-\d+\.\d+\.\d+"}
TEMAS = ("datos", "documentos", "campo", "carga")  # los del puerto; cada uno es también una ruta
TEMA_DATOS, TEMA_CAMPO = "datos", "campo"
RUTA_POR_DEFECTO = "por_defecto"
RUTA_FUERA, RUTA_MIXTA, RUTA_CARGA = "fuera", "mixta", "carga"

# ── Canales ────────────────────────────────────────────────────────────────
# Los que se reconocen por cómo empieza el identificador que envían a /chat: «telegram-…». Lo demás es la web.
CANALES = ("telegram",)

# ── Usos: dónde trabaja un agente y qué exige ese lugar ────────────────────
CHAT = "chat"        # conversa: prompt, herramientas, pasos previos y vueltas
TEXTO = "texto"      # una sola llamada con texto
IMAGEN = "imagenes"  # una sola llamada con una imagen y una instrucción

# Cómo se rellenan los huecos de un prompt. Con FORMAT las llaves literales van
# dobles ({{ }}); con REEMPLAZO van sencillas. Se conserva el de cada prompt de hoy.
FORMAT = "format"
REEMPLAZO = "replace"


@dataclass(frozen=True)
class Uso:
    clase: str
    huecos: tuple[str, ...] = ()
    relleno: str = REEMPLAZO
    limites: tuple[str, ...] = ()  # claves de tope que ese uso exige en el agente


USOS = {
    # entradas
    "texto": Uso(CHAT, limites=("max_vueltas",)),
    "descripcion_de_archivo": Uso(TEXTO),
    "imagen": Uso(IMAGEN, ("descripcion",), FORMAT),
    "documento": Uso(TEXTO, limites=("max_caracteres",)),
    "foto_de_grupo": Uso(IMAGEN, ("esquema",), FORMAT),
    "texto_de_grupo": Uso(TEXTO, ("esquema",), FORMAT, ("max_caracteres",)),
    "union": Uso(TEXTO),  # escribe la respuesta con lo que encontraron varios agentes
    # piezas que llaman a un agente
    "validar_datos": Uso(TEXTO, ("categorias",), REEMPLAZO, ("max_lineas",)),
    "detallar_foto": Uso(IMAGEN),
}

# ── Parámetros ─────────────────────────────────────────────────────────────
ENTERO, DECIMAL, LISTA, AGENTE, INSTRUCCION = "entero", "decimal", "lista", "agente", "instruccion"
SI_O_NO = "si_o_no"


@dataclass(frozen=True)
class Parametro:
    """Son obligatorios: un valor por defecto escondido en el código es justo lo que el YAML
    quiere evitar. Uno `opcional` no esconde ninguno: sin él, la pieza no hace esa parte."""
    tipo: str
    minimo: float | None = None
    maximo: float | None = None
    opciones: tuple[str, ...] = ()
    vacia: bool = False  # una lista donde «ninguno» es un valor: se escribe, pero puede ser []
    opcional: bool = False


LIMITES = {
    "max_vueltas": Parametro(ENTERO, 1, 20),
    "max_caracteres": Parametro(ENTERO, 100, 100_000),
    "max_lineas": Parametro(ENTERO, 2, 500),  # el encabezado y al menos una fila
}
MAS_PARECIDAS = Parametro(ENTERO, 1, 30)
# De un agente de chat, true o false. A diferencia de los límites se pueden omitir: sin ellas el
# agente trabaja como siempre.
OPCION_CIERRE = "cierre_obligado"
# Si contesta un registro sin llamar a la herramienta que lo prepara, se le pide una vez más que la llame.
OPCION_REGISTRO = "exigir_registro"
MIN_VUELTAS_REGISTRO = 3  # la que contesta sin llamarla, la que la llama y la que responde
OPCIONES = ("no_repetir_consultas", OPCION_CIERRE, OPCION_REGISTRO)
# También opcional y de un agente de chat: cuántas de las consultas que el modelo pide en una misma
# vuelta se ejecutan a la vez. Sin ella, una por una.
OPCION_CONSULTAS = "consultas_a_la_vez"
CONSULTAS_A_LA_VEZ = Parametro(ENTERO, 2, 8)
# Hilos de apoyo para esas consultas en todo el servicio, aparte del que ya atiende cada pregunta. Cada
# uno puede abrir una conexión a la base, y Postgres admite 100 de fábrica. Si no queda ninguno libre,
# la pregunta hace sus consultas una por una, sin esperar.
MAX_CONSULTAS_DE_APOYO = 24
# También opcional y de un agente de chat: qué bloques del prompt van en la primera vuelta.
OPCION_PROMPT = "prompt_por_pregunta"

# ── Piezas ─────────────────────────────────────────────────────────────────
_PARECIDO = {"parecido_minimo": Parametro(DECIMAL, 0, 1), "max_terminos": Parametro(ENTERO, 1, 10)}
PARTES_DE_AGENTE = ("antes", "ajustes")
PASO_TEMAS = "detectar_temas"  # el que necesita `por_tema`
PIEZA_DOCUMENTOS = "documentos_previos"
PIEZA_SITIOS = "sitios_previos"
PIEZA_GUIAS = "guia_para_otra_cosa"
PASOS_CON_TEMAS = (PASO_TEMAS, "clasificar_intencion")  # los que dicen qué temas toca la pregunta


@dataclass(frozen=True)
class DefPieza:
    entrada: str
    parte: str  # las de PARTES_DE_AGENTE van en el agente; las demás, en la entrada
    parametros: dict[str, Parametro]
    herramienta: str | None = None  # la que el agente debe tener para que la pieza sirva
    rutas: tuple[str, ...] = ()     # las que puede elegir: la entrada debe tenerlas todas
    clasifica: bool = False         # usa el clasificador de la arquitectura
    antes_de: str | None = None     # si el agente tiene las dos, esta va primero en la lista
    en_vez_de: str | None = None    # hace lo mismo de otra forma: va una o la otra


PIEZAS = {
    "respuestas_fijas": DefPieza("texto", "pasos", {}),
    # En los mismos casos, con textos de máximo 150 palabras.
    "respuestas_fijas_cortas": DefPieza("texto", "pasos", {}, en_vez_de="respuestas_fijas"),
    # Sin sesión, a un dictado le contesta que hace falta iniciarla. Va antes de clasificar.
    "dictado_con_sesion": DefPieza("texto", "pasos", {}),
    # Rechaza si «es del tema» queda por debajo de su umbral; un tema es «sí» desde el suyo.
    "filtro_tema": DefPieza("texto", "pasos", {"umbral": Parametro(DECIMAL, 0, 0.5)},
                            rutas=(RUTA_FUERA,), clasifica=True),
    "clasificar_intencion": DefPieza("texto", "pasos", {"umbral": Parametro(DECIMAL, 0.05, 0.95)},
                                     rutas=(*TEMAS, RUTA_MIXTA), clasifica=True),
    # No reparte la pregunta entre agentes: sus temas eligen las herramientas del que responde (`por_tema`).
    # Solo lleva a otra ruta lo que es registrar una medición, desde `umbral_carga` y sin otro tema tan claro.
    PASO_TEMAS: DefPieza("texto", "pasos", {"umbral": Parametro(DECIMAL, 0.05, 0.95),
                                            "umbral_carga": Parametro(DECIMAL, 0.05, 0.95)},
                         rutas=(RUTA_CARGA,), clasifica=True, en_vez_de="clasificar_intencion"),
    # `marcar_parecidos`: dice de cada término si es el preguntado o solo parecido. Sin ella, no.
    "diccionario_previo": DefPieza("texto", "antes",
                                   {**_PARECIDO, "marcar_parecidos": Parametro(SI_O_NO, opcional=True),
                                    # Cuántos entrega si la persona describe algo y ninguno llega al parecido.
                                    "cercanos_si_describe": Parametro(ENTERO, 1, 5, opcional=True)},
                                   "buscar_diccionario"),
    # Sin las opcionales busca siempre y, si no encuentra, el modelo no se entera. `tema_claro` (con
    # `max_fragmentos_sin_tema`): busca solo si la pregunta es de documentos o si ningún tema llega ahí.
    # `max_caracteres`: tope de todo lo que entrega. `busquedas_despues`: cuántas veces más puede buscar el modelo.
    PIEZA_DOCUMENTOS: DefPieza("texto", "antes", {
        "parecido_minimo": Parametro(DECIMAL, 0, 1), "max_fragmentos": Parametro(ENTERO, 1, 10),
        "tema_claro": Parametro(DECIMAL, 0.05, 0.95, opcional=True),
        "max_fragmentos_sin_tema": Parametro(ENTERO, 1, 10, opcional=True),
        "max_caracteres": Parametro(ENTERO, 1500, 20_000, opcional=True),
        "busquedas_despues": Parametro(ENTERO, 0, 5, opcional=True),
        # Con `tema_claro`: busca también si solo «campo» es claro y el diccionario no tiene la expresión,
        # y entrega lo que llegue a este parecido.
        "campo_sin_termino": Parametro(DECIMAL, 0, 1, opcional=True),
        # Una pregunta doble se busca por partes. Sin ella, entera.
        "por_partes": Parametro(SI_O_NO, opcional=True)}, "buscar_documentos"),
    # Consulta los sitios del departamento que nombra la pregunta, si toca los datos. Necesita los temas.
    PIEZA_SITIOS: DefPieza("texto", "antes", {}, HERRAMIENTA_SITIOS),
    # Qué día es hoy en Colombia, al final del mensaje de la persona.
    "fecha_de_hoy": DefPieza("texto", "antes", {}),
    "seguimiento_de_registro": DefPieza("texto", "antes", {}, HERRAMIENTA_DE_CARGA),
    "unidad_completa": DefPieza("texto", "ajustes", {}, HERRAMIENTA_DE_CARGA),
    # Cuenta sobre el resultado completo: por eso va antes del recorte. `proyectos` son los nombres
    # que no son sitios.
    "avisos_de_lugar": DefPieza("texto", "ajustes", {"proyectos": Parametro(LISTA)},
                                antes_de="resultados_compactos"),
    # Dice qué lugar se consultó y, con varios y sin datos, que pregunte cuál. Cuenta antes del recorte.
    "lugar_consultado": DefPieza("texto", "ajustes", {"max_opciones": Parametro(ENTERO, 2, 10)}, "listar_sitios",
                                 antes_de="resultados_compactos"),
    # Con `min_registros` o más del mismo nombre en un mismo punto, consulta el lugar entero en vez de preguntar cuál.
    "todo_el_lugar": DefPieza("texto", "ajustes", {"min_registros": Parametro(ENTERO, 2, 50),
                                                  "max_opciones": Parametro(ENTERO, 2, 10)}, "listar_sitios",
                              antes_de="lugar_consultado"),
    # Deja los fragmentos a menos de `margen` del más parecido, con lo planeado al final, y retira las
    # fuentes de los demás. Va antes del recorte, que junta los repetidos.
    "documentos_relevantes": DefPieza("texto", "ajustes", {"max_fragmentos": Parametro(ENTERO, 1, 10),
                                                          "margen": Parametro(DECIMAL, 0, 1)},
                                      "buscar_documentos", antes_de="resultados_compactos"),
    # Señala los eventos de los documentos con fecha ya cumplida, para que solo esos vayan en pasado.
    "eventos_pasados": DefPieza("texto", "ajustes", {}, "buscar_documentos", antes_de="resultados_compactos"),
    # Si piden cómo hacer algo, el clasificador revisa si cada página de la wiki lo explica (desde `umbral`); la que
    # no, llega sin sus pasos. Con «datos» o «campo» desde `otro_tema`, la pregunta pide algo más y no se revisa.
    PIEZA_GUIAS: DefPieza("texto", "ajustes", {"umbral": Parametro(DECIMAL, 0.05, 0.95),
                                               "otro_tema": Parametro(DECIMAL, 0.05, 0.95)},
                          "buscar_documentos", clasifica=True, antes_de="resultados_compactos"),
    # Topes de lo que ve el modelo: el Excel, las fuentes y las piezas de salida usan el resultado completo.
    "resultados_compactos": DefPieza("texto", "ajustes", {"max_sitios": Parametro(ENTERO, 1, 50),
                                                         "max_filas": Parametro(ENTERO, 1, 30)}),
    "texto_plano": DefPieza("texto", "salida", {}),
    # Si preguntan por los departamentos y la respuesta no nombra ninguno, los pone el código.
    "nombrar_departamentos": DefPieza("texto", "salida", {}),
    # Si los sitios de un municipio están todos en una vereda y la respuesta no la nombra, la dice.
    "decir_vereda": DefPieza("texto", "salida", {}),
    "sin_tablas_ni_citas": DefPieza("texto", "salida", {}),
    # `solo_de_un_sitio`: no la agrega si se consultó un municipio, una vereda o todo, ni si se pidió el Excel.
    # `unidad_legible`: «µmol/m²/s» y no «umol_m2_s». `explicada`: dice el nivel y qué es lo
    # que se puede observar. Sin ellas, como siempre.
    "frase_diccionario": DefPieza("texto", "salida", {"solo_de_un_sitio": Parametro(SI_O_NO, opcional=True),
                                                      "unidad_legible": Parametro(SI_O_NO, opcional=True),
                                                      "explicada": Parametro(SI_O_NO, opcional=True)}),
    # Si falta algo para registrar, empieza por decirlo, con lo que ya se entendió.
    "registro_claro": DefPieza("texto", "salida", {}),
    # Herramientas, parámetros, códigos de unidad y de sitio: con palabras, o fuera.
    "sin_nombres_internos": DefPieza("texto", "salida", {}),
    # Quita un contacto o un trámite que ninguna herramienta trajo y una cifra supuesta para un lugar sin datos.
    "solo_con_fuente": DefPieza("texto", "salida", {}),
    # Unos valores sobre el límite del diccionario no confirman que pase en todo el lugar, ni de noche si no se sabe.
    "sin_confirmar_de_mas": DefPieza("texto", "salida", {}),
    # Datos que no se separan por lugar: dice que son de todo el proyecto si la respuesta lo calla.
    "decir_que_es_del_proyecto": DefPieza("texto", "salida", {}),
    # Unas mediciones que no dicen su método no se presentan como de torre o de cámara.
    "sin_suponer_metodo": DefPieza("texto", "salida", {}),
    # Pasa la definición del gas o del flujo después del dato, si nadie preguntó qué son. No cambia palabras.
    "primero_el_dato": DefPieza("texto", "salida", {}),
    # Pide consultar las mediciones, una vez, si el modelo iba a decir que no hay datos sin haberlos mirado.
    "mirar_los_datos": DefPieza("texto", "salida", {"umbral": Parametro(DECIMAL, 0.05, 0.95)}),
    # «Las 10 más recientes son, por ejemplo,» con cuatro valores: «algunas de las».
    # Qué parte de las palabras de cada frase debe estar en lo consultado. Con menos, se escribe de nuevo sin ella.
    "solo_de_las_fuentes": DefPieza("texto", "salida", {"respaldo_minimo": Parametro(DECIMAL, 0.05, 0.95)}),
    "lo_consultado": DefPieza("texto", "salida", {}),
    "unidades_aparte": DefPieza("texto", "salida", {}),
    "cuantas_muestra": DefPieza("texto", "salida", {}),
    # «Condiciones reductoras»: muy poco oxígeno.
    "palabras_sencillas": DefPieza("texto", "salida", {}),
    # Quita las frases iguales a otra anterior. De última, para contar lo que agregan las demás.
    "sin_repetir": DefPieza("texto", "salida", {}),
    "confirmo_con_propuesta": DefPieza("texto", "salida", {}),
    "oferta_excel": DefPieza("texto", "salida", {}),
    # La misma oferta, solo con sesión. `canales_sin_sesion`: dónde se entrega sin ella; [] es en ninguno.
    "excel_con_sesion": DefPieza("texto", "salida",
                                 {"canales_sin_sesion": Parametro(LISTA, opciones=CANALES, vacia=True)},
                                 en_vez_de="oferta_excel"),
    "relacionar_diccionario": DefPieza("imagen", "despues", _PARECIDO),
    "relacionar_mediciones": DefPieza("imagen", "despues",
                                      {"gases": Parametro(LISTA, opciones=("CO2", "CH4", "N2O"))}),
    "validar_datos": DefPieza("documento", "despues", {"agente": Parametro(AGENTE)}),
    "detallar_foto": DefPieza("foto_de_grupo", "en_segundo_plano",
                              {"agente": Parametro(AGENTE), "instruccion": Parametro(INSTRUCCION)}),
}

# ── Varios agentes a la vez (la ruta «mixta») ──────────────────────────────
TEMAS_A_LA_VEZ = tuple(t for t in TEMAS if t != RUTA_CARGA)
MIN_AGENTES_A_LA_VEZ = 2
TOPES_VARIOS = {
    "max_agentes": Parametro(ENTERO, MIN_AGENTES_A_LA_VEZ, 3),
    # Corre a la vez para todos y otra vez para la unión: hasta 80 s. Nginx corta la petición a los
    # 120 s, y si no hubo respuesta todavía tiene que darla el general.
    "segundos_por_agente": Parametro(ENTERO, 5, 40),
}
# Agentes trabajando a la vez en todo el servicio, contando la unión y los que siguen ocupados después
# de vencido su plazo. Cada uno es un hilo y una llamada al modelo: caben cuatro preguntas mixtas de
# tres agentes, y las que no caben las atiende el general.
MAX_AGENTES_DEL_SERVICIO = 12
DICCIONARIO_COMUN = _PARECIDO  # la búsqueda que hace el código antes de repartir


# ── Entradas ───────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class DefEntrada:
    partes: tuple[str, ...] = ()
    piezas_obligatorias: tuple[str, ...] = ()


# Las seis son obligatorias: ninguna parte del bot puede quedar sin atender.
ENTRADAS = {
    "texto": DefEntrada(("pasos", "salida")),
    "descripcion_de_archivo": DefEntrada(),
    "imagen": DefEntrada(("despues",)),
    "documento": DefEntrada(("despues",), ("validar_datos",)),
    "foto_de_grupo": DefEntrada(("en_segundo_plano",)),
    "texto_de_grupo": DefEntrada(),
}
