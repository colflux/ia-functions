"""Comprueba los datos de un YAML de arquitectura y arma la definición.

Recibe datos ya leídos (dict, listas y textos) y los fragmentos de prompt: no sabe
de archivos ni de YAML. Junta todos los errores antes de rechazar, para que quien
edita el archivo no los descubra de uno en uno. Cada error dice el lugar y el valor;
los valores pasan siempre por `visible`, que oculta los que parecen llaves.
"""
import re
from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Any

from app.domain.arquitectura import catalogo as cat
from app.domain.arquitectura.definicion import (
    Agente, Arquitectura, BloquePrompt, DescripcionCorta, Entrada, ErrorArquitectura, Herramientas,
    PerfilClasificador, PerfilModelo, Pieza, PrimeraVuelta, PromptPorPregunta, Ruta, VariosAgentes,
)
from app.domain.arquitectura.llaves import parece_llave, visible
from app.domain.arquitectura.prompts import huecos, unir

NOMBRE_ARQUITECTURA = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
IDENTIFICADOR = re.compile(r"[a-z][a-z0-9_]{0,63}")  # agentes, perfiles, rutas, respuestas y fragmentos
_MODELO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")

_CLAVES_RAIZ = ("nombre", "descripcion", "modelos", "clasificador", "entradas", "respuestas", "agentes")
_CLAVES_AGENTE = {
    cat.CHAT: ("modelo", "prompt", cat.OPCION_PROMPT, "herramientas", *cat.PARTES_DE_AGENTE, *cat.OPCIONES,
               cat.OPCION_CONSULTAS),
    cat.TEXTO: ("modelo", "prompt"),
    cat.IMAGEN: ("modelo", "instrucciones"),
}
_CLAVES_VARIOS = ("agentes", "union", *cat.TOPES_VARIOS, "diccionario")
_CUANDO_VA_EL_BLOQUE = ("con_herramientas", "al_pedir_excel")  # una de las dos
_ELIGEN_PRIMERA_VUELTA = ("mas_parecidas", "por_tema", "solo")  # una de las tres
_LISTAS_PRIMERA_VUELTA = ("siempre", "con_sesion", "si_pide_excel")
# Los pasos que contestan sin gastar, y qué contestan.
_SIN_CLASIFICAR = {"respuestas_fijas": "un saludo", "respuestas_fijas_cortas": "un saludo",
                   "dictado_con_sesion": "un dictado sin sesión"}
_QUE_ES = {cat.CHAT: "el chat", cat.TEXTO: "texto", cat.IMAGEN: "imágenes"}


def validar(datos: Any, archivo: str, fragmentos: Mapping[str, str], nombre: str | None = None,
            previos: Iterable[str] = (),
            descripciones: Mapping[str, tuple[Any, list[str]]] | None = None) -> Arquitectura:
    """La arquitectura lista para usar, o ErrorArquitectura con todos los problemas.
    `nombre` es el que debe declarar el archivo; `previos`, errores que quien lo leyó ya
    encontró (claves repetidas, por ejemplo) y que se informan junto con los demás.
    `descripciones`: por cada archivo de herramientas/, sus datos y los errores al leerlo;
    solo se revisan los que algún agente pide."""
    validador = _Validador(fragmentos, descripciones or {})
    validador.errores.extend(previos)
    arquitectura = validador.arquitectura(datos, nombre)
    if validador.errores:
        raise ErrorArquitectura(archivo, list(dict.fromkeys(validador.errores)))
    return arquitectura


def lugares_con_llaves(datos: Any, lugar: str = "") -> list[str]:
    """Dónde hay valores (o claves) con aspecto de llave de proveedor."""
    if isinstance(datos, Mapping):
        lugares = []
        for clave, valor in datos.items():
            if parece_llave(str(clave)):
                lugares.append(f"{lugar or 'el archivo'} (en el nombre de una clave)")
            lugares += lugares_con_llaves(valor, _dentro(lugar, clave))
        return lugares
    if isinstance(datos, (list, tuple, set)):
        return [encontrado for valor in datos for encontrado in lugares_con_llaves(valor, lugar)]
    return [lugar or "el archivo"] if parece_llave(str(datos)) else []


def _dentro(lugar: str, clave: Any) -> str:
    texto = _seguros([clave])[0]
    return f"{lugar}.{texto}" if lugar else texto


def _lista(nombres: Iterable[str]) -> str:
    return ", ".join(nombres) or "ninguna"


