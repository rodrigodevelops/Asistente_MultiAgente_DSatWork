# Asistente multiagente para la actualización semanal del WBR

Proyecto del curso **Data Science at Work** (Postgrado en Análisis y Predicción de Datos, Universidad Galileo, 2026).
Equipo: Rodrigo Barrios (dueño de la tarea), Cristian Juárez, Gabriela Raymundo.

Automatiza el procedimiento semanal (SOP) con el que un analista actualiza el Weekly Business Review (WBR) y las
métricas de calidad de un cliente: descargar fuentes, cargarlas y construir el modelo, armar la lista de producción,
extraer tablas de la herramienta BI, pegar datos en los Sheets, calcular el resumen y publicar el mensaje al equipo.

> **Confidencialidad.** Todo el repositorio usa datos sintéticos. Los sistemas reales (plataforma del cliente,
> herramienta BI, herramienta ETL, base SQL, Google Drive/Sheets y chat del equipo) se reemplazan por réplicas con la
> misma estructura. No contiene nombres, archivos ni datos de la empresa o del cliente.

## Arquitectura

```
Analista ──▶ Panel web (Streamlit) ──▶ Orquestador (código propio, sin IA) ──▶ Bitácora (SQLite)
                                          │
              ┌───────────────────────────┼────────────────────────────┐
              ▼                           ▼                            ▼
     Agente 1: Ingesta y carga    Agente 2: Validación        Agente 3: Publicación y comunicación
     navegador (Playwright),      reglas de calidad,          Sheets, script de resumen,
     SQL de solo lectura,         conciliación data cruda     redacción del mensaje (LLM)
     Drive, apps ETL              vs. Sheets, explicación     y publicación con aprobación
```

* **Orquestador** (`wbr/orquestador.py`): calcula fechas (semana domingo–sábado y ventana de 4 semanas), ejecuta las
  5 fases en orden, no avanza sin la construcción del modelo ni sin el visto bueno de Validación, y pausa la corrida
  cuando se necesita a una persona.
* **Gobernanza** (`wbr/herramientas.py`, `wbr/agentes.py`): cada agente tiene una lista de tareas y una lista de
  herramientas permitidas; lo demás se rechaza y queda en la bitácora.
* **Sin alucinaciones** (`wbr/llm.py`): el LLM solo recibe resúmenes calculados por Python; `verificar_cifras`
  rechaza cualquier número o fecha que no esté en los hechos. Si falta un dato, el sistema lo pide o escala.
* **Bitácora** (`wbr/bitacora.py`): cada herramienta, llamada al LLM, veredicto, rechazo, escalamiento y decisión
  humana con entrada, salida, hora de inicio y fin.

## Cómo ejecutarlo

Requisitos: Python 3.11+.

```bash
pip install -r requirements.txt
python -m playwright install chromium      # navegador para el agente de Ingesta

python -m datos_sinteticos.generar          # 1. crea el mundo sintético en ./estado
python -m replica.app                       # 2. réplica de los sistemas (dejar corriendo, puerto 5055)
python -m streamlit run panel/app.py        # 3. panel del analista (otra terminal)
```

En el panel: elegir el lunes de la corrida (los datos sintéticos cubren del 7 de septiembre al 30 de noviembre de
2026), presionar **Iniciar corrida**, subir el archivo del sistema externo cuando lo pida (están en
`estado/insumos_externos/`), resolver los escalamientos y aprobar el mensaje.

También por línea de comandos:

```bash
python -m wbr.cli nueva --fecha 2026-09-07
python -m wbr.cli decidir --escalamiento 1 --decision continuar
python -m wbr.cli consulta --corrida 1 --agente validacion --texto "¿Qué revisaste?"
```

## Modelo de lenguaje (Gemini)

Por defecto el sistema usa **Gemini** (`config.json -> llm`). Para conectar la clave:

1. Copie `.env.ejemplo` como `.env` (en la raíz del proyecto) y ponga su clave: `GEMINI_API_KEY=su_clave`.
   El archivo `.env` está en `.gitignore`: **nunca se sube a GitHub**.
2. Verifique la conexión: `python -m wbr.cli probar_llm`. Si el modelo configurado no existe en su cuenta, el comando
   lista los modelos disponibles; ponga uno en `llm.modelo`.

Qué hace el LLM: explica los hallazgos de Validación, **recomienda** al analista qué decidir (reintentar, continuar o
cancelar), entiende y clasifica las consultas libres, y redacta el mensaje. No calcula ni ejecuta nada. Si no responde
(sin internet, sin cuota), cada agente usa su respaldo determinista y la corrida sigue.

Otros proveedores: `simulado` (plantillas, sin costo), `claude` (`ANTHROPIC_API_KEY`) u `openai` (`OPENAI_API_KEY`).
Para forzar uno sin editar el archivo: variable `WBR_LLM` (por ejemplo `WBR_LLM=simulado`).

## Pruebas y mediciones

```bash
WBR_LLM=simulado python -m pruebas.ejecuciones   # 26 corridas: 13 normales + 13 con 11 fallas inyectadas -> resultados/ejecuciones.csv
python -m pruebas.gobernanza    # (también con Gemini) rechazos fuera de alcance, permisos y no alucinación -> resultados/pruebas_gobernanza.csv
```

Fallas que se pueden inyectar (`estado/fallas.json`): `sesion_expirada`, `filas_truncadas`, `build_falla`,
`build_incompleto`, `fechas_corridas`, `columna_faltante`, `encabezado_duplicado`, `codigo_desconocido`,
`diferencia_sheets`, `tareas_duplicadas`; y desde las pruebas, `externo_ausente` y `etiqueta_excluida_en_lista`.

## Estructura

```
config.json              configuración (portal, LLM, backend de Sheets y chat, reglas)
datos_sinteticos/        generador del mundo sintético
replica/                 réplica web de la plataforma del cliente, la herramienta BI y las apps ETL
wbr/                     sistema multiagente: orquestador, agentes, herramientas, reglas, análisis, LLM, bitácora
wbr/conectores/          navegador (Playwright), hojas (local o Google), SQL, Drive y chat
panel/app.py             panel web del analista
pruebas/                 ejecuciones medidas y pruebas de gobernanza
```

## Para usarlo con los sistemas reales

Los conectores están separados de la lógica de los agentes. Para producción se cambian: la URL y los selectores del
navegador (`wbr/conectores/navegador.py`), la conexión SQL (`wbr/conectores/otros.py`), `hojas.backend = "google"`
con una cuenta de servicio, y `chat.backend = "slack"` (o el chat de la empresa) con su webhook. Requiere la
autorización del jefe del área y un proveedor de LLM de pago que no use los datos para entrenar.
