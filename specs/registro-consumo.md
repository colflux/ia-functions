# Registro de consumo del modelo y alerta diaria

## Qué hace

Cada llamada al modelo deja una fila en la tabla `consumo_llm` (base del asistente) con el
componente que la hizo, el origen, la conversación, el proveedor, el modelo, los tokens, la latencia
y el costo. Nunca guarda el prompt, los mensajes ni la respuesta. Una alerta diaria suma el consumo
de producción y avisa si pasa de un umbral. `/chat` no cambia: no pide ni devuelve campos nuevos, y
quien usa el chat no ve el consumo.

## Piezas

- **Tipos** (`app/domain/models.py`): `RegistroConsumo` (una fila) y `TotalConsumo` (una suma).
- **Puerto** (`app/domain/ports/consumo_repository.py`): `ConsumoRepository` con `registrar`,
  `ultima_conversacion`, `total` y `por_conversacion`.
- **Servicio** (`app/domain/services/consumo.py`): `AsignadorConversaciones`, `en_conversacion`,
  `es_anonimo` y `revisar_consumo_diario`. El contexto de la petición (`ContextoConsumo`,
  contextvar `consumo_actual`) vive en `app/domain/services/contexto.py`.
- **Decoradores** (`app/adapters/llm/registro_consumo.py`): `LLMConConsumo` envuelve el `LLMProvider`
  e `ImagenesConConsumo`, el `ImageModel`. Comparten las mismas reglas.
- **Repositorio** (`app/adapters/persistence/postgres_consumo_repo.py`): SQL directo con psycopg.
- **Armado** (`app/bootstrap/container.py`): `llm_para(componente)` pone el decorador sobre
  `get_llm_provider()`. Usan su propio decorador `get_orchestrator` (orquestador),
  `get_carga_documentos` (carga_documentos y, en su validador, validacion_datos) y
  `get_filtro_descripciones` (filtro_descripciones), que antes se armaba en `app/api/grupos.py`.
  Las llamadas con imágenes (revisar la foto que se sube en la web, observar la de un grupo y
  describirla en detalle) también dejan su fila: `imagenes_de_agente` las registra con el componente
  `imagenes`. Con otra arquitectura, un agente que no es de los de hoy usa `agente:<nombre>`
  (ver `specs/arquitectura-modular.md`).
- **Clasificador** (`app/domain/ports/clasificador_intencion.py`): el puerto `ClasificadorIntencion`
  (`clasificar(pregunta, anterior)`), con el adaptador `ClasificadorJev` (`app/adapters/clasificacion/jev.py`,
  TypeSafe). `ClasificadorConConsumo` (`app/adapters/clasificacion/consumo.py`) deja una fila por cada
  llamada, con el componente `clasificador` (`COMPONENTE_CLASIFICADOR`), los tokens y la latencia; el
  costo sale de `PRECIOS_LLM` con la clave `jev-1.13.0` y, sin precio, queda vacío. `clasificador_de`
  (`container.py`) lo arma solo si la arquitectura activa declara un clasificador. Si no se llamó a nadie
  (sin llave o en pausa por fallas seguidas), no hay fila; si la petición fue rechazada sin cobrar, la fila
  queda con costo 0. Nunca guarda la pregunta ni la respuesta.
- **Tabla** (`app/db/session.py::crear_consumo_llm`, dentro de `init_schema`): idempotente, con
  índices por `creado_en`, por `conversacion_id` y por `(usuario, creado_en)`.

## Decisiones

- **La conversación la decide el servidor.** `/chat` toma `usuario` y el
  `AsignadorConversaciones` le da un `conversacion_id` (UUID): el mismo mientras el usuario no pase
  más de `CONSUMO_VENTANA_MIN` minutos (30) sin escribir; después, uno nuevo. Llega al decorador por
  contextvar, sin cambiar firmas ni el contrato de `/chat`. Se guarda en memoria y, si el proceso se
  reinició, se recupera de `consumo_llm` (por eso la fila guarda `usuario`).
- **Anónimos sin conversación.** El valor por defecto de `usuario` es «anonimo» y todos los anónimos
  comparten historial: para «anonimo», «anonimo-…» y vacío, `conversacion_id` y `usuario` quedan
  nulos. `usuario-<id>`, `formulario-web-carga-<id>` y cualquier otro usuario sí tienen conversación.
  Fuera de `/chat` (subida de documentos, grupos de Telegram) la conversación es nula.
- **El registro nunca hace fallar una respuesta.** Si el repositorio lanza, se deja un ERROR en el log
  («CONSUMO no se pudo registrar…») y la respuesta sigue igual; si falla al recuperar la conversación,
  un WARNING y se empieza una nueva. Un error del propio modelo se propaga igual que antes y no deja
  fila. Una respuesta saturada deja fila con `saturado` y costo 0; una sin usage, con `estimado`.
- **Origen.** `CONSUMO_ORIGEN` (por defecto «produccion»); `ContextoConsumo.origen` lo reemplaza por
  petición (`en_conversacion(..., origen="evaluacion")`). La alerta solo suma «produccion».
- **Evaluación.** El ejecutor sustituye `get_llm_provider` por su medidor (`LLMMedido`);
  `llm_para` lo lee en cada armado, así que el registro queda por fuera del medidor y este sigue
  anotando cada llamada una sola vez.
- **Alerta diaria.** `python -m app.scripts.alerta_consumo [--dia hoy|ayer|AAAA-MM-DD]` suma el día
  (cortado en `CONSUMO_ZONA_HORARIA`) con origen «produccion» y lo compara con
  `CONSUMO_UMBRAL_DIARIO_USD` y `CONSUMO_UMBRAL_DIARIO_TOKENS` (0 = sin umbral). Al superar alguno
  (estrictamente mayor) deja un WARNING con las conversaciones que más gastaron y sale con código 2.
  El costo solo suma filas con precio en `PRECIOS_LLM`; las demás se cuentan como «sin precio».
  Quién lo programa (cron, el bot, a mano) lo decide quien opera el servicio.
- **Las imágenes suman en la alerta.** Antes Gemini visión no pasaba por el registro; desde que hay un
  solo agente de imágenes, sus llamadas cuentan en el total del día. Al desplegarlo, el total sube
  aunque el uso sea el mismo: conviene revisar los umbrales y agregar el modelo de `IMAGE_MODEL` a
  `PRECIOS_LLM`, o sus filas quedarán «sin precio». Si Gemini no informa los tokens, la estimación
  cuenta solo los textos, no la imagen, y la fila queda como `estimado`.
- **Apagado y reversión.** `CONSUMO_REGISTRO=false` deja de registrar sin tocar código.
  `python -m app.scripts.revertir_consumo_llm --aplicar` hace `DROP TABLE IF EXISTS consumo_llm` y
  nada más; `init_schema` la recrea vacía al arrancar, así que para retirarla del todo primero se
  despliega el código sin ella.

## Pendiente

- (Resuelto) El ejecutor de la evaluación marca sus llamadas con origen «evaluacion»
  (ver `specs/linea-base-ejecutor.md`); no suman a la alerta.
- `/documentos*` no asigna conversación: el formulario web no envía su `usuario` a esas rutas.
