# Envíos manuales — estado de Amplify y revisión del contrato

**Fecha de actualización:** 2026-12-31
**Estado:** las instrucciones actualizadas reportan las Fases 0–2 verificadas en producción; la Fase 3 sigue pendiente de publicación y aceptación integrada. T5 (aprobación/rechazo manual) y T6 (descarga del DE) quedaron implementadas y validadas localmente, pendientes de publicación. T6 falta aceptarla con un DE real.


Este documento registra la parte implementada en Amplify y contrasta el contrato conocido con
`INSTRUCCIONES-BUILD-ENVIOS-MANUALES.md`, recibido para el repositorio `build-envios-manuales`.
La revisión es documental: no se inspeccionó el otro repositorio ni se ejecutaron recursos de GCP.

## Resumen ejecutivo

Amplify ya tiene el flujo de captura: obtiene catálogos, valida la solicitud y el `.xlsx`, lo sube
a GCS y registra la solicitud junto con el evento inicial `RECIBIDO` en BigQuery. La interfaz
presenta confirmación con `request_id`. El seguimiento lista las solicitudes del usuario autenticado
y presenta su estado y línea de tiempo desde la bitácora. No implementa la transformación del Excel,
el QA ni el envío SFTP.

Las instrucciones actualizadas reportan que las Fases 0–2 fueron verificadas en producción el
2026-12-22 (solicitud de prueba, objeto en el bucket, filas en BigQuery e idempotencia). Esta ejecución
no repitió esas operaciones. La Fase 3 se validó localmente; no se desplegó ni se probó la lectura de
la bitácora desde la identidad de runtime.

Las instrucciones del repositorio de procesamiento tienen buenas salvaguardas y un flujo por fases
adecuado. Sin embargo, su contrato está desactualizado en datos que el job necesita para leer la
solicitud. Se recomienda actualizar ese contrato en ambos repositorios antes de comenzar la
implementación del procesamiento. La Fase 0 del otro repositorio debe realizarse y aprobarse antes
de elegir tecnología o disparador.


## Trabajo realizado en Amplify

### Backend de captura

- `GET /api/envios/catalogos` expone las áreas, países y MIDs disponibles.
- `POST /api/envios/solicitudes` recibe un formulario multipart y exactamente un archivo `.xlsx`.
- La identidad del solicitante proviene del usuario autenticado; no se acepta desde el formulario.
- Se valida el nombre del archivo, tamaño máximo de 20 MB, estructura ZIP/XLSX, macros y tamaño
  descomprimido; se calcula SHA-256.
- El nombre del objeto usa `solicitudes/{request_id}/original.xlsx`. El nombre original se guarda
  como metadata del objeto, no en la ruta ni en una columna de BigQuery.
- Se comprueba idempotencia durante cuatro horas usando usuario, hash y campos de la solicitud.
- Amplify inserta la solicitud y `RECIBIDO` en una transacción de BigQuery. Si falla el registro,
  intenta borrar el objeto cargado como compensación.

Archivos principales: [router](../../backend/routers/envios_manuales.py),
[servicio](../../backend/services/envios_manuales/service.py),
[validación de archivo](../../backend/services/envios_manuales/archivo.py),
[catálogos](../../backend/services/envios_manuales/catalogos.py),
[conector GCS](../../backend/connectors/gcs_connector.py) y
[SQL de referencia](../sql/automatizacion_envios_solicitudes.sql).

### Interfaz

- Ruta `/envios-manuales` y entrada **Envíos manuales** en el menú.
- Formulario con validaciones cliente, archivo único, progreso, prevención de doble envío y
  confirmación con `request_id`.
- Incluye `nombre_template`; el país se deriva del MID.
- Seguimiento de solicitudes con estado y bitácora.
- Cola administrativa para solicitudes por decidir y acciones de aprobación/rechazo manual; el
  servidor exige `ADMIN` y registra decisiones como eventos append-only.
- Descarga del DE (`solicitudes/{request_id}/salida/DE_{nombre_envio}.xlsx`) para el solicitante y
  `ADMIN`, solo con la solicitud en `SUBIDO`.


Archivos principales: [página](../../frontend/src/pages/EnviosManuales.jsx),
[cliente API](../../frontend/src/services/api.js),
[validador frontend](../../frontend/src/utils/enviosManuales.js),
[rutas](../../frontend/src/constants/routes.js) y
[permisos de módulos](../../frontend/src/constants/roles.js).

## Contrato de captura confirmado para el consumidor

Estos valores reflejan el código de Amplify y las confirmaciones anteriores del usuario. La
definición del ambiente productivo y el acceso desde la identidad del job siguen pendientes.

