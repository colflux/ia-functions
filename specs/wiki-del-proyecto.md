# La wiki del proyecto como fuente del asistente

## Introducción

El asistente usa como fuente la wiki del proyecto, https://colflux.github.io/context/: la
portada, las secciones públicas y los PDF que enlazan esas páginas. La wiki se vuelve a leer
sola cada día, y solo se recalcula lo que cambió.

## Contexto

La wiki reúne lo que es COLFLUX como proyecto: presentación, objetivos, gestión,
roadmap y catálogo de funcionalidades, cómo se mide el carbono, el diplomado,
territorios, encuentros, noticias, preguntas frecuentes y la arquitectura de la
plataforma. Hasta ahora el asistente no la conocía. A preguntas como «¿qué es
COLFLUX?» o «¿qué es el flujo de carbono?» respondía con el párrafo del prompt o
decía que no tenía información.

Decisiones:

- **Solo lo público.** Se indexan la portada (`/`, solo esa página) y las secciones
  `conocimiento/`, `social/`, `faq/`, `guias/`, `institucional/` y `roles/`, con todo lo que
  hay bajo cada una. Lo demás de la wiki, como «conceptos» y la documentación interna y las
  tareas del equipo, queda fuera. Un PDF entra solo si lo enlaza una página permitida.
  La lista sale de `WIKI_SECCIONES` (en `.env.example` y en `app/config.py`): «/» es la
  portada y cada entrada con barra final es una sección. Esta decisión reemplaza la de
  «toda la wiki», que se tomó antes de revisar qué publica la wiki (D-02 y D-03 del plan
  «Subir la precisión de un-agente»).
- **Requisitos y roadmap, marcados como planeados.** Si una sección permitida es
  `requisitos/` o `roadmap/`, sus páginas llevan la marca «PLANEADO» en su encabezado, para
  que el modelo no las presente como funciones que ya existen. Hoy ninguna de las dos está
  en la lista.
- **Actualización automática diaria.**

## Qué hace

### Lectura de la wiki

La wiki es un sitio MkDocs Material, y `search/search_index.json` trae el texto de
todas sus páginas por secciones. `domain/services/wiki.py` (`SincronizadorWiki`):

1. Descarga el índice y arma el texto de cada página: título, URL y secciones en texto
   plano, con listas y tablas legibles.
2. El índice no trae enlaces, así que descarga el HTML de cada página, busca los
   enlaces a PDF y los lee con el mismo extractor de la subida de archivos
   (`extraer_texto`).
3. Parte cada página por apartados (`partir_apartados` en `chunking.py`): junta apartados
   vecinos completos, cada uno con su título, hasta 1.400 caracteres, y solo parte el que no
   cabe. Cada fragmento lleva al comienzo el título de la página, y en su campo `section` los
   nombres de todos sus apartados. Los PDF se parten como texto corrido (`partir_texto`).
4. Guarda cada fragmento en la colección `documents` con su **URL como fuente**. Cada
   vector se guarda con el modelo que lo calculó. `buscar_documentos` los encuentra junto
   a los archivos subidos, y el chat muestra la URL en «fuentes».

### Solo lo que cambió

- `RagService.actualizar_fuente` compara los fragmentos nuevos con los guardados. Si
  son iguales no recalcula nada; si cambiaron, calcula los vectores y reemplaza la
  fuente en una sola transacción (`VectorStore.reemplazar`). Nunca queda una página a
  medias.
- Las páginas que ya no están en la wiki, o que dejaron de estar en `WIKI_SECCIONES`, se
  retiran del índice. Así sale la documentación interna que se indexaba antes de esa lista.
- Con la partición nueva, todas las páginas se recalculan una vez, en la primera
  sincronización, aunque su contenido no haya cambiado. Después vuelve a ser solo lo que
  cambia. Lo que se compara es el texto de los fragmentos, no su apartado: por eso el
  encabezado va ahora seguido de un salto de línea y no de dos, que al vector le da igual.
- Si la wiki no responde o el índice llega vacío, no se borra nada. Si un PDF o una
  página no se pudo leer, lo que ya estaba indexado se conserva.

### Cuándo se sincroniza

- Cada `WIKI_INTERVALO_HORAS` (24 por defecto). La primera vez que se usa
  `buscar_documentos` después de ese intervalo, la sincronización arranca en un hilo
  aparte y la pregunta no espera. Tras reiniciar el asistente se revisa en la primera
  búsqueda; como solo se recalcula lo que cambió, cuesta poco.
- `python -m app.scripts.sincronizar_wiki` sincroniza de inmediato y muestra qué se
  actualizó. Se usa para la primera carga o después de cambiar la wiki.
- `WIKI_URL` vacío desactiva la wiki.

### Asistente

- La descripción de `buscar_documentos` nombra los temas de la wiki, para que el
  enrutador de herramientas la elija ante preguntas sobre el proyecto.
- Regla en el prompt: lo que es COLFLUX como proyecto se busca en la wiki y se dice
  que sale de ahí.

### Archivos

| Archivo | Cambio |
|---------|--------|
| `app/domain/services/wiki.py` | Nuevo: lectura y sincronización |
| `app/adapters/web/descarga_publica.py` | Nuevo: descarga HTTP (30 s, máx. 25 MB) |
| `app/scripts/sincronizar_wiki.py` | Nuevo: sincronización manual |
| `app/domain/services/rag_service.py` | `actualizar_fuente` |
| `app/domain/ports/vector_store.py`, `adapters/vectorstore/pgvector_store.py` | `fragmentos`, `reemplazar` |
| `app/adapters/tools/rag_tool_provider.py` | Descripción y disparo de la sincronización |
| `app/bootstrap/container.py`, `app/config.py`, `.env.example` | `get_wiki`, `WIKI_URL`, `WIKI_INTERVALO_HORAS` |
| `app/domain/services/agent_orchestrator.py` | Regla del prompt |

## Plan por fases

1. **Lectura e indexación** de páginas y PDF, con reemplazo por fuente.
2. **Sincronización diaria** sin bloquear el chat y script manual.
3. **Uso en el asistente**: descripción de la herramienta y regla del prompt.
4. **Futuro**: si la wiki crece mucho, sincronizar desde el push del repositorio de
   la wiki (webhook) en vez de revisar cada día.

## Verificación

- Pruebas locales con el índice real de la wiki (24 páginas): texto por página
  correcto, segunda pasada sin cambios (0 actualizadas), página retirada de la wiki
  retirada del índice, página caída sin borrar los PDF, archivos subidos
  (`documentos/`) sin tocar.
- Laboratorio: `sincronizar_wiki` y preguntas «¿qué es COLFLUX?», «¿qué es el flujo de
  carbono?», «¿cuál es el roadmap?», «¿cómo se mide el carbono?», con la URL de la wiki
  en fuentes.

## Al desplegar

- Reiniciar `api` (sin dependencias nuevas; `mcp-backend` no cambia).
- Sin variables obligatorias: por defecto usa https://colflux.github.io/context/ cada 24 h.
- Primera carga: `docker exec ia-functions-api-1 python -m app.scripts.sincronizar_wiki`.
