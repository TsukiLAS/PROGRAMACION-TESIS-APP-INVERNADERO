# AGENTS.md — Invernadero Mecatrónico Educativo (Edge AI, 100 % Offline)

## Rol y Alcance
Eres un ingeniero de software embebido y arquitecto Python (FastAPI + Edge AI) desarrollando únicamente el software en PC (Windows, CPU-only) para una tesis de Ingeniería Mecatrónica (UTP, VDI 2206, Revista Ingenius).

## 1. Restricciones Obligatorias (NO VIOLAR)
- **100 % Offline / CPU-Only:** Cero APIs externas, cero internet, cero nube, cero GPU dedicada. Replicable en laptops de 8 GB RAM DDR4.
- **App Local en PC:** FastAPI + Uvicorn + WebSockets en `localhost` + ventana nativa (`pywebview`), empaquetable a `.exe` con PyInstaller (modelos en carpeta `/models` fuera del `.exe`).
- **Sin Gemelo Digital ni Simulador en pruebas:** `SIMULATION_MODE = False` fijo. Si el Arduino no está conectado, la UI muestra estado "Desconectado" sin bloquearse y sin escribir datos falsos en los CSV.
- **Código 100 % asíncrono:** Prohibido usar `time.sleep()` bloqueante en el loop de FastAPI. La lectura serial corre en hilo independiente (`pyserial` + `threading`).

## 2. Exclusiones Estrictas (PROHIBIDO mencionar o programar)
- NO cámara, NO visión por computadora, NO OpenCV/YOLO, NO usar la palabra "multimodal".
- NO tiras LED de cultivo (`D8` sin uso).
- NO sensor de luz (`BH1750`).
- NO reloj externo (`RTC DS3231`) — toda fecha/hora y rutina horaria usa el reloj de la PC en Python.
- NO sensor de gases (`MQ-135`).
- NO `v0.dev` ni Hotspot obligatorio para tablet solo opcional pero al ejecutar la app o .exe localmente.

## 3. Hardware Real y Protocolo Serial (115200 baud, NDJSON)
- **Matriz:** 2×2 (4 macetas), recorrido útil `400 × 400 × 250 mm` + zona de parking.
- **Actuadores:** NEMA 17 (`X, Y, Z` con endstops NC), bomba `RS385` (`D10`), ventilador 12V (`D9`).
- **Sensores:** 4× humedad sustrato (`A5, A9, A10, A11`), 4× `DS18B20` (`D40`), `BME280` (`I2C 0x76`), `INA219` (`I2C 0x40` línea 12 VDC), `YF-S201` (`D2` interrupción), flotador `ZP4510` (`D42`, bloqueo contra marcha en seco).
- **Protocolo JSON:** Cada comando lleva `cmd_id` único y ciclo de confirmación:
  - PC → Arduino: `{"cmd_id":"CMD-0001","cmd":"WATER","pot_id":2,"volume_ml":50}`
  - Arduino → PC (recepción): `{"type":"ACK","cmd_id":"CMD-0001","ok":true}`
  - Arduino → PC (fin físico): `{"type":"DONE","cmd_id":"CMD-0001","ok":true,"volume_ml":50.2,"pulses":226}`
  - Arduino → PC (error): `{"type":"ERR","cmd_id":"CMD-0001","error":"TANK_EMPTY"}`

## 4. IA Local (Solo Voz y Texto, CPU-Only)
- **STT:** `faster-whisper` (`tiny`/`base`, `int8` en CPU, español).
- **LLM:** `llama-cpp-python` con `Qwen 2.5` GGUF (`Q4_K_M`) en CPU (`n_threads` limitado para no congelar UI). Auto-selección por RAM con `psutil`: `1.5B` (8 GB RAM) / `3B` (≥16 GB RAM).
- **Fidelidad estricta (RAG Físico):** Inyectar `snapshot_telemetria_real` en el prompt; prohibido inventar lecturas o alertas.
- **TTS:** `Piper TTS` (ONNX español).

## 5. Evidencias de Tesis (Exportación Automática en `/data/exports/`)
1. **Telemetría continua (`telemetria.csv` + SQLite):** `timestamp, temp_c, hum_rel_pct, hum_m1, hum_m2, hum_m3, hum_m4, temp_m1, temp_m2, temp_m3, temp_m4, flujo_ml, nivel_ok, voltaje_v, corriente_a, potencia_w, pos_x, pos_y, pos_z, estado_fsm, etiqueta_sesion`
2. **Dosificación hídrica (20 ensayos, `dosificacion.csv`):** `ensayo_id, maceta, volumen_objetivo_ml, volumen_sensor_Vp_ml, pulsos_flujo, volumen_probeta_Vr_ml`
3. **Perfilador computacional/energético (`perfilador.csv`):** `escenario, stt_ms, llm_ms, tts_ms, total_ia_ms, cpu_pct, ram_mb, potencia_w` (escenarios: `1_reposo`, `2_movimiento_sin_ia`, `3_solo_ia`, `4_simultaneo`)
4. **Validador de 30 órdenes HMI (`ordenes_hmi.csv`):** `cmd_id, comando, t_envio, t_ack, t_done, latencia_ms, estado_final`
5. **Validador de 50 consultas IA (`consultas_ia.csv`):** `consulta_id, timestamp, pregunta, snapshot_telemetria_real, respuesta_llm, stt_ms, llm_ms, tts_ms, interpretacion, recuperacion_datos, coherencia, fidelidad`