| Dato | Contrato actual |
|---|---|
| Proyecto y dataset BigQuery | `bi-fcom-drmb-sell-in-sbx.automatizacion_envios`; el proyecto definitivo/productivo debe confirmarse. |
| Bucket | `amplify-envios-manuales`, creado en `flb-rtl-3p-sx-reg-dev`, ubicación `US`. Las instrucciones actualizadas reportan escritura desde Cloud Run probada el 2026-12-22; no se revalidó en esta ejecución. |
| Objeto | `gs://amplify-envios-manuales/solicitudes/{request_id}/original.xlsx`. |
| Nombre original | Metadata del objeto GCS, clave `nombre_archivo_original`; no es columna de `solicitudes`. |
| `request_id` | `REQ_YYYYMMDD_` más ocho caracteres hexadecimales en mayúsculas (`secrets.token_hex(4).upper()`). |
| Áreas | `CRM`, `Comercial`, `Sellers`. |
| MIDs | `CL_Sellers` (`520000687`), `CL_Operacionales_Sellers` (`520002550`), `CL_Sellers_TRX` (`520005382`), `CO_Sellers` (`520000690`), `CO_Operacionales_Sellers` (`520002569`), `PE_Sellers` (`520000688`), `PE_Operacionales_Sellers` (`520002551`). El país se deriva del MID. |
| Campos enviados | `nombre_envio`, `nombre_template`, `area`, `mid_id`, `sheet_name`, `archivo`. `nombre_template` se guarda en `extras` como JSON y usa `form_version = 2`. |
| Límites | Archivo `.xlsx` de hasta 20 MB; `nombre_envio` hasta 64 caracteres ASCII alfanuméricos, `_` o `-`. |
| Estado inicial | Amplify escribe exactamente un evento `RECIBIDO`; el proceso externo escribe los estados posteriores. |

El esquema de `solicitudes` informado y usado por Amplify es:

```text
request_id STRING NOT NULL
nombre_envio STRING
area STRING
pais STRING
mid STRING
sheet_name STRING
gcs_uri STRING
file_hash STRING
solicitante STRING
extras JSON
form_version INTEGER
created_at TIMESTAMP
```

No incluye `nombre_archivo_original`. La tabla `bitacora_solicitudes` fue informada con columnas
`request_id`, `nombre_envio`, `area`, `pais`, `mid`, `estado`, `detalle`, `ts`. El proceso
consumidor debe verificar en BigQuery que los esquemas desplegados coincidan antes de ejecutar
cargas o procedimientos.

## Revisión de `INSTRUCCIONES-BUILD-ENVIOS-MANUALES.md`

### Correcto y útil

- Limita el alcance al repositorio de procesamiento y mantiene Amplify fuera de él.
- Prohíbe operaciones reales de producción y SFTP durante las pruebas; el modo predeterminado es
  simulación.
- Exige datos ficticios, protección de datos personales, consultas parametrizadas y manejo seguro
  de credenciales.
- Exige inspeccionar el código y los esquemas reales antes de asumir el comportamiento.
- Identifica la carrera posible entre la carga del objeto y la creación de la fila.
- Exige pruebas de equivalencia si se migra `constructor.js` a Python y deja la decisión para la
  Fase 0.
- Separa el despliegue de Cloud Run Jobs, IAM, pruebas de extremo a extremo y salida a producción.

### Cambios de contrato necesarios antes de implementar el consumidor

| En las instrucciones de Build | Contrato actual de Amplify | Acción |
|---|---|---|
| Bucket marcado `[DECIDIR]`. | Ya existe `amplify-envios-manuales` en `flb-rtl-3p-sx-reg-dev`, ubicación `US`. | Actualizar ambos documentos de contrato; confirmar el bucket/ambiente objetivo y permisos del job. |
| `request_id` `REQ_YYYYMMDD_NN`, con colisiones pendientes. | Sufijo aleatorio actual de ocho caracteres hexadecimales en mayúsculas. | Reemplazar el formato y añadir un ejemplo ficticio; diseñar idempotencia para ejecuciones concurrentes en el consumidor. |
| El esquema propuesto incluye `nombre_archivo_original STRING`. | La columna no existe; el nombre original está en metadata de GCS. | Quitar esa columna del contrato del consumidor y, si se necesita, leer metadata del objeto. |
| No incluye `nombre_template` como dato de formulario. | Se guarda en `extras.nombre_template`; `form_version = 2`. | Documentar cómo se leerá y confirmar si el procesamiento realmente necesita ese valor. |
| Áreas/MIDs aparecen abiertos para decidir/validar. | Catálogo inicial ya definido en Amplify: tres áreas y siete MIDs listados arriba. | Sincronizar los catálogos y confirmar si son el catálogo vigente para el proceso. |
| Quién escribe `RECIBIDO` está abierto. | Amplify escribe la fila de `solicitudes` y un evento `RECIBIDO`. | Declararlo en el contrato compartido; el constructor no debe duplicar ese evento. |
| Retención refiere a 60 días del bucket. | La duración de ciclo de vida/retención no está confirmada aquí. | Verificar configuración real del bucket y proponer retención de staging sin asumir 60 días. |

