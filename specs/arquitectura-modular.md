# Arquitectura modular: el asistente descrito en un YAML

## Problema

El comportamiento del asistente está repartido en constantes de siete archivos: el prompt del
chat y sus vueltas en `agent_orchestrator.py`, cuántas herramientas se declaran en
`tool_router.py`, la revisión de archivos en `carga_documentos.py` y `validacion_datos.py`, el
filtro de los grupos en `filtro_descripciones.py` y las imágenes en `adapters/vision/`. Probar
otra forma de armarlo (otro modelo para una parte, varios agentes en el chat, otro umbral)
obliga a tocar código, y comparar dos formas obliga a tener dos versiones del código.

## Qué cambia

Una **arquitectura** es un archivo `app/arquitecturas/<nombre>.yaml` que describe todo el
asistente: por dónde entra cada cosa, qué agente la atiende, con qué modelo, prompt,
herramientas y límites, y qué se hace antes y después. El archivo solo **combina piezas de un
catálogo cerrado** que vive en el código; no trae condiciones, fórmulas ni código.
`actual.yaml` es el bot de hoy.

| Dónde | Qué |
|---|---|
| `app/domain/arquitectura/definicion.py` | Clases inmutables de la definición ya validada y `ErrorArquitectura` |
| `app/domain/arquitectura/catalogo.py` | Entradas, piezas, parámetros con su rango, herramientas y proveedores conocidos |
| `app/domain/arquitectura/validacion.py` | Las reglas de este documento. Recibe datos, no archivos |
| `app/domain/arquitectura/prompts.py` | Unir fragmentos y rellenar huecos (`rellenar`) |
| `app/domain/arquitectura/llaves.py` | Detectar y ocultar valores con aspecto de llave |
| `app/adapters/arquitectura/cargador.py` | `cargar_arquitectura(nombre)`: lee el YAML y los fragmentos |
| `app/arquitecturas/` | Los YAML, y en `prompts/` un `.txt` por fragmento |

Esta parte define el formato y su validación. El motor que lo ejecuta y la variable que elige la
arquitectura se conectan en las tareas siguientes; mientras tanto el bot sigue usando sus
constantes, y una prueba comprueba que `actual.yaml` dice lo mismo que ellas.

## Formato

`actual.yaml` usa casi todo. Este ejemplo muestra además lo que `actual.yaml` no usa: perfiles de
modelo, rutas, una respuesta fija y varios agentes de chat.

```yaml
nombre: por-intencion          # igual al nombre del archivo
descripcion: Un agente para los datos y otro para lo demás

modelos:                       # opcional
  principal: { proveedor: cerebras, modelo: gpt-oss-120b, respaldo: [groq, gemini] }
  liviano:   { proveedor: gemini, modelo: gemini-3.5-flash-lite }

respuestas:                    # opcional: textos que se responden sin llamar al modelo
  fuera_de_tema: Solo puedo ayudarte con COLFLUX, sus ecosistemas y sus datos.

entradas:
  texto:
    pasos: [respuestas_fijas]
    rutas:                     # en vez de «agente»
      datos: { agente: datos }
      fuera: { respuesta: fuera_de_tema }
      por_defecto: { agente: proyecto }
    salida: [texto_plano, sin_tablas_ni_citas, frase_diccionario, oferta_excel]
  # descripcion_de_archivo, imagen, documento, foto_de_grupo y texto_de_grupo: como en actual.yaml

agentes:
  datos:
    modelo: principal
    prompt: [base, datos]      # prompts/base.txt y prompts/datos.txt
    herramientas:
      disponibles: [listar_sitios, consultar_mediciones, buscar_diccionario]
    antes:
      - diccionario_previo: { parecido_minimo: 0.86, max_terminos: 2 }
    max_vueltas: 5
  proyecto:
    modelo: liviano
    prompt: [base, proyecto]
    herramientas: { disponibles: [buscar_documentos] }
    max_vueltas: 3
  # y los agentes de las demás entradas
```

### Entradas

Las seis son obligatorias, para que ninguna parte del bot quede sin atender.

