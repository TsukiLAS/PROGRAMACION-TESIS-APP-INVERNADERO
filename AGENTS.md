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