### Decisiones que siguen abiertas en el repositorio de Build

1. **Reconocimiento del código:** revisar `constructor.js`, `envio.py`, sus pruebas, esquema actual
   de `staging_envios`/`qa_detalle`, `bitacora_solicitudes` y firma de `sp_qa_envio`. Este código y
   esos esquemas no están disponibles en este repositorio, así que no puedo validar sus detalles.
2. **Tecnología del constructor:** comparar mantener Apps Script con migrarlo a Python. La migración
   requiere la prueba de equivalencia descrita en las instrucciones y aprobación antes de cambiarlo.
3. **Disparador y concurrencia:** decidir invocación con `request_id` o Scheduler; definir cómo se
   evita procesar dos veces la misma solicitud. El backend actual no invoca un job.
4. **Aprobación y descarga del DE:** T5 implementa localmente la aprobación (`QA_ALERTA`) y el
   rechazo (`RECHAZADO`) como eventos append-only. Solo `ADMIN` puede decidir; se permite
   autoaprobación; Build confirmó que no emite `RECHAZADO`; el motivo exige 10–500 caracteres sin
   saltos de línea. Build confirmó que guarda el DE en el bucket y T6 permite descargarlo al
   solicitante y a `ADMIN`. T5 y T6 aún no están desplegadas. El envío real permanece bloqueado
   hasta validar el flujo integrado.

5. **Identidad y permisos:** definir las identidades de los jobs y permisos mínimos para GCS y
   BigQuery. No se ha probado el acceso del runtime de Cloud Run al bucket ni se han otorgado
   permisos al consumidor.
6. **Retención:** validar reglas de ciclo de vida de GCS y expiración de las tablas que contienen
   datos de staging.

**Veredicto:** las instrucciones son una buena base para comenzar la Fase 0 (reconocimiento), pero
no están listas para implementar el job sin sincronizar primero los datos del contrato señalados
arriba. Esta revisión no equivale a aprobación de la migración ni a validación del código del otro
repositorio.

## Estado de fases y validación

| Fase | Estado |
|---|---|
| Amplify Fase 0 — reconocimiento | Completada y aprobada anteriormente. |
| Amplify Fase 1 — backend de captura | Implementada; las instrucciones actualizadas reportan verificación de producción el 2026-12-22. No se repitió en esta ejecución. |
| Amplify Fase 2 — frontend | Implementada; las instrucciones actualizadas reportan verificación de producción el 2026-12-22. No se repitió en esta ejecución. |
| Amplify Fase 3 — seguimiento | Implementada localmente y cubierta por pruebas; pendiente de despliegue, aceptación integrada y validar permisos de lectura de la bitácora desde el runtime. |
| Amplify T5 — aprobación/rechazo manual | Implementada localmente; pruebas y dry-run aprobados. Pendiente de publicación y aceptación integrada. |
| Amplify T6 — descarga del DE | Implementada localmente. Pendiente de publicación y aceptación con un DE real (al revisar el bucket no había objetos en `salida/`). |

| Build Fase 0 — reconocimiento | Pendiente de ejecutarse en el repositorio `build-envios-manuales` y aprobarse. |
| Build Fases 1–5 | Pendientes; respetar el orden y las aprobaciones de sus instrucciones. |

Validaciones locales de esta actualización:

- Backend: suite completa, `256 passed` usando `C:\Data\Comunicaciones\Flujo calendario\.venv\Scripts\python.exe`.

- Frontend: `73` pruebas pasaron y `npm run build` finalizó correctamente; el build advierte que el chunk principal supera 500 kB.
- BigQuery: `dry_run` aceptado para las cuatro consultas SQL modificadas (mis solicitudes, cola de decisión, detalle y registro de decisión). No se ejecutaron escrituras; ADC mostró la advertencia de credenciales de usuario sin quota project.
- `git diff --check` pasó. Se instaló `python-multipart==0.0.34` solo en el entorno virtual indicado para habilitar las pruebas del router; no se modificó el manifiesto.
- Las verificaciones de producción de captura mencionadas arriba provienen de las instrucciones actualizadas y no fueron repetidas en esta ejecución.

## Seguridad y límites

- No se ejecutó el DDL de [`automatizacion_envios_solicitudes.sql`](../sql/automatizacion_envios_solicitudes.sql).
- No se cambiaron IAM, Cloud Run, Scheduler, Cloud Run Jobs, credenciales ni configuración SFTP.
- No se ejecutaron el constructor, `sp_qa_envio`, cargas de staging ni envíos SFTP.
- T5 y T6 se guardaron en commits locales; no se hizo push.