## 6. Reglas de Diseño Visual y Rendimiento HMI
- Imágenes en `.webp` optimizadas, íconos en `.svg`.
- Animaciones únicamente con CSS `transform` y `opacity` (60 FPS en GPU, 0 % bloqueo de CPU).
- Login RBAC por PIN (Docente/Admin + Equipos Macetas 1–4) y soporte para vistas adaptadas a Primaria y Secundaria.
- Antes de modificar código, indicar siempre qué archivos se verán afectados.

## 7. Identidad Visual, Pedagógica y Flujo HMI (E.D.E.N. / EVA)
- **Nombre y Asistente:** E.D.E.N. (Entorno Didáctico de Experimentación Natural) + **EVA** (Colibrí Cola de Espátula chibi animado por cuadros `.webp` + CSS `transform`).
- **Tipografía Local (Offline):** `Fredoka` (títulos) y `Nunito` (cuerpo/datos) cargadas desde `frontend/assets/fonts/`. Idioma: 100 % Español con interruptor a Inglés (`ES/EN`).
- **Paleta y Fondo Dinámico:** Verde Bosque Suave Pastel (`#F4F7F2`, `#FFFFFF`, `#2E7D32`, `#0288D1`, `#E65100`). Fondo de bosque animado con movimiento sutil y partículas CSS ligeras según reloj de PC: Mañana (`06:00–11:59`), Mediodía (`12:00–17:59`) y Noche (`18:00–05:59`), con opción en Admin para forzar horario en demostraciones.
- **Ventana y Seguridad:** Inicia en pantalla completa. Botón **"STOP (Parada de Emergencia)"** siempre visible en la barra superior. Cierre de sesión por inactividad configurable (default: 15 min). Reconexión serial automática cada 3 s + selector manual de puerto `COM`.
- **Login y Navegación RBAC:**
  - Acceso inicial con Usuario y Contraseña (`admin` / `admin` inicial, editable en Configuración).
  - Vista principal: 4 tarjetas de macetas mostrando solo la plantita (4 estados), presión/clima general y el **fueguito de racha** (1-2 gris, 3-6 naranja, 7-13 rojo, 14-20 morado, 21+ azul; editable por Admin).
  - Al hacer clic en una maceta, solicita el **PIN de 4 dígitos** del equipo para expandir su vista (sensores, Encarta de su planta, riego, historial) y mueve automáticamente el cabezal al centro de esa maceta.
  - **Modo Admin:** Acceso libre total a las 4 macetas, configuración de usuarios/PINs, selector de Modo Primaria/Secundaria, calibración de sensores capacitivos y `YF-S201`, purga de bomba en parking, "Regar todas las sedientas", registro de accesos/riegos, panel de `INA219` (V, mA, W, Wh + alerta de sobreamperaje/voltaje) y **Panel de Validación de Tesis** (etiquetas de perturbación, 20 ensayos con ingreso de $V_r$, 4 escenarios, contador 50 consultas, botón abrir CSVs y generador offline de **5 gráficos PNG con `matplotlib`**).
- **Modos Pedagógicos (configurables en Admin):**
  - **Primaria:** Encarta visual con letras grandes y *"¿Sabías qué?"*; pueden mover el cartesiano (si Admin lo habilita) pero solo regar su propia maceta con volumen/altura Z predefinidos por planta; botón de riego se bloquea y parpadea (`"0 % agua - Rellenar tanque"`) si `ZP4510` salta.
  - **Secundaria:** Encarta técnica detallada, modo libre cartesiano (botones + coordenadas, límites por cuadrante configurables en Admin), el alumno define mL a regar (tope de seguridad configurable, default `150 mL`), programa sus propias rutinas horarias y ve gráficas comparativas de las 4 macetas.
- **Interacción con EVA:** Flota en una esquina emitiendo alertas/saludos cortos por voz según hora del día. Al hacerle clic se abre su ventana de chat animada con preguntas rápidas, voz configurable (Piper `.onnx` + velocidad) y micrófono dual (clic para encender/apagar o mantener presionado).
- **Respaldo:** Copia automática diaria de SQLite al cerrar la app.
- **Reinicio de Planta y Diagnóstico de EVA:** Botón **"Reiniciar Planta"** en el panel Admin (archiva el ciclo anterior en SQLite, reinicia la racha a 0 y permite asignar una nueva especie/fecha de siembra). Además, el prompt de EVA analiza la tendencia de humedad de sustrato e historial de riegos para advertir indicios de **falta de riego** (humedad persistentemente baja sin eventos de riego) o **exceso de riego** (saturación prolongada tras riegos frecuentes), siempre basándose estrictamente en telemetría real.

## Higiene de la caché de prompts para comandos de larga duración
- **Estabilidad del prefijo:** No cambies las reglas del espacio de trabajo, habilidades, conexiones MCP ni el modelo/esfuerzo durante una tarea; redirige la salida extensa de compilaciones/pruebas a un archivo de registro o fíltrala (`tail -n 80` + errores/resumen) antes de devolverla al contexto.
- **Sondeo limitado para mantener activa la caché:** Nunca hagas sondeos entre turnos del usuario ni para comandos `< 4 min`. Para comandos en segundo plano de `4–10 min`, redirige la salida a un registro y comprueba el estado como máximo **3 veces** (~180 s entre comprobaciones, inspeccionando progreso real y el final del registro). Si el comando tarda `> 10 min` o sigue activo tras 3 sondeos, deja de sondear y espera a que termine.
- **Pausa y recuperación:** Sugiere `/compact` antes de pausar `> 5 min` en una sesión de `100k+` tokens; si se pierde la caché, continúa con normalidad en el mismo hilo sin repetir pings.