| Entrada | Qué llega | Claves |
|---|---|---|
| `texto` | Chat web y chat de Telegram | `agente` **o** `rutas`; `pasos`, `salida` |
| `descripcion_de_archivo` | «Qué vas a subir», antes del archivo | `agente` |
| `imagen` | Foto subida en la web | `agente`, `instruccion`; `despues` |
| `documento` | PDF, Word, Excel o CSV | `agente`; `despues` (con `validar_datos`, obligatorio) |
| `foto_de_grupo` | Foto de un grupo de Telegram | `agente`, `instruccion`; `en_segundo_plano` |
| `texto_de_grupo` | Descripción escrita, o audio ya transcrito | `agente` |

Cada ruta de `texto` es `{ agente: x }` o `{ respuesta: y }`. `por_defecto` es una ruta más y es
obligatoria. Quién elige la ruta (el clasificador) es del siguiente plan y no está en el catálogo:
hasta entonces un archivo con rutas es válido, pero todo mensaje va por `por_defecto`.

### Agentes

Qué lleva un agente depende de dónde trabaja:

| Trabaja en | Claves |
|---|---|
| `texto` (chat) | `modelo`, `prompt`, `max_vueltas`; opcionales `herramientas`, `antes` |
| `descripcion_de_archivo` | `modelo`, `prompt` |
| `documento` | `modelo`, `prompt`, `max_caracteres` |
| `validar_datos` | `modelo`, `prompt`, `max_lineas` |
| `texto_de_grupo` | `modelo`, `prompt`, `max_caracteres` |
| `imagen`, `foto_de_grupo`, `detallar_foto` | `modelo`, `instrucciones` |

Los límites van siempre escritos: `max_vueltas` 1–20, `max_caracteres` 100–100.000 y `max_lineas`
2–500. Un límite donde el motor no lo usa se rechaza, porque parecería que hace algo.

El agente de imágenes **no une** sus `instrucciones` ni guarda memoria: cada llamada lleva solo la
que pide su entrada.

`herramientas.disponibles` es `todas` o una lista; sin `herramientas`, el agente no tiene ninguna.
`primera_vuelta` es opcional y acota lo que se declara en la primera llamada, que es donde está el
ahorro; desde la segunda van todas las disponibles:

| Clave | Qué se declara |
|---|---|
| `mas_parecidas` (1–30) | Las más parecidas a la pregunta, por embeddings |
| `siempre` | Estas, en toda pregunta |
| `con_sesion` | Estas, si la persona inició sesión. No es un permiso: cada herramienta sigue comprobando la sesión |
| `si_pide_excel` | Estas, si pide el Excel o acepta la oferta |

### Modelos

`modelo` es obligatorio en cada agente:

- `env_texto`: `LLM_PROVIDER` y `LLM_RESPALDO` del `.env`.
- `env_imagenes`: Gemini con `IMAGE_MODEL` del `.env`.
- Un perfil de `modelos`: `proveedor` (`cerebras`, `groq`, `gemini`, `ollama` o `anthropic`),
  `modelo` y `respaldo` opcional. Los de respaldo usan el modelo que el `.env` define para cada uno.

Un agente que recibe imágenes solo acepta `env_imagenes` o un perfil de `gemini` sin respaldo,
porque el código de imágenes solo habla con Gemini. Un agente de texto no acepta `env_imagenes`.

**Las llaves nunca van en el YAML**: el repositorio es público. No hay clave donde ponerlas y todo
valor con aspecto de llave se rechaza, también en comentarios y fragmentos, sin mostrarlo en el
mensaje.

### Prompts

`prompt` es una lista de fragmentos de `app/arquitecturas/prompts/`, unidos en orden con una línea
en blanco. El último salto de línea de cada archivo no cuenta: muchos editores lo agregan solos.

Los huecos los fija el catálogo según dónde trabaja el agente, y se rellenan igual que hoy:

