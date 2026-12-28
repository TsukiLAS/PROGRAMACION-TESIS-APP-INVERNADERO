# E.D.E.N. / EVA — Invernadero Mecatrónico Educativo (Edge AI, 100 % Offline)

**E.D.E.N.** (*Entorno Didáctico de Experimentación Natural*) junto con **EVA** (asistente local de voz y texto) es el software de escritorio en PC (Windows, CPU-only) para el control de un invernadero cartesiano mecatrónico 2×2 (4 macetas) orientado a educación Primaria y Secundaria.

- **100 % Offline / CPU-Only:** sin APIs externas, sin internet, sin nube y sin GPU dedicada (replicable en laptops de 8 GB RAM DDR4).
- **Sin simulación en producción:** `SIMULATION_MODE = False` fijo. Si el Arduino Mega no está conectado, la interfaz muestra `Desconectado` sin bloquearse ni registrar telemetría falsa.
- **Comunicación serial real:** `115200 baud` en formato NDJSON con confirmación `ACK` / `DONE` / `ERR` por `cmd_id`.

---

## Arquitectura del Proyecto

```text
PROGRAMACION-TESIS-APP-INVERNADERO/
├── run_desktop.py               # Lanzador nativo pywebview + modo --browser
├── build_exe.spec               # Configuración PyInstaller (--onedir)
├── requirements.txt             # Dependencias base + opcionales Edge AI
├── scripts/
│   └── build_windows.ps1        # Script de compilación .exe en Windows
├── backend/
│   ├── main.py                  # FastAPI + WebSocket 1 Hz + RBAC + API REST
│   ├── core/
│   │   ├── config.py            # Rutas BUNDLE_DIR / APP_ROOT y constantes físicas
│   │   ├── protocol.py          # Esquemas NDJSON (ACK, DONE, ERR, Telemetría)
│   │   └── scheduler.py         # Rutinas horarias de riego y histéresis ventilador D9
│   ├── serial_comm/
│   │   └── serial_worker.py     # Hilo pyserial + reconexión cada 3 s
│   ├── db/
│   │   ├── database.py          # SQLite WAL + respaldo diario al cierre
│   │   ├── exporters.py         # Exportación CSV de evidencias de tesis
│   │   └── encarta_botanica.json# Catálogo botánico offline (ES/EN, Primaria/Secundaria)
│   ├── ai/
│   │   └── assistant.py         # EVA: faster-whisper + Qwen 2.5 GGUF + Piper TTS
│   └── profiler/
│       ├── profiler_worker.py   # Perfilador CPU / RAM / potencia INA219
│       └── charts.py            # Generador offline de 5 gráficos PNG (matplotlib)
├── frontend/                    # HMI local (HTML/CSS/JS, fuentes locales, .webp/.svg)
├── models/                      # Modelos offline EXTERNOS al .exe (llm, stt, tts)
├── data/                        # SQLite, respaldos diarios y CSVs en data/exports/
└── tests/                       # Suite de pruebas pytest (Fases 1 a 6)
```

---

## Instalación

### 1. Dependencias base
```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Dependencias opcionales de Edge AI (CPU-Only)
Para habilitar voz y LLM local en EVA:
```bash
pip install llama-cpp-python faster-whisper piper-tts
```
*(Si no están instaladas o faltan los archivos en `models/`, la aplicación inicia normalmente y EVA informa el estado sin bloquear la HMI).*

---

## Modelos Offline (`models/`)

Los modelos deben colocarse **fuera** del ejecutable, dentro de la carpeta `models/` en la raíz del proyecto (o junto a `EDEN.exe` en producción):

- **`models/llm/`**: Modelo `Qwen 2.5` cuantizado `Q4_K_M` en formato `.gguf`:
  - Equipos con ~8 GB RAM: `qwen2.5-1.5b-instruct-q4_k_m.gguf`
  - Equipos con ≥16 GB RAM: `qwen2.5-3b-instruct-q4_k_m.gguf`
- **`models/stt/`**: Modelo local de `faster-whisper` (`tiny` o `base`, cuantización `int8` en CPU, español).
- **`models/tts/`**: Voz en español para `Piper TTS` (par `.onnx` y `.onnx.json`).

---

## Ejecución en Modo Escritorio

```bash
# Ventana nativa pywebview en pantalla completa (por defecto)
python run_desktop.py

# Ventana nativa pywebview de 1280x800 redimensionable
python run_desktop.py --windowed

# Abrir en el navegador web local sin pywebview
python run_desktop.py --browser
```

Acceso inicial por defecto: usuario `admin`, contraseña `admin` (editable en Administración).

---

## Pruebas Automatizadas (`pytest`)

Ejecutar toda la suite de validación (Fases 1 a 6):

```bash
pytest -v
```

---

## Compilación de `.exe` para Windows (PyInstaller)

En Windows PowerShell (con el entorno virtual activado):

```powershell
.\scripts\build_windows.ps1
```

Esto genera la distribución `--onedir` en `dist\EDEN\EDEN.exe`, empaquetando `frontend/` y `backend/db/encarta_botanica.json` de forma interna (`BUNDLE_DIR`) y dejando externas junto al `.exe` (`APP_ROOT`) las carpetas:

- `dist\EDEN\models\llm\`
- `dist\EDEN\models\stt\`
- `dist\EDEN\models\tts\`
- `dist\EDEN\data\exports\charts\`

Si existe `frontend/assets/eden_icon.ico`, se asigna automáticamente como ícono del ejecutable; en caso contrario, la compilación continúa sin errores usando el ícono por defecto.