class _Validador:
    def __init__(self, fragmentos: Mapping[str, str],
                 descripciones: Mapping[str, tuple[Any, list[str]]]) -> None:
        self._descripciones = descripciones
        self.errores: list[str] = []
        self._fragmentos = fragmentos
        self._agentes: Mapping[str, Any] = {}
        self._modelos: dict[str, PerfilModelo | None] = {}
        self._respuestas: Mapping[str, Any] = {}
        self._clasifican: list[str] = []  # los pasos y ajustes en uso que necesitan el clasificador
        # agente → [(uso, lugar que lo pide, instrucción)]: lo que se le exige a un
        # agente depende de dónde trabaja, así que primero se recorren las entradas.
        self._usos: dict[str, list[tuple[str, str, str | None]]] = {}

    def error(self, lugar: str, mensaje: str) -> None:
        self.errores.append(f"{lugar}: {mensaje}")

    # ── raíz ───────────────────────────────────────────────────────────────
    def arquitectura(self, datos: Any, nombre: str | None) -> Arquitectura | None:
        if datos is None or datos == {}:
            self.error("archivo", "está vacío")
            return None
        if not isinstance(datos, Mapping):
            self.error("archivo", f"debe ser un mapa con las claves {_lista(_CLAVES_RAIZ)}, "
                                  f"y es {_tipo(datos)}: {visible(datos)}")
            return None
        for lugar in lugares_con_llaves(datos):
            self.error(lugar, "hay un valor con aspecto de llave de proveedor. Las llaves van solo en el "
                              ".env; si es una llave real, cámbiala, porque ya quedó escrita en el archivo")
        self._claves(datos, "archivo", _CLAVES_RAIZ, ("nombre", "descripcion", "entradas", "agentes"))

        declarado = self._texto(datos, "nombre", "")
        if declarado and not NOMBRE_ARQUITECTURA.fullmatch(declarado):
            self.error("nombre", f"solo admite minúsculas, números y guiones, y es {visible(declarado)}")
        elif declarado and nombre and declarado != nombre:
            self.error("nombre", f"es {visible(declarado)} y el archivo se llama {visible(nombre)}: deben ser iguales")
        descripcion = self._texto(datos, "descripcion", "")

        self._modelos = self._perfiles(datos)
        self._respuestas = self._nombrados(datos, "respuestas")
        for clave in self._respuestas:
            self._texto(self._respuestas, clave, "respuestas")
        self._agentes = self._nombrados(datos, "agentes")
        entradas = self._entradas(datos)
        agentes = {clave: self._agente(clave, crudo) for clave, crudo in self._agentes.items()}
        clasificador = self._clasificador(datos)  # al final: también lo usan ajustes de los agentes
        if "texto" in entradas:
            self._sin_carga_a_la_vez(entradas["texto"].rutas, agentes)
            self._con_quien_detecte_los_temas(entradas["texto"].pasos, agentes)
        if self.errores:
            return None
        return Arquitectura(declarado, descripcion.strip(), MappingProxyType(entradas), MappingProxyType(agentes),
                            MappingProxyType(self._modelos),
                            MappingProxyType({c: t.strip() for c, t in self._respuestas.items()}), clasificador)

    # ── modelos ────────────────────────────────────────────────────────────
    def _perfiles(self, datos: Mapping) -> dict[str, PerfilModelo | None]:
        perfiles: dict[str, PerfilModelo | None] = {}
        for nombre, crudo in self._nombrados(datos, "modelos").items():
            lugar = _dentro("modelos", nombre)
            perfiles[nombre] = None
            if nombre in cat.MODELOS_RESERVADOS:
                self.error(lugar, f"{visible(nombre)} es un nombre reservado para el modelo del .env; usa otro")
            if not self._mapa(crudo, lugar):
                continue
            self._claves(crudo, lugar, ("proveedor", "modelo", "respaldo"), ("proveedor", "modelo"))
            proveedor = self._texto(crudo, "proveedor", lugar)
            if proveedor and proveedor not in cat.PROVEEDORES:
                self.error(f"{lugar}.proveedor", f"proveedor desconocido {visible(proveedor)}; "
                                                 f"opciones: {_lista(cat.PROVEEDORES)}")
            modelo = self._texto(crudo, "modelo", lugar)
            if modelo and not _MODELO.fullmatch(modelo):
                self.error(f"{lugar}.modelo", f"no es un nombre de modelo válido: {visible(modelo)}")
            respaldo = self._textos(crudo, "respaldo", lugar, vacia=True, que="proveedor", opciones=cat.PROVEEDORES)
            if proveedor and proveedor in respaldo:
                self.error(f"{lugar}.respaldo", f"{visible(proveedor)} ya es el proveedor principal del perfil")
            perfiles[nombre] = PerfilModelo(nombre, proveedor, modelo, respaldo)
        return perfiles

    # ── clasificador ───────────────────────────────────────────────────────
    def _clasificador(self, datos: Mapping) -> PerfilClasificador | None:
        lugar = "clasificador"
        if lugar not in datos:
            if self._clasifican:
                self.error("archivo", f"falta la clave «{lugar}» (proveedor y modelo), que necesitan los pasos: "
                                      f"{_lista(self._clasifican)}")
            return None
        if not self._clasifican:
            self.error(lugar, "ningún paso lo usa: agrega "
                              f"{' o '.join(n for n, p in cat.PIEZAS.items() if p.clasifica)}, o quítalo")
        crudo = datos[lugar]
        if not self._mapa(crudo, lugar):
            return None
        self._claves(crudo, lugar, ("proveedor", "modelo"), ("proveedor", "modelo"))
        proveedor, modelo = self._texto(crudo, "proveedor", lugar), self._texto(crudo, "modelo", lugar)
        if proveedor and proveedor not in cat.CLASIFICADORES:
            self.error(f"{lugar}.proveedor", f"clasificador desconocido {visible(proveedor)}; "
                                             f"opciones: {_lista(cat.CLASIFICADORES)}")
        elif proveedor and modelo and not re.fullmatch(cat.CLASIFICADORES[proveedor], modelo):
            self.error(f"{lugar}.modelo", "debe ser una versión fija con sus tres números, como «jev-1.13.0», "
                                          f"y es {visible(modelo)}")
        return PerfilClasificador(proveedor, modelo)

    def _pasos(self, pasos: tuple[Pieza, ...], rutas: Any, lugar: str) -> None:
        """Lo que piden los pasos que clasifican: tener sus rutas, ir después de los que
        contestan sin gastar y que rechazar exija más seguridad que elegir un tema."""
        rutas = rutas if isinstance(rutas, Mapping) else {}
        umbrales = {}
        for i, pieza in enumerate(pasos):
            definida = cat.PIEZAS[pieza.nombre]
            faltan = [r for r in definida.rutas if r not in rutas]
            if faltan:
                self.error(f"{lugar}.rutas", f"el paso «{pieza.nombre}» necesita rutas que faltan: {_lista(faltan)}")
            if not definida.clasifica:
                continue
            self._clasifican.append(pieza.nombre)
            umbrales[pieza.nombre] = tema = pieza.parametros.get("umbral")
            carga = pieza.parametros.get("umbral_carga")
            if tema and carga and carga < tema:
                self.error(f"{lugar}.pasos.{pieza.nombre}.umbral_carga",
                           f"es {visible(carga)} y debe ser al menos el umbral, {visible(tema)}: cambiar de agente exige "
                           "más seguridad que ofrecer unas herramientas")
            for tarde in (p.nombre for p in pasos[i + 1:] if p.nombre in _SIN_CLASIFICAR):
                self.error(f"{lugar}.pasos", f"«{tarde}» va antes de «{pieza.nombre}»: {_SIN_CLASIFICAR[tarde]} no se "
                                             "clasifica")
        elige = next((nombre for nombre in umbrales if nombre != "filtro_tema"), "")
        filtro, intencion = umbrales.get("filtro_tema"), umbrales.get(elige)
        if filtro and intencion and filtro > round(1 - intencion, 9):
            self.error(f"{lugar}.pasos.filtro_tema.umbral",
                       f"es {visible(filtro)} y, con {elige} en {visible(intencion)}, puede ser máximo "
                       f"{round(1 - intencion, 9)}: rechazar exige más seguridad que elegir un tema")

    # ── entradas ───────────────────────────────────────────────────────────
    def _entradas(self, datos: Mapping) -> dict[str, Entrada]:
        crudas = datos.get("entradas")
        if "entradas" not in datos or not self._mapa(crudas, "entradas"):
            return {}
        for clave in crudas:
            if clave not in cat.ENTRADAS:
                self.error("entradas", f"entrada desconocida {visible(clave)}; opciones: {_lista(cat.ENTRADAS)}")
        entradas = {}
        for nombre, definida in cat.ENTRADAS.items():
            if nombre not in crudas:
                self.error("entradas", f"falta la entrada «{nombre}»; las seis son obligatorias para que "
                                       "ninguna parte del asistente quede sin atender")
            elif self._mapa(crudas[nombre], f"entradas.{nombre}"):
                entradas[nombre] = self._entrada(nombre, definida, crudas[nombre])
        return entradas

    def _entrada(self, nombre: str, definida: cat.DefEntrada, cruda: Mapping) -> Entrada:
        lugar = f"entradas.{nombre}"
        es_imagen = cat.USOS[nombre].clase == cat.IMAGEN
        con_rutas = nombre == "texto"
        propias = ("agente", *(("rutas",) if con_rutas else ()), *(("instruccion",) if es_imagen else ()))
        self._claves(cruda, lugar, (*propias, *definida.partes),
                     () if con_rutas else propias)

        agente, instruccion, rutas = None, None, {}
        if con_rutas and "agente" in cruda and "rutas" in cruda:
            de_mas = cruda["rutas"] if isinstance(cruda["rutas"], Mapping) else ()
            self.error(lugar, "lleva «agente» o «rutas», no los dos: "
                              f"agente {visible(cruda['agente'])} y rutas {_lista(_seguros(de_mas))}")
        elif con_rutas and "agente" not in cruda and "rutas" not in cruda:
            self.error(lugar, "falta decir quién responde: lleva «agente» o «rutas»")
        if es_imagen:
            instruccion = self._texto(cruda, "instruccion", lugar) or None
        if "agente" in cruda:
            agente = self._usar_agente(cruda, lugar, nombre, instruccion)
        if con_rutas and "rutas" in cruda:
            rutas = self._rutas(cruda["rutas"], f"{lugar}.rutas")

        partes = {parte: self._piezas(cruda, parte, lugar, nombre) for parte in definida.partes}
        for pieza in definida.piezas_obligatorias:
            if not any(pieza == p.nombre for piezas in partes.values() for p in piezas):
                donde = cat.PIEZAS[pieza].parte
                self.error(f"{lugar}.{donde}", f"falta la pieza «{pieza}», obligatoria en esta entrada")
        self._pasos(partes.get("pasos", ()), cruda.get("rutas"), lugar)
        return Entrada(nombre, agente, instruccion, MappingProxyType(rutas), **partes)

    def _rutas(self, crudas: Any, lugar: str) -> dict[str, Ruta]:
        if not self._mapa(crudas, lugar):
            return {}
        rutas = {}
        if cat.RUTA_POR_DEFECTO not in crudas:
            self.error(lugar, f"falta la ruta «{cat.RUTA_POR_DEFECTO}», la que se usa cuando ninguna otra aplica; "
                              f"rutas: {_lista(_seguros(crudas))}")
        for nombre, cruda in crudas.items():
            suyo = _dentro(lugar, nombre)
            self._identificador(nombre, lugar)
            if not self._mapa(cruda, suyo):
                continue
            if "agentes" in cruda:
                rutas[nombre] = Ruta(nombre, varios=self._varios(nombre, cruda, suyo))
                continue
            self._claves(cruda, suyo, ("agente", "respuesta"), ())
            if ("agente" in cruda) == ("respuesta" in cruda):
                self.error(suyo, f"lleva «agente» o «respuesta», uno de los dos: {visible(dict(cruda))}")
                continue
            if "agente" in cruda:
                rutas[nombre] = Ruta(nombre, agente=self._usar_agente(cruda, suyo, "texto"))
                continue
            respuesta = self._texto(cruda, "respuesta", suyo)
            if respuesta and respuesta not in self._respuestas:
                self.error(f"{suyo}.respuesta", f"la respuesta {visible(respuesta)} no existe; "
                                                f"respuestas: {_lista(_seguros(self._respuestas))}")
            rutas[nombre] = Ruta(nombre, respuesta=respuesta)
        general = rutas.get(cat.RUTA_POR_DEFECTO)
        if general and general.respuesta and any(r.varios for r in rutas.values()):
            self.error(_dentro(lugar, cat.RUTA_POR_DEFECTO), "debe llevar a un agente: es el que responde si fallan "
                                                             f"los de «{cat.RUTA_MIXTA}»")
        return rutas

    def _varios(self, nombre: Any, cruda: Mapping, lugar: str) -> VariosAgentes:
        """La ruta de las mixtas: un agente por tema, a la vez, y otro que une lo que encuentran."""
        if nombre != cat.RUTA_MIXTA:
            self.error(lugar, f"solo la ruta «{cat.RUTA_MIXTA}» puede llevar «agentes»; aquí va «agente» o «respuesta»")
        self._claves(cruda, lugar, _CLAVES_VARIOS, _CLAVES_VARIOS)
        topes = {clave: self._numero(cruda, clave, lugar, parametro) if clave in cruda else 0
                 for clave, parametro in cat.TOPES_VARIOS.items()}
        agentes, suyo = {}, f"{lugar}.agentes"
        if self._mapa(cruda["agentes"], suyo):
            for tema in cruda["agentes"]:
                if tema == cat.RUTA_CARGA:
                    self.error(suyo, f"«{cat.RUTA_CARGA}» no puede ir aquí: registrar una medición no se mezcla con "
                                     "otra cosa")
                elif tema not in cat.TEMAS_A_LA_VEZ:
                    self.error(suyo, f"tema desconocido {visible(tema)}; opciones: {_lista(cat.TEMAS_A_LA_VEZ)}")
                else:
                    agentes[tema] = self._usar_agente(cruda["agentes"], suyo, "texto", clave=tema)
            distintos = list(dict.fromkeys(a for a in agentes.values() if a))
            if topes["max_agentes"] and len(distintos) > topes["max_agentes"]:
                self.error(suyo, f"son {len(distintos)} agentes ({_lista(_seguros(distintos))}) y max_agentes es "
                                 f"{topes['max_agentes']}")
            elif len(distintos) < cat.MIN_AGENTES_A_LA_VEZ and len(agentes) == len(cruda["agentes"]):
                self.error(suyo, f"deben ser al menos {cat.MIN_AGENTES_A_LA_VEZ} agentes distintos, y hay: "
                                 f"{_lista(_seguros(distintos))}")
        union = self._usar_agente(cruda, lugar, "union", clave="union")
        diccionario = self._valores(cat.DICCIONARIO_COMUN, cruda["diccionario"], f"{lugar}.diccionario") \
            if "diccionario" in cruda else {}
        return VariosAgentes(MappingProxyType(agentes), union, diccionario=MappingProxyType(diccionario), **topes)

    def _sin_carga_a_la_vez(self, rutas: Mapping[str, Ruta], agentes: Mapping[str, Agente | None]) -> None:
        """Quien registra mediciones no trabaja a la vez con otros, tampoco si entra con otro tema."""
        de_carga = rutas[cat.RUTA_CARGA].agente if cat.RUTA_CARGA in rutas else None
        for ruta in rutas.values():
            for tema, nombre in (ruta.varios.agentes if ruta.varios else {}).items():
                suyas = agentes[nombre].herramientas if agentes.get(nombre) else None
                if suyas and (suyas.disponibles is None or cat.HERRAMIENTA_DE_CARGA in suyas.disponibles):
                    motivo = f"tiene la herramienta «{cat.HERRAMIENTA_DE_CARGA}»"
                elif nombre and nombre == de_carga:
                    motivo = f"es el de la ruta «{cat.RUTA_CARGA}»"
                else:
                    continue
                self.error(f"entradas.texto.rutas.{ruta.nombre}.agentes.{tema}",
                           f"el agente {visible(nombre)} no puede ir aquí: {motivo}, y registrar una medición no se "
                           "mezcla con otra cosa")

    def _con_quien_detecte_los_temas(self, pasos: tuple[Pieza, ...], agentes: Mapping[str, Agente | None]) -> None:
        """Sin ese paso nunca habría temas: el agente ofrecería siempre todas sus herramientas y su prompt
        iría siempre completo, sin que nadie lo notara."""
        nombres = {p.nombre for p in pasos}
        for nombre, agente in agentes.items():
            if agente and agente.prompt_por_pregunta and not nombres.intersection(cat.PASOS_CON_TEMAS):
                self.error(f"{_dentro('agentes', nombre)}.{cat.OPCION_PROMPT}",
                           f"necesita el paso «{'» o «'.join(cat.PASOS_CON_TEMAS)}» en entradas.texto.pasos: sin temas, el "
                           "prompt va siempre completo")
            self._tema_claro(pasos, nombre, agente)
            if agente and not nombres.intersection(cat.PASOS_CON_TEMAS) \
                    and any(p.nombre == cat.PIEZA_SITIOS for p in agente.antes):
                self.error(f"{_dentro('agentes', nombre)}.antes.{cat.PIEZA_SITIOS}",
                           f"necesita el paso «{'» o «'.join(cat.PASOS_CON_TEMAS)}» en entradas.texto.pasos: es el que "
                           "dice qué temas toca la pregunta")
        if cat.PASO_TEMAS in nombres:
            return
        for nombre, agente in agentes.items():
            suyas = agente.herramientas if agente else None
            if suyas and suyas.primera_vuelta and suyas.primera_vuelta.por_tema is not None:
                self.error(f"{_dentro('agentes', nombre)}.herramientas.primera_vuelta.por_tema",
                           f"necesita el paso «{cat.PASO_TEMAS}» en entradas.texto.pasos: es el que dice qué temas toca "
                           "la pregunta")

    def _tema_claro(self, pasos: tuple[Pieza, ...], nombre: str, agente: Agente | None) -> None:
        """Necesita las probabilidades de los temas, y un tema claro tiene que ser uno detectado."""
        claro = next((p.parametros.get("tema_claro") for p in (agente.antes if agente else ())
                      if p.nombre == cat.PIEZA_DOCUMENTOS), None)
        if not claro:
            return
        lugar = f"{_dentro('agentes', nombre)}.antes.{cat.PIEZA_DOCUMENTOS}.tema_claro"
        paso = next((p for p in pasos if p.nombre in cat.PASOS_CON_TEMAS), None)
        if paso is None:
            self.error(lugar, f"necesita el paso «{'» o «'.join(cat.PASOS_CON_TEMAS)}» en entradas.texto.pasos: es el que "
                              "dice qué temas toca la pregunta")
        elif (umbral := paso.parametros.get("umbral")) and claro < umbral:
            self.error(lugar, f"es {visible(claro)} y debe ser al menos el umbral de «{paso.nombre}», {visible(umbral)}: un "
                              "tema claro es uno que se detectó")

    def _usar_agente(self, crudo: Mapping, lugar: str, uso: str, instruccion: str | None = None,
                     clave: str = "agente") -> str:
        """Lee en `clave` el nombre de un agente y anota que ese agente trabaja en `uso`."""
        agente = self._texto(crudo, clave, lugar)
        if not agente:
            return ""
        if agente not in self._agentes:
            self.error(f"{lugar}.{clave}", f"el agente {visible(agente)} no existe; "
                                           f"agentes: {_lista(_seguros(self._agentes))}")
            return agente
        self._usos.setdefault(agente, []).append((uso, lugar, instruccion))
        return agente

    # ── piezas ─────────────────────────────────────────────────────────────
    def _piezas(self, crudo: Mapping, parte: str, lugar: str, entrada: str) -> tuple[Pieza, ...]:
        if parte not in crudo:
            return ()
        lugar, lista = f"{lugar}.{parte}", crudo[parte]
        if not isinstance(lista, list):
            self.error(lugar, f"debe ser una lista de piezas, y es {_tipo(lista)}: {visible(lista)}")
            return ()
        piezas: list[Pieza] = []
        for elemento in lista:
            if isinstance(elemento, Mapping) and len(elemento) == 1:
                nombre, parametros = next(iter(elemento.items()))
            else:
                nombre, parametros = elemento, None
            if not isinstance(nombre, str):
                self.error(lugar, "cada pieza se escribe «nombre» o «nombre: { parámetros }», "
                                  f"y hay {visible(elemento)}")
                continue
            definida = cat.PIEZAS.get(nombre)
            if definida is None:
                self.error(lugar, f"pieza desconocida {visible(nombre)}; aquí pueden ir: "
                                  f"{_lista(_piezas_de(entrada, parte))}")
                continue
            if (definida.entrada, definida.parte) != (entrada, parte):
                self.error(lugar, f"la pieza «{nombre}» no va aquí, va en {_sitio(definida)}")
                continue
            if any(p.nombre == nombre for p in piezas):
                self.error(lugar, f"la pieza «{nombre}» está repetida")
                continue
            if tarde := next((p.nombre for p in piezas if p.nombre == definida.antes_de), None):
                self.error(lugar, f"la pieza «{nombre}» va antes de «{tarde}»")
                continue
            if otra := next((p.nombre for p in piezas if p.nombre == definida.en_vez_de
                             or cat.PIEZAS[p.nombre].en_vez_de == nombre), None):
                self.error(lugar, f"lleva «{otra}» o «{nombre}», no las dos: hacen lo mismo de otra forma")
                continue
            valores = self._parametros(nombre, definida, parametros, f"{lugar}.{nombre}")
            piezas.append(Pieza(nombre, MappingProxyType(valores)))
        return tuple(piezas)

    def _parametros(self, pieza: str, definida: cat.DefPieza, crudos: Any, lugar: str) -> dict[str, Any]:
        crudos = {} if crudos is None else crudos
        valores = self._valores(definida.parametros, crudos, lugar)
        if "agente" in definida.parametros and isinstance(crudos, Mapping) and "agente" in crudos:
            valores["agente"] = self._usar_agente(crudos, lugar, pieza, valores.get("instruccion"))
        return valores

    def _valores(self, definidos: Mapping[str, cat.Parametro], crudos: Any, lugar: str) -> dict[str, Any]:
        """Los parámetros ya comprobados, menos «agente», que depende de quién lo usa."""
        if not self._mapa(crudos, lugar):
            return {}
        self._claves(crudos, lugar, tuple(definidos), tuple(n for n, p in definidos.items() if not p.opcional),
                     que="parámetro")
        valores: dict[str, Any] = {}
        for nombre, parametro in definidos.items():
            if nombre not in crudos:
                continue
            if parametro.tipo in (cat.ENTERO, cat.DECIMAL):
                valores[nombre] = self._numero(crudos, nombre, lugar, parametro)
            elif parametro.tipo == cat.LISTA:
                valores[nombre] = self._textos(crudos, nombre, lugar, vacia=parametro.vacia,
                                               opciones=parametro.opciones or None)
            elif parametro.tipo == cat.INSTRUCCION:
                valores[nombre] = self._texto(crudos, nombre, lugar)
            elif parametro.tipo == cat.SI_O_NO:
                valores[nombre] = self._si_o_no(crudos, nombre, lugar)
        return valores

    # ── agentes ────────────────────────────────────────────────────────────
    def _agente(self, nombre: str, crudo: Any) -> Agente | None:
        lugar = _dentro("agentes", nombre)
        if not self._mapa(crudo, lugar):
            return None
        usos = self._usos.get(nombre, [])
        clases = list(dict.fromkeys(cat.USOS[uso].clase for uso, _, _ in usos))
        if len(clases) != 1:
            if usos:
                self.error(lugar, "un mismo agente no puede atender " + " y ".join(_QUE_ES[c] for c in clases)
                           + "; lo piden " + _lista(donde for _, donde, _ in usos))
            else:
                self.error(lugar, "ninguna entrada, ruta ni pieza usa este agente: conéctalo o quítalo")
            self._claves(crudo, lugar, (*dict.fromkeys(c for cs in _CLAVES_AGENTE.values() for c in cs),
                                        *cat.LIMITES), ("modelo",))
            self._modelo(crudo, lugar, None)
            self._que_dice(crudo, lugar)
            return None
        clase = clases[0]
        limites = tuple(dict.fromkeys(limite for uso, _, _ in usos for limite in cat.USOS[uso].limites))
        self._claves(crudo, lugar, (*_CLAVES_AGENTE[clase], *limites), ("modelo", *limites),
                     ajenas=("prompt", "instrucciones"))
        modelo = self._modelo(crudo, lugar, clase)
        self._que_dice(crudo, lugar, clase)

        fragmentos, prompt, instrucciones = (), "", {}
        if clase == cat.IMAGEN:
            if "instrucciones" in crudo:
                instrucciones = self._instrucciones(crudo, lugar, usos)
        elif "prompt" in crudo:
            fragmentos = self._leer_fragmentos(crudo, "prompt", lugar)
            prompt = unir([self._fragmentos[f] for f in fragmentos if f in self._fragmentos])
            for uso in dict.fromkeys(uso for uso, _, _ in usos):
                self._huecos(fragmentos, uso, f"{lugar}.prompt")

        herramientas, antes, ajustes, opciones, por_pregunta = None, (), (), {}, None
        if clase == cat.CHAT:
            if "herramientas" in crudo:
                herramientas = self._herramientas(crudo["herramientas"], f"{lugar}.herramientas")
            antes = self._piezas(crudo, "antes", lugar, "texto")
            self._con_su_herramienta(antes, herramientas, f"{lugar}.antes")
            self._fragmentos_sin_tema(antes, f"{lugar}.antes.{cat.PIEZA_DOCUMENTOS}")
            ajustes = self._piezas(crudo, "ajustes", lugar, "texto")
            self._clasifican += [p.nombre for p in ajustes if cat.PIEZAS[p.nombre].clasifica]
            if ajustes and "herramientas" not in crudo:
                self.error(f"{lugar}.ajustes", "cambian lo que reciben o devuelven las herramientas, y el agente no "
                                               "tiene ninguna")
            else:
                self._con_su_herramienta(ajustes, herramientas, f"{lugar}.ajustes")
            opciones = self._opciones(crudo, lugar)
            if opciones.get(cat.OPCION_REGISTRO):
                self._registro_exigible(crudo, herramientas, f"{lugar}.{cat.OPCION_REGISTRO}")
            if cat.OPCION_PROMPT in crudo:
                por_pregunta = self._prompt_por_pregunta(crudo, lugar, prompt, fragmentos, herramientas)
                fragmentos = (*fragmentos, *(b.fragmento for b in por_pregunta.bloques))
                prompt = unir([prompt, *(b.texto for b in por_pregunta.bloques)])
        topes ={limite: self._numero(crudo, limite, lugar, cat.LIMITES[limite]) for limite in limites
                 if limite in crudo}
        return Agente(nombre, modelo, fragmentos, prompt, MappingProxyType(instrucciones), herramientas, antes, ajustes,
                      **topes, **opciones, prompt_por_pregunta=por_pregunta)

    def _con_su_herramienta(self, piezas: Iterable[Pieza], herramientas: Herramientas | None, lugar: str) -> None:
        for pieza in piezas:
            necesaria = cat.PIEZAS[pieza.nombre].herramienta
            tiene = herramientas and (herramientas.disponibles is None or necesaria in herramientas.disponibles)
            if necesaria and not tiene:
                self.error(lugar, f"la pieza «{pieza.nombre}» necesita la herramienta «{necesaria}», y el agente no la "
                                  "tiene en herramientas.disponibles")

    def _fragmentos_sin_tema(self, antes: Iterable[Pieza], lugar: str) -> None:
        """`tema_claro` y `max_fragmentos_sin_tema` van juntas: una sola no haría nada."""
        suyos = next((p.parametros for p in antes if p.nombre == cat.PIEZA_DOCUMENTOS), {})
        claro, sin_tema = "tema_claro", "max_fragmentos_sin_tema"
        if (claro in suyos) != (sin_tema in suyos):
            self.error(lugar, f"«{claro}» y «{sin_tema}» van juntos: falta «{sin_tema if claro in suyos else claro}»")
        if "campo_sin_termino" in suyos and claro not in suyos:
            self.error(f"{lugar}.campo_sin_termino", f"necesita «{claro}»: sin él se busca en todas las preguntas")
        maximo = suyos.get("max_fragmentos")
        if maximo and suyos.get(sin_tema, 0) > maximo:
            self.error(f"{lugar}.{sin_tema}", f"es {visible(suyos[sin_tema])} y max_fragmentos es {visible(maximo)}: sin "
                                              "un tema claro no se entrega más que con él")

    def _opciones(self, crudo: Mapping, lugar: str) -> dict[str, bool | int]:
        opciones: dict[str, bool | int] = {opcion: self._si_o_no(crudo, opcion, lugar)
                                           for opcion in cat.OPCIONES if opcion in crudo}
        if cat.OPCION_CONSULTAS in crudo:
            opciones[cat.OPCION_CONSULTAS] = self._numero(crudo, cat.OPCION_CONSULTAS, lugar, cat.CONSULTAS_A_LA_VEZ)
        for opcion in (o for o, encendida in opciones.items() if encendida):
            if "herramientas" not in crudo:
                self.error(f"{lugar}.{opcion}", "es para agentes con herramientas, y este no tiene ninguna")
            elif opcion == cat.OPCION_CIERRE and crudo.get("max_vueltas") == 1:
                self.error(f"{lugar}.{opcion}", "con «max_vueltas: 1» la única vuelta sería la del cierre y el agente "
                                                "nunca podría usar sus herramientas; pon al menos 2")
        return opciones

    def _registro_exigible(self, crudo: Mapping, herramientas: Herramientas | None, lugar: str) -> None:
        """Sin la herramienta o sin vueltas para llamarla, la opción no haría nada y nadie lo notaría."""
        if herramientas and herramientas.disponibles is not None \
                and cat.HERRAMIENTA_DE_CARGA not in herramientas.disponibles:
            self.error(lugar, f"necesita la herramienta «{cat.HERRAMIENTA_DE_CARGA}», y el agente no la tiene en "
                              "herramientas.disponibles")
        vueltas = crudo.get("max_vueltas")
        if isinstance(vueltas, int) and 0 < vueltas < cat.MIN_VUELTAS_REGISTRO:
            self.error(lugar, f"con «max_vueltas: {vueltas}» no alcanza para volver a pedir la herramienta y responder "
                              f"con lo que diga; pon al menos {cat.MIN_VUELTAS_REGISTRO}")

    def _que_dice(self, crudo: Mapping, lugar: str, clase: str | None = None) -> None:
        """Un agente trae «prompt» (texto) o «instrucciones» (imágenes), según dónde trabaja."""
        tiene = [clave for clave in ("prompt", "instrucciones") if clave in crudo]
        if not tiene:
            self.error(lugar, "falta «prompt» (o «instrucciones», si recibe imágenes): el agente no sabría qué hacer")
        elif len(tiene) == 2:
            self.error(lugar, "lleva «prompt» o «instrucciones», no los dos")
        elif clase and (clase == cat.IMAGEN) != (tiene[0] == "instrucciones"):
            correcta = "instrucciones" if clase == cat.IMAGEN else "prompt"
            self.error(lugar, f"atiende {_QUE_ES[clase]}, así que lleva «{correcta}» y no «{tiene[0]}»")

    def _modelo(self, crudo: Mapping, lugar: str, clase: str | None) -> str:
        modelo = self._texto(crudo, "modelo", lugar)
        lugar = f"{lugar}.modelo"
        if not modelo:
            return modelo
        if modelo not in cat.MODELOS_RESERVADOS and modelo not in self._modelos:
            self.error(lugar, f"el perfil de modelo {visible(modelo)} no existe; opciones: "
                              f"{_lista((*cat.MODELOS_RESERVADOS, *_seguros(self._modelos)))}")
            return modelo
        perfil = self._modelos.get(modelo) if modelo not in cat.MODELOS_RESERVADOS else None
        if clase == cat.IMAGEN:
            regla = f"el agente recibe imágenes y solo acepta {cat.ENV_IMAGENES} o un perfil de gemini sin respaldo"
            if modelo == cat.ENV_TEXTO:
                self.error(lugar, f"{regla}, y tiene {visible(modelo)}")
            elif perfil and perfil.proveedor != cat.PROVEEDOR_IMAGENES:
                self.error(lugar, f"{regla}, y el perfil {visible(modelo)} es de {visible(perfil.proveedor)}")
            if perfil and perfil.respaldo:
                self.error(lugar, f"{regla}, y el perfil {visible(modelo)} tiene respaldo "
                                  f"{visible(', '.join(perfil.respaldo))}")
        elif clase and modelo == cat.ENV_IMAGENES:
            self.error(lugar, f"{visible(modelo)} es solo para agentes que reciben imágenes; "
                              f"usa {cat.ENV_TEXTO} o un perfil de «modelos»")
        return modelo

    # ── prompts ────────────────────────────────────────────────────────────
    def _leer_fragmentos(self, crudo: Mapping, clave: str, lugar: str) -> tuple[str, ...]:
        """Los nombres de la lista, después de comprobar que cada fragmento existe."""
        nombres = self._textos(crudo, clave, lugar, que="fragmento")
        for nombre in nombres:
            self._fragmento(nombre, f"{lugar}.{clave}")
        return nombres

    def _fragmento(self, nombre: str, lugar: str) -> str:
        """El texto de un fragmento; vacío si no existe."""
        texto = self._fragmentos.get(nombre)
        if texto is None:
            self.error(lugar, f"el fragmento {visible(nombre)} no existe en prompts/; "
                              f"fragmentos: {_lista(sorted(self._fragmentos))}")
        elif not texto.strip():
            self.error(lugar, f"el fragmento {visible(nombre)} está vacío")
        elif parece_llave(texto):
            self.error(lugar, f"el fragmento {visible(nombre)} trae un valor con aspecto de llave")
        return texto or ""

    def _prompt_por_pregunta(self, crudo: Mapping, lugar: str, base: str, fijos: tuple[str, ...],
                             herramientas: Herramientas | None) -> PromptPorPregunta:
        """Los bloques que se suman a `prompt`. Se revisan igual con `activo: false`: volver a encenderlo
        es cambiar esa línea y nada más."""
        lugar, crudo = f"{lugar}.{cat.OPCION_PROMPT}", crudo[cat.OPCION_PROMPT]
        if not self._mapa(crudo, lugar):
            return PromptPorPregunta(False, base, ())
        self._claves(crudo, lugar, ("activo", "bloques"), ("activo", "bloques"))
        activo = self._si_o_no(crudo, "activo", lugar) if "activo" in crudo else False
        suyo, bloques, usados = f"{lugar}.bloques", [], set(fijos)
        crudos = crudo.get("bloques", {})
        if not self._mapa(crudos, suyo):
            crudos = {}
        elif "bloques" in crudo and not crudos:
            self.error(suyo, "no hay ninguno: agrega los que dependen de la pregunta, o quita la opción")
        for nombre, cruda in crudos.items():
            self._identificador(nombre, suyo)
            bloque = self._bloque(nombre, cruda, _dentro(suyo, nombre), herramientas)
            if bloque is None:
                continue
            if bloque.fragmento in usados:
                self.error(f"{_dentro(suyo, nombre)}.fragmento", f"{visible(bloque.fragmento)} ya va en el prompt de este "
                                                                 "agente: le llegaría dos veces al modelo")
            usados.add(bloque.fragmento)
            bloques.append(bloque)
        return PromptPorPregunta(activo, base, tuple(bloques))

    def _bloque(self, nombre: Any, crudo: Any, lugar: str, herramientas: Herramientas | None) -> BloquePrompt | None:
        if not self._mapa(crudo, lugar):
            return None
        self._claves(crudo, lugar, ("fragmento", *_CUANDO_VA_EL_BLOQUE), ("fragmento",))
        condiciones = [clave for clave in _CUANDO_VA_EL_BLOQUE if clave in crudo]
        if len(condiciones) != 1:
            self.error(lugar, "lleva «con_herramientas» o «al_pedir_excel», " + (
                "no las dos" if condiciones else "y falta decir cuándo va: si va siempre, su fragmento es de «prompt»"))
        excel = "al_pedir_excel" in crudo and self._si_o_no(crudo, "al_pedir_excel", lugar)
        if crudo.get("al_pedir_excel") is False:
            self.error(f"{lugar}.al_pedir_excel", "solo admite true: con false el bloque no iría nunca en la primera vuelta")
        if "con_herramientas" in crudo and herramientas is None:
            self.error(f"{lugar}.con_herramientas", "es para agentes con herramientas, y este no tiene ninguna")
        suyas = self._del_agente(crudo, "con_herramientas", lugar, herramientas.disponibles if herramientas else None)
        fragmento = self._texto(crudo, "fragmento", lugar)
        if not fragmento:
            return None
        texto = self._fragmento(fragmento, f"{lugar}.fragmento")
        self._huecos([fragmento], "texto", f"{lugar}.fragmento")
        return BloquePrompt(nombre, fragmento, texto, suyas, excel)

    def _huecos(self, fragmentos: Iterable[str], uso: str, lugar: str) -> None:
        """Los huecos los fija el catálogo por uso: uno de más llegaría tal cual al
        modelo (o haría fallar el relleno) y uno de menos le quitaría un dato."""
        definido = cat.USOS[uso]
        presentes: set[str] = set()
        existentes = [f for f in fragmentos if f in self._fragmentos]
        for nombre in existentes:
            try:
                suyos = huecos(self._fragmentos[nombre], definido.relleno)
            except ValueError:
                self.error(lugar, f"en el fragmento {visible(nombre)} hay llaves «{{ }}» que no son un hueco; "
                                  f"para «{uso}» las literales van dobles: «{{{{ }}}}»")
                return
            for hueco in sorted(suyos - set(definido.huecos)):
                self.error(lugar, f"hueco desconocido {visible('{' + hueco + '}')} en el fragmento {visible(nombre)}; "
                                  f"«{uso}» rellena: {_lista(definido.huecos)}")
            presentes |= suyos
        for hueco in definido.huecos:
            if existentes and hueco not in presentes:
                self.error(lugar, f"falta el hueco «{{{hueco}}}», que «{uso}» necesita, en {_lista(existentes)}")

    def _instrucciones(self, crudo: Mapping, lugar: str, usos: list[tuple[str, str, str | None]]) -> dict[str, str]:
        nombres = self._leer_fragmentos(crudo, "instrucciones", lugar)
        for uso, donde, instruccion in usos:
            if not instruccion:
                continue  # ya se informó que falta
            if instruccion not in nombres:
                self.error(f"{donde}.instruccion", f"{lugar} no tiene la instrucción {visible(instruccion)}; "
                                                   f"tiene: {_lista(_seguros(nombres))}")
            else:
                self._huecos([instruccion], uso, f"{lugar}.instrucciones")
        return {nombre: self._fragmentos[nombre] for nombre in nombres if nombre in self._fragmentos}

    # ── herramientas ───────────────────────────────────────────────────────
    def _herramientas(self, crudas: Any, lugar: str) -> Herramientas | None:
        if not self._mapa(crudas, lugar):
            return None
        self._claves(crudas, lugar, ("disponibles", "primera_vuelta", "descripciones"), ("disponibles",))
        disponibles = None
        if crudas.get("disponibles") != cat.TODAS:
            disponibles = self._nombres_herramientas(crudas, "disponibles", lugar)
        primera = None
        if "primera_vuelta" in crudas and self._mapa(crudas["primera_vuelta"], f"{lugar}.primera_vuelta"):
            primera = self._primera_vuelta(crudas["primera_vuelta"], f"{lugar}.primera_vuelta", disponibles)
        archivo, cortas = None, None
        if "descripciones" in crudas:
            archivo = self._texto(crudas, "descripciones", lugar)
            cortas = self._cortas(archivo, f"{lugar}.descripciones") if archivo else None
        return Herramientas(disponibles, primera, archivo, cortas)

    def _primera_vuelta(self, cruda: Mapping, lugar: str, disponibles: tuple[str, ...] | None) -> PrimeraVuelta:
        self._claves(cruda, lugar, (*_ELIGEN_PRIMERA_VUELTA, *_LISTAS_PRIMERA_VUELTA, "despues"), ())
        eligen = [clave for clave in _ELIGEN_PRIMERA_VUELTA if clave in cruda]
        if len(eligen) != 1:
            self.error(lugar, "lleva «mas_parecidas», «por_tema» o «solo», " + (
                "no más de una: son formas de elegir las mismas herramientas" if eligen else "y falta decir cuál"))
        listas = {clave: self._del_agente(cruda, clave, lugar, disponibles, vacia=True)
                  for clave in _LISTAS_PRIMERA_VUELTA}
        mas_parecidas = self._numero(cruda, "mas_parecidas", lugar, cat.MAS_PARECIDAS) \
            if "mas_parecidas" in cruda else None
        por_tema = self._paquetes(cruda["por_tema"], f"{lugar}.por_tema", disponibles) if "por_tema" in cruda else None
        solo = self._del_agente(cruda, "solo", lugar, disponibles) if "solo" in cruda else None
        despues = self._del_agente(cruda, "despues", lugar, disponibles, vacia=True) if "despues" in cruda else None
        return PrimeraVuelta(mas_parecidas, **listas, por_tema=por_tema, solo=solo, despues=despues)

    def _paquetes(self, crudos: Any, lugar: str, disponibles: tuple[str, ...] | None) -> Mapping[str, tuple[str, ...]]:
        """Un paquete de herramientas por tema. Van todos y ninguno vacío: a las preguntas de un tema sin
        el suyo les faltarían sus herramientas en la primera vuelta, y nadie lo notaría."""
        if not self._mapa(crudos, lugar):
            return MappingProxyType({})
        for tema in crudos:
            if tema not in cat.TEMAS:
                self.error(lugar, f"tema desconocido {visible(tema)}; opciones: {_lista(cat.TEMAS)}")
        faltan = [tema for tema in cat.TEMAS if tema not in crudos]
        if faltan:
            self.error(lugar, f"cada tema lleva su paquete de herramientas, y falta el de: {_lista(faltan)}")
        return MappingProxyType({tema: self._del_agente(crudos, tema, lugar, disponibles)
                                 for tema in cat.TEMAS if tema in crudos})

    def _del_agente(self, crudo: Mapping, clave: str, lugar: str, disponibles: tuple[str, ...] | None,
                    vacia: bool = False) -> tuple[str, ...]:
        """Una lista de herramientas que además deben estar entre las disponibles del agente."""
        nombres = self._nombres_herramientas(crudo, clave, lugar, vacia=vacia)
        for herramienta in nombres:
            if disponibles and herramienta in cat.HERRAMIENTAS and herramienta not in disponibles:
                self.error(f"{lugar}.{clave}", f"{visible(herramienta)} no está en las disponibles del agente")
        return nombres

    def _cortas(self, nombre: str, lugar: str) -> Mapping[str, DescripcionCorta] | None:
        """Las descripciones cortas del archivo pedido. Que falte una herramienta no es un error
        (se declara con la original y se avisa); que sobre un nombre sí: está mal escrito."""
        if nombre not in self._descripciones:
            self.error(lugar, f"no existe el archivo de descripciones {visible(nombre)}; "
                              f"archivos: {_lista(sorted(self._descripciones))}")
            return None
        datos, previos = self._descripciones[nombre]
        lugar = f"herramientas/{nombre}.yaml"
        for previo in previos:
            self.error(lugar, previo)
        if previos and datos is None:
            return None
        con_llaves = lugares_con_llaves(datos)
        for donde in con_llaves:
            self.error(lugar, f"{donde}: hay un valor con aspecto de llave de proveedor. Las llaves van solo en el .env")
        if con_llaves or not self._mapa(datos, lugar):
            return None
        cortas = {}
        for herramienta, cruda in datos.items():
            suyo = _dentro(lugar, herramienta)
            if herramienta not in cat.HERRAMIENTAS:
                self.error(lugar, f"herramienta desconocida {visible(herramienta)}; opciones: {_lista(cat.HERRAMIENTAS)}")
            elif self._mapa(cruda, suyo):
                self._claves(cruda, suyo, ("descripcion", "parametros"), ("descripcion",))
                descripcion = self._texto(cruda, "descripcion", suyo) if "descripcion" in cruda else ""
                parametros = cruda.get("parametros", {})
                if not self._mapa(parametros, f"{suyo}.parametros"):
                    parametros = {}
                for parametro, texto in parametros.items():
                    if not isinstance(parametro, str) or not isinstance(texto, str):
                        self.error(f"{suyo}.parametros", f"{visible(parametro)} debe ser un nombre con un texto")
                cortas[herramienta] = DescripcionCorta(descripcion, MappingProxyType(dict(parametros)))
        return MappingProxyType(cortas)

    def _nombres_herramientas(self, crudo: Mapping, clave: str, lugar: str, vacia: bool = False) -> tuple[str, ...]:
        nombres = self._textos(crudo, clave, lugar, vacia=vacia, que="herramienta",
                               opciones=(*cat.HERRAMIENTAS, *cat.HERRAMIENTAS_OCULTAS), mostrar=cat.HERRAMIENTAS)
        for nombre in nombres:
            if nombre in cat.HERRAMIENTAS_OCULTAS:
                self.error(f"{lugar}.{clave}", f"{visible(nombre)} solo se ejecuta cuando la persona escribe "
                                               "«confirmo»: ningún agente la puede tener")
        return nombres

    # ── lectura de valores ─────────────────────────────────────────────────
    def _mapa(self, valor: Any, lugar: str) -> bool:
        if isinstance(valor, Mapping):
            return True
        self.error(lugar, f"debe ser un mapa «clave: valor», y es {_tipo(valor)}: {visible(valor)}")
        return False

    def _claves(self, crudo: Mapping, lugar: str, permitidas: tuple[str, ...], obligatorias: tuple[str, ...],
                que: str = "clave", ajenas: tuple[str, ...] = ()) -> None:
        """Ni una clave de más (sería un error de escritura que nadie notaría) ni una de
        menos. `ajenas`: las que otra regla ya informa con un mensaje mejor."""
        a = "o" if que == "parámetro" else "a"
        for clave in crudo:
            if clave not in permitidas and clave not in ajenas:
                self.error(lugar, f"{que} desconocid{a} {visible(clave)}; opciones: {_lista(permitidas)}")
        for clave in obligatorias:
            if clave not in crudo:
                self.error(lugar, f"falta {'el' if a == 'o' else 'la'} {que} «{clave}»")

    def _texto(self, crudo: Mapping, clave: Any, lugar: str) -> str:
        """El texto de una clave; vacío si no está (lo informa _claves) o no sirve."""
        if clave not in crudo:
            return ""
        valor = crudo[clave]
        if isinstance(valor, str) and valor.strip():
            return valor
        self.error(_dentro(lugar, clave), f"debe ser un texto, y es {_tipo(valor)}: {visible(valor)}")
        return ""

    def _textos(self, crudo: Mapping, clave: str, lugar: str, vacia: bool = False, que: str = "valor",
                opciones: tuple[str, ...] | None = None, mostrar: tuple[str, ...] | None = None) -> tuple[str, ...]:
        if clave not in crudo:
            return ()
        lista, lugar = crudo[clave], f"{lugar}.{clave}"
        if not isinstance(lista, list):
            self.error(lugar, f"debe ser una lista «[a, b]», y es {_tipo(lista)}: {visible(lista)}")
            return ()
        if not lista and not vacia:
            self.error(lugar, "la lista está vacía")
        textos: list[str] = []
        for valor in lista:
            if not isinstance(valor, str) or not valor.strip():
                self.error(lugar, f"cada {que} debe ser un texto, y hay {_tipo(valor)}: {visible(valor)}")
            elif valor in textos:
                self.error(lugar, f"{que} repetid{'a' if que == 'herramienta' else 'o'}: {visible(valor)}")
            elif opciones is not None and valor not in opciones:
                self.error(lugar, f"{que} desconocid{'a' if que == 'herramienta' else 'o'} {visible(valor)}; "
                                  f"opciones: {_lista(mostrar or opciones)}")
            else:
                textos.append(valor)
        return tuple(textos)

    def _numero(self, crudo: Mapping, clave: str, lugar: str, parametro: cat.Parametro) -> int | float:
        valor, lugar = crudo[clave], f"{lugar}.{clave}"
        entero = parametro.tipo == cat.ENTERO
        # En Python True es un entero: sin esto «max_vueltas: true» valdría 1.
        if isinstance(valor, bool) or not isinstance(valor, int if entero else (int, float)):
            self.error(lugar, f"debe ser un número {'entero' if entero else 'decimal'}, "
                              f"y es {_tipo(valor)}: {visible(valor)}")
            return 0
        if not parametro.minimo <= valor <= parametro.maximo:  # NaN tampoco pasa
            self.error(lugar, f"debe estar entre {parametro.minimo} y {parametro.maximo}, y es {visible(valor)}")
            return 0
        return valor if entero else float(valor)

    def _si_o_no(self, crudo: Mapping, clave: str, lugar: str) -> bool:
        valor = crudo[clave]
        if isinstance(valor, bool):
            return valor
        self.error(f"{lugar}.{clave}", f"debe ser true o false, y es {_tipo(valor)}: {visible(valor)}")
        return False

    def _nombrados(self, datos: Mapping, clave: str) -> Mapping[str, Any]:
        """Una sección opcional cuyas claves son nombres que pone quien escribe el archivo."""
        if clave not in datos or not self._mapa(datos[clave], clave):
            return {}
        for nombre in datos[clave]:
            self._identificador(nombre, clave)
        return {nombre: valor for nombre, valor in datos[clave].items() if isinstance(nombre, str)}

    def _identificador(self, nombre: Any, lugar: str) -> None:
        if not isinstance(nombre, str) or not IDENTIFICADOR.fullmatch(nombre):
            self.error(lugar, "los nombres van en minúsculas, sin tildes ni espacios (letras, números y «_», "
                              f"empezando por letra), y hay {visible(nombre)}")


def _tipo(valor: Any) -> str:
    if valor is None:
        return "nada"
    if isinstance(valor, bool):
        return "un sí/no"
    if isinstance(valor, str):
        return "un texto"
    if isinstance(valor, int):
        return "un número entero"
    if isinstance(valor, float):
        return "un número decimal"
    if isinstance(valor, Mapping):
        return "un mapa"
    return "una lista" if isinstance(valor, (list, tuple)) else "otro tipo de valor"


def _seguros(nombres: Iterable[Any]) -> list[str]:
    """Nombres que se pueden poner en un mensaje: en una línea, cortos y sin los que parecen llaves."""
    return ["(oculto)" if parece_llave(str(n)) else " ".join(str(n).split())[:60] for n in nombres]


def _piezas_de(entrada: str, parte: str) -> list[str]:
    return [n for n, p in cat.PIEZAS.items() if (p.entrada, p.parte) == (entrada, parte)]


def _sitio(pieza: cat.DefPieza) -> str:
    if pieza.parte in cat.PARTES_DE_AGENTE:
        return f"«{pieza.parte}» de un agente de chat"
    return f"entradas.{pieza.entrada}.{pieza.parte}"