| Uso | Hueco | Cómo se rellena | Llaves literales |
|---|---|---|---|
| `imagen` | `{descripcion}` | `.format` | dobles, `{{ }}` |
| `foto_de_grupo` | `{esquema}` | `.format` | dobles |
| `texto_de_grupo` | `{esquema}` | `.format` | dobles |
| `validar_datos` | `{categorias}` | `.replace` | sencillas |
| los demás | ninguno | no se rellena | sencillas |

`rellenar(uso, texto, **valores)` aplica esa tabla: quien arma la llamada no decide cómo.

## Catálogo de piezas

| Pieza | Va en | Parámetros | Qué hace |
|---|---|---|---|
| `respuestas_fijas` | `texto.pasos` | — | Saludos, qué puede hacer, cómo subir y descargar: responde sin modelo |
| `diccionario_previo` | `antes` de un agente de chat | `parecido_minimo` 0–1, `max_terminos` 1–10 | Entrega al modelo los términos del diccionario parecidos a la pregunta. Necesita `buscar_diccionario` entre las disponibles |
| `texto_plano` | `texto.salida` | — | Quita el énfasis de Markdown |
| `sin_tablas_ni_citas` | `texto.salida` | — | Quita citas y convierte tablas en líneas |
| `frase_diccionario` | `texto.salida` | — | Agrega la frase del diccionario si el dato cumple una regla |
| `oferta_excel` | `texto.salida` | — | Quita las ofertas de Excel del modelo y pone la del código si hubo datos |
| `relacionar_diccionario` | `imagen.despues` | `parecido_minimo` 0–1, `max_terminos` 1–10 | Términos del diccionario que describen lo que se ve |
| `relacionar_mediciones` | `imagen.despues` | `gases`: `CO2`, `CH4`, `N2O` | Mediciones que ya hay cerca del punto |
| `validar_datos` | `documento.despues` | `agente` | Si el archivo es de datos, comprueba los campos obligatorios |
| `detallar_foto` | `foto_de_grupo.en_segundo_plano` | `agente`, `instruccion` | Descripción detallada para el Excel, después de responder |

Las piezas se ejecutan en el orden escrito y ninguna se repite en la misma lista. Los parámetros
son todos obligatorios. Una pieza sin parámetros se escribe solo con su nombre.

**Agregar una pieza** es programarla en el motor y declararla en `PIEZAS` de `catalogo.py`.
**Agregar una herramienta** es sumarla a `HERRAMIENTAS`. Esa lista está en el código y no se lee de
los servidores MCP porque uno puede estar caído al arrancar y el chat debe seguir con las demás.
Una prueba avisa si la lista y el código se separan.

## Qué queda fuera del YAML y por qué

Ninguna arquitectura debe poder saltarse lo que protege a las personas y a los datos:

| Fijo en el código | Motivo |
|---|---|
| Sesión, permisos y nivel reportador | Seguridad |
| «confirmo», y `guardar_medicion`, que ningún agente puede tener | Nada se escribe sin que la persona lo confirme |
| Historial (6 turnos, 30 minutos, 6.000 caracteres) y guardado de la conversación | Es la memoria de la persona, común a toda arquitectura |
| Registro de consumo | Si se pudiera apagar, el gasto no se vería |
| Archivos repetidos, tamaños máximos (`MAX_UPLOAD_MB`, 15 MB por imagen, 300.000 caracteres) y almacenamiento | Protegen el servidor y el bucket |
| Lugar del archivo y datos obligatorios | Los define el modelo de datos de la plataforma |
| Preguntas del estudio, y las 500 letras de la pregunta que acompañan una respuesta | Son del protocolo de investigación; el tope nunca corta las preguntas del bot |
| Mensajes que se descartan sin modelo (risas, emojis, descripciones de menos de 15 letras) | Evitan gasto; son reglas de texto |
| Transcripción de audios | La hace otro servicio, sin modelo de lenguaje |
| Qué pasa si el modelo falla | Cada parte conserva lo suyo: el archivo no se guarda, la descripción de un grupo sí |

Otros valores de hoy que también se quedan en el código:

| Valor | Motivo |
|---|---|
| Temperatura 0, tiempos máximos y pausas por cuota | Son del proveedor (`adapters/llm`, `adapters/vision`), no del comportamiento |
| `RETRIEVAL_TOP_K`, `RETRIEVAL_MIN_SCORE` | Ya se configuran en el `.env` |
| Textos y palabras clave de saludos, oferta de Excel y mensajes de respaldo | Son el contenido de cada pieza; cambiarlos es editarla |
| Qué herramientas exportan a Excel | Es una capacidad de la herramienta. `si_pide_excel` solo dice cuáles se declaran |
| Palabras genéricas del diccionario y cuándo una pregunta pide una definición | Son el algoritmo de `diccionario_previo` |
| Un término por rasgo y una medición por gas al relacionar una foto | De la medición solo se usa el total |
| Topes al leer la respuesta (4 rasgos, 1.000 y 4.000 caracteres), 10 sitios nombrados, 12 hallazgos | Van con el formato que pide el prompt, o con el largo del mensaje |
| 100 fotos por tanda al completar descripciones | Es una tarea de mantenimiento |

## Reglas de validación

`cargar_arquitectura` devuelve una definición válida o lanza `ErrorArquitectura` con **todos** los
errores, cada uno con su lugar y su valor:

```
La arquitectura «arquitecturas/demo.yaml» no es válida (3 errores):
- entradas.texto.salida: pieza desconocida «oferta_exel»; aquí pueden ir: texto_plano, …
- agentes.general.max_vueltas: debe estar entre 1 y 20, y es «70»
- agentes.imagenes.modelo: el agente recibe imágenes y solo acepta env_imagenes o un perfil…
```

1. **Archivo.** El nombre solo admite minúsculas, números y guiones; ni él ni un enlace simbólico
   salen de `app/arquitecturas/`. Se rechazan el archivo vacío, las claves repetidas, los alias
   (`*x`, `<<`) y las etiquetas que crean objetos de Python, que no se ejecutan.
2. **Claves.** Ni de más ni de menos: una clave desconocida suele ser un error de escritura.
3. **Entradas.** Están las seis y ninguna otra. `texto` lleva `agente` o `rutas`, y las rutas
   traen `por_defecto`. `documento` trae `validar_datos`.
4. **Piezas.** Existen, van en su entrada y su parte, y sus parámetros están en rango.
5. **Referencias.** Existen los agentes, respuestas, perfiles, fragmentos e instrucciones que se
   nombran, y el agente tiene la instrucción que se le pide.
6. **Agentes.** Llevan `modelo`, y `prompt` o `instrucciones`. Un mismo agente no mezcla chat,
   texto e imágenes. Uno que nadie usa se rechaza: no se sabría qué exigirle y casi siempre es
   una ruta olvidada.
7. **Prompts.** Cada fragmento trae solo huecos que su uso rellena, y entre todos están los que
   necesita.
8. **Herramientas.** Son conocidas, no están ocultas, y las de `primera_vuelta` están entre las
   disponibles.
9. **Modelos.** Las de la sección «Modelos», y ningún perfil usa un nombre reservado.
10. **Llaves.** Ningún valor parece una llave de proveedor.

## Precisiones sobre el formato acordado

Los nombres de claves son los acordados, sin cambios. Lo que el formato no decía y aquí se fija:

- Los límites son obligatorios donde el motor los usa. Sin `max_caracteres`, un documento entero
  (hasta 300.000 caracteres) iría al modelo.
- `por_defecto` va dentro de `rutas`, como una ruta más.
- El separador entre fragmentos es una línea en blanco.
- Se rechazan los agentes sin usar y las piezas repetidas.

## Verificación

```bash
python -m pytest tests/test_arquitectura_definicion.py
```

Sin red, base de datos ni modelos. Comprueba que los ocho prompts son idénticos byte a byte a las
constantes del código y que los valores de `actual.yaml` son los de hoy; hay un caso por cada
rechazo, y se valida todo `.yaml` de `app/arquitecturas`. Cuando una tarea quite una constante, su
comparación se omite y queda la huella sha256 del prompt o el valor fijado en la prueba.
