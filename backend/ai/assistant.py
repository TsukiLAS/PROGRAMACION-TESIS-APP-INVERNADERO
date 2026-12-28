"""Asistente Edge AI 100 % offline y CPU-only para E.D.E.N. / EVA.

Integra:
- LLM local: Qwen 2.5 GGUF (`llama-cpp-python`, CPU-only) en `models/llm/`,
  con autoselección de cuantización por RAM (`1.5B` en 8 GB / `3B` en >=16 GB)
  y `n_threads` acotado para no congelar la interfaz.
- STT local: `faster-whisper` (`int8` en CPU, español) en `models/stt/`.
- TTS local: `Piper TTS` (modelos `.onnx` locales) en `models/tts/` con velocidad configurable.
- System Prompt dinámico: Modo Primaria (alegre, analogías infantiles, frases cortas,
  máximo 3 oraciones) vs. Modo Secundaria (términos STEM, evapotranspiración,
  balance hídrico, rangos biológicos del BME280/DS18B20 y telemetría real).
- Fidelidad física estricta (RAG Físico): inyecta `snapshot_telemetria_real` y prohíbe
  inventar lecturas o alertas cuando el hardware está desconectado.
- Analizador contextual de riego: evalúa tendencia de humedad de sustrato e historial
  de riegos para detectar indicios de falta de riego o exceso de agua.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import tempfile
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import psutil

from backend.core.config import (
    LLM_MODELS_DIR,
    POT_IDS,
    STT_MODELS_DIR,
    TTS_MODELS_DIR,
)
from backend.core.protocol import TelemetryPacket

logger = logging.getLogger(__name__)


def select_qwen_model_tier(ram_gb: Optional[float] = None) -> Dict[str, Any]:
    """Selecciona automáticamente el modelo Qwen 2.5 GGUF según RAM del sistema."""
    if ram_gb is None:
        ram_gb = psutil.virtual_memory().total / (1024.0**3)
    if ram_gb >= 16.0:
        return {
            "tier": "3B",
            "ram_gb": round(float(ram_gb), 2),
            "preferred_filename": "qwen2.5-3b-instruct-q4_k_m.gguf",
            "glob_patterns": ("*3b*.gguf", "*3B*.gguf", "*.gguf"),
        }
    return {
        "tier": "1.5B",
        "ram_gb": round(float(ram_gb), 2),
        "preferred_filename": "qwen2.5-1.5b-instruct-q4_k_m.gguf",
        "glob_patterns": ("*1.5b*.gguf", "*1.5B*.gguf", "*.gguf"),
    }


def _limit_sentences(text: str, max_sentences: int = 3) -> str:
    """Recorta una respuesta a un máximo de `max_sentences` oraciones."""
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return ""
    parts = re.split(r"(?<=[.!?])\s+", cleaned)
    if len(parts) <= max_sentences:
        return cleaned
    return " ".join(parts[:max_sentences]).strip()


@dataclass
class AssistantResponse:
    """Resultado estructurado de una consulta a EVA."""

    pregunta: str
    transcripcion: Optional[str]
    respuesta_texto: str
    diagnostico_riego: Dict[str, Any]
    snapshot_telemetria_real: str
    audio_base64: Optional[str] = None
    audio_path: Optional[str] = None
    stt_ms: float = 0.0
    llm_ms: float = 0.0
    tts_ms: float = 0.0
    total_ia_ms: float = 0.0
    mode: str = "primaria"
    lang: str = "es"
    model_tier: str = "1.5B"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pregunta": self.pregunta,
            "transcripcion": self.transcripcion,
            "respuesta_texto": self.respuesta_texto,
            "diagnostico_riego": self.diagnostico_riego,
            "snapshot_telemetria_real": self.snapshot_telemetria_real,
            "audio_base64": self.audio_base64,
            "audio_path": self.audio_path,
            "metricas": {
                "stt_ms": self.stt_ms,
                "llm_ms": self.llm_ms,
                "tts_ms": self.tts_ms,
                "total_ia_ms": self.total_ia_ms,
                "model_tier": self.model_tier,
                "mode": self.mode,
                "lang": self.lang,
            },
        }


class EdenAssistant:
    """Orquestador Edge AI local (STT + LLM Qwen 2.5 + TTS Piper) para E.D.E.N."""

    def __init__(
        self,
        *,
        llm_dir: Optional[Path] = None,
        stt_dir: Optional[Path] = None,
        tts_dir: Optional[Path] = None,
        species_by_id: Optional[Dict[str, Any]] = None,
        n_threads: Optional[int] = None,
        n_ctx: int = 2048,
        llm_fn: Optional[Callable[[str, str], str]] = None,
        stt_fn: Optional[Callable[[bytes, str], str]] = None,
        tts_fn: Optional[Callable[[str, float], bytes]] = None,
        allow_fallback_response: bool = True,
    ) -> None:
        self.llm_dir = (llm_dir or LLM_MODELS_DIR).resolve()
        self.stt_dir = (stt_dir or STT_MODELS_DIR).resolve()
        self.tts_dir = (tts_dir or TTS_MODELS_DIR).resolve()
        self.species_by_id = species_by_id or {}

        cpu_total = os.cpu_count() or 2
        self.n_threads = (
            max(1, int(n_threads))
            if n_threads is not None
            else max(1, min(4, cpu_total - 1))
        )
        self.n_ctx = int(n_ctx)
        self.allow_fallback_response = allow_fallback_response

        self._llm_fn = llm_fn
        self._stt_fn = stt_fn
        self._tts_fn = tts_fn

        self._llm_engine: Any = None
        self._stt_engine: Any = None
        self._tts_engine: Any = None
        self._model_tier_info = select_qwen_model_tier()

    @property
    def model_tier(self) -> str:
        return str(self._model_tier_info["tier"])

    # ------------------------------------------------------------------
    # Descubrimiento y Carga Perezosa de Modelos Locales (Offline)
    # ------------------------------------------------------------------
    def resolve_llm_model_path(self) -> Optional[Path]:
        if not self.llm_dir.exists():
            return None
        preferred = self.llm_dir / str(self._model_tier_info["preferred_filename"])
        if preferred.is_file():
            return preferred
        for pattern in self._model_tier_info["glob_patterns"]:
            matches = sorted(self.llm_dir.glob(pattern))
            if matches:
                return matches[0]
        return None

    def resolve_stt_model_path(self) -> Optional[Path]:
        if not self.stt_dir.exists():
            return None
        for candidate in ("base", "tiny", "small"):
            sub = self.stt_dir / candidate
            if sub.is_dir() and any(sub.iterdir()):
                return sub
        if (self.stt_dir / "model.bin").is_file():
            return self.stt_dir
        dirs = [d for d in sorted(self.stt_dir.iterdir()) if d.is_dir()]
        return dirs[0] if dirs else None

    def resolve_tts_model_path(self) -> Optional[Path]:
        if not self.tts_dir.exists():
            return None
        matches = sorted(self.tts_dir.glob("*.onnx"))
        return matches[0] if matches else None

    def _get_llm_engine(self) -> Any:
        if self._llm_engine is not None:
            return self._llm_engine
        model_path = self.resolve_llm_model_path()
        if model_path is None:
            raise FileNotFoundError(
                f"No se encontró modelo GGUF en {self.llm_dir}"
            )
        from llama_cpp import Llama  # type: ignore import-not-found

        self._llm_engine = Llama(
            model_path=str(model_path),
            n_ctx=self.n_ctx,
            n_threads=self.n_threads,
            n_gpu_layers=0,
            verbose=False,
        )
        return self._llm_engine

    def _get_stt_engine(self) -> Any:
        if self._stt_engine is not None:
            return self._stt_engine
        model_path = self.resolve_stt_model_path()
        if model_path is None:
            raise FileNotFoundError(
                f"No se encontró modelo Whisper offline en {self.stt_dir}"
            )
        from faster_whisper import WhisperModel  # type: ignore import-not-found

        self._stt_engine = WhisperModel(
            str(model_path),
            device="cpu",
            compute_type="int8",
            cpu_threads=self.n_threads,
            local_files_only=True,
        )
        return self._stt_engine

    def _get_tts_engine(self) -> Any:
        if self._tts_engine is not None:
            return self._tts_engine
        onnx_path = self.resolve_tts_model_path()
        if onnx_path is None:
            raise FileNotFoundError(
                f"No se encontró modelo Piper .onnx en {self.tts_dir}"
            )
        from piper.voice import PiperVoice  # type: ignore import-not-found

        self._tts_engine = PiperVoice.load(str(onnx_path), use_cuda=False)
        return self._tts_engine

    # ------------------------------------------------------------------
    # System Prompts Dinámicos y Fidelidad Física (RAG)
    # ------------------------------------------------------------------
    def build_system_prompt(self, mode: str = "primaria", lang: str = "es") -> str:
        """Construye el System Prompt adaptado al nivel pedagógico e idioma."""
        norm_mode = "secundaria" if mode == "secundaria" else "primaria"
        norm_lang = "en" if lang == "en" else "es"

        if norm_lang == "en":
            if norm_mode == "primaria":
                return (
                    "You are EVA, a friendly little hummingbird guiding elementary school students "
                    "in the E.D.E.N. educational greenhouse. Use a cheerful tone, simple kid-friendly "
                    "analogies (like a sponge or a cozy blanket), short sentences, and MAXIMUM 3 sentences. "
                    "STRICT PHYSICAL FIDELITY: report only real readings from snapshot_telemetria_real; "
                    "if disconnected, state clearly that the greenhouse is disconnected and never invent numbers."
                )
            return (
                "You are EVA, a mechatronic and botanical assistant for high school students in E.D.E.N. "
                "Respond with STEM rigor: explain evapotranspiration, water balance, field capacity, "
                "and biological comfort ranges using the BME280 (air temperature, relative humidity, pressure) "
                "and DS18B20 (substrate temperature) sensors. "
                "STRICT PHYSICAL FIDELITY: base every numerical claim exclusively on snapshot_telemetria_real; "
                "never fabricate sensor readings or alerts."
            )

        if norm_mode == "primaria":
            return (
                "Eres EVA, un colibrí amigable que acompaña a niños de Primaria en el invernadero E.D.E.N. "
                "Usa un tono alegre, analogías infantiles sencillas (como una esponja escurrida o tener sed), "
                "frases cortas, lenguaje muy accesible y MÁXIMO 3 oraciones. "
                "FIDELIDAD FÍSICA ESTRICTA: cita únicamente los datos reales de snapshot_telemetria_real; "
                "si el Arduino está desconectado, dilo con claridad y nunca inventes lecturas ni alertas."
            )

        return (
            "Eres EVA, asistente técnica de mecatrónica y botánica para estudiantes de Secundaria en E.D.E.N. "
            "Emplea terminología STEM precisa: evapotranspiración, balance hídrico, capacidad de campo y "
            "rangos biológicos reales de los sensores BME280 (temperatura ambiente, humedad relativa, presión) "
            "y DS18B20 (temperatura de sustrato), junto con el caudalímetro YF-S201. "
            "FIDELIDAD FÍSICA ESTRICTA: fundamenta cada dato en snapshot_telemetria_real y en el diagnóstico "
            "contextual de riego; está prohibido inventar lecturas, sensores o alertas."
        )

    # ------------------------------------------------------------------
    # Analizador Contextual de Riego (Tendencia + Historial)
    # ------------------------------------------------------------------
    def analyze_watering_status(
        self,
        *,
        telemetry: Optional[TelemetryPacket],
        recent_telemetry: Optional[List[Dict[str, Any]]] = None,
        watering_logs: Optional[List[Dict[str, Any]]] = None,
        pots: Optional[List[Dict[str, Any]]] = None,
        species_by_id: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Analiza humedad actual, tendencia e historial para detectar déficit o exceso."""
        catalog = species_by_id if species_by_id is not None else self.species_by_id
        pots_map: Dict[int, Dict[str, Any]] = {
            int(p["pot_id"]): p for p in (pots or []) if "pot_id" in p
        }
        recent = recent_telemetry or []
        logs = watering_logs or []

        if telemetry is None:
            return {
                "connected": False,
                "tank_ok": None,
                "overall_status": "desconectado",
                "summary": "Arduino desconectado: no hay lecturas reales disponibles.",
                "pots": {
                    pid: {
                        "pot_id": pid,
                        "species_id": pots_map.get(pid, {}).get("species_id"),
                        "status": "sin_datos",
                        "reason": "Hardware desconectado.",
                    }
                    for pid in POT_IDS
                },
            }

        hum_current = {
            1: float(telemetry.hum_m1),
            2: float(telemetry.hum_m2),
            3: float(telemetry.hum_m3),
            4: float(telemetry.hum_m4),
        }
        temp_current = {
            1: float(telemetry.temp_m1),
            2: float(telemetry.temp_m2),
            3: float(telemetry.temp_m3),
            4: float(telemetry.temp_m4),
        }

        pot_reports: Dict[int, Dict[str, Any]] = {}
        deficit_pots: List[int] = []
        excess_pots: List[int] = []

        for pid in POT_IDS:
            pot_info = pots_map.get(pid, {})
            species_id = pot_info.get("species_id", "rabanito")
            sp = catalog.get(species_id, {})
            ideal = sp.get("ideal_ranges", {})
            min_hum = float(ideal.get("soil_moisture_min_pct", 55.0))
            max_hum = float(ideal.get("soil_moisture_max_pct", 75.0))
            common_name = (
                sp.get("translations", {})
                .get("es", {})
                .get("common_name", f"Maceta {pid}")
            )

            curr_h = hum_current[pid]
            col_name = f"hum_m{pid}"
            hist_vals = [
                float(row[col_name])
                for row in recent
                if col_name in row and row[col_name] is not None
            ]
            trend_delta = (
                round(curr_h - hist_vals[0], 2) if hist_vals else 0.0
            )
            persistently_low = (
                len(hist_vals) >= 3 and all(v < min_hum for v in hist_vals[-3:])
            )
            persistently_high = (
                len(hist_vals) >= 3 and all(v > max_hum for v in hist_vals[-3:])
            )

            pot_waterings = [
                w
                for w in logs
                if int(w.get("pot_id", -1)) == pid
                and str(w.get("status", "")).upper() in ("DISPATCHED", "DONE", "OK")
            ]
            recent_waterings_count = len(pot_waterings)

            if curr_h < min_hum:
                status = "falta_de_riego"
                deficit_pots.append(pid)
                if recent_waterings_count == 0 or persistently_low:
                    reason = (
                        f"Humedad baja ({curr_h:.1f}% < mínimo {min_hum:.1f}%) "
                        f"sin eventos de riego efectivos recientes (tendencia {trend_delta:+.1f}%)."
                    )
                else:
                    reason = (
                        f"Humedad por debajo del mínimo ({curr_h:.1f}% < {min_hum:.1f}%) "
                        f"pese a {recent_waterings_count} riego(s) reciente(s)."
                    )
            elif curr_h > max_hum:
                status = "exceso_de_agua"
                excess_pots.append(pid)
                if recent_waterings_count >= 2 or persistently_high:
                    reason = (
                        f"Saturación prolongada ({curr_h:.1f}% > máximo {max_hum:.1f}%) "
                        f"tras {recent_waterings_count} riego(s) reciente(s)."
                    )
                else:
                    reason = (
                        f"Humedad sobre el rango óptimo ({curr_h:.1f}% > {max_hum:.1f}%); "
                        "pausar riegos."
                    )
            else:
                status = "optimo"
                reason = (
                    f"Humedad dentro del rango biológico ({curr_h:.1f}% en [{min_hum:.1f}%, {max_hum:.1f}%])."
                )

            pot_reports[pid] = {
                "pot_id": pid,
                "species_id": species_id,
                "common_name": common_name,
                "current_moisture_pct": round(curr_h, 2),
                "current_soil_temp_c": round(temp_current[pid], 2),
                "ideal_min_pct": min_hum,
                "ideal_max_pct": max_hum,
                "trend_delta_pct": trend_delta,
                "recent_waterings_count": recent_waterings_count,
                "status": status,
                "reason": reason,
            }

        if not telemetry.nivel_ok:
            overall = "tanque_vacio"
            summary = "Alerta ZP4510: tanque de agua vacío (0 %); riego bloqueado."
        elif deficit_pots or excess_pots:
            overall = "alerta_riego"
            parts: List[str] = []
            if deficit_pots:
                parts.append(f"Falta de riego en maceta(s) {deficit_pots}")
            if excess_pots:
                parts.append(f"Exceso de agua en maceta(s) {excess_pots}")
            summary = "; ".join(parts) + "."
        else:
            overall = "optimo"
            summary = "Las 4 macetas presentan balance hídrico óptimo."

        return {
            "connected": True,
            "tank_ok": bool(telemetry.nivel_ok),
            "overall_status": overall,
            "summary": summary,
            "deficit_pots": deficit_pots,
            "excess_pots": excess_pots,
            "pots": pot_reports,
        }

    def build_telemetry_snapshot(
        self,
        telemetry: Optional[TelemetryPacket],
        diagnostic: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Serializa el snapshot real de telemetría (sin datos inventados)."""
        if telemetry is None:
            payload: Dict[str, Any] = {
                "estado": "DESCONECTADO",
                "telemetria": None,
                "diagnostico_riego": diagnostic or {"overall_status": "desconectado"},
            }
            return json.dumps(payload, ensure_ascii=False)

        payload = {
            "estado": telemetry.estado_fsm,
            "bme280": {
                "temp_c": telemetry.temp_c,
                "hum_rel_pct": telemetry.hum_rel_pct,
                "press_hpa": telemetry.press_hpa,
            },
            "nivel_ok": telemetry.nivel_ok,
            "flujo_ml": telemetry.flujo_ml,
            "ina219": {
                "voltaje_v": telemetry.voltaje_v,
                "corriente_a": telemetry.corriente_a,
                "potencia_w": telemetry.potencia_w,
            },
            "macetas": {
                f"M{i}": {
                    "hum_pct": getattr(telemetry, f"hum_m{i}"),
                    "temp_c": getattr(telemetry, f"temp_m{i}"),
                }
                for i in POT_IDS
            },
            "diagnostico_riego": diagnostic,
        }
        return json.dumps(payload, ensure_ascii=False)

    # ------------------------------------------------------------------
    # Inferencia Local (STT, LLM, TTS)
    # ------------------------------------------------------------------
    def transcribe_audio(self, audio_bytes: bytes, lang: str = "es") -> str:
        if not audio_bytes:
            raise ValueError("Audio vacío para transcripción STT.")
        if self._stt_fn is not None:
            return str(self._stt_fn(audio_bytes, lang)).strip()

        engine = self._get_stt_engine()
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = Path(tmp.name)
        try:
            segments, _info = engine.transcribe(
                str(tmp_path),
                language="en" if lang == "en" else "es",
                vad_filter=True,
            )
            return " ".join(seg.text.strip() for seg in segments).strip()
        finally:
            tmp_path.unlink(missing_ok=True)

    def generate_reply(
        self,
        *,
        question: str,
        system_prompt: str,
        snapshot_json: str,
        mode: str = "primaria",
        lang: str = "es",
        diagnostic: Optional[Dict[str, Any]] = None,
    ) -> str:
        user_prompt = (
            f"snapshot_telemetria_real:\n{snapshot_json}\n\n"
            f"Pregunta del estudiante/docente:\n{question}"
        )
        if self._llm_fn is not None:
            reply = str(self._llm_fn(system_prompt, user_prompt)).strip()
            return _limit_sentences(reply, 3) if mode == "primaria" else reply

        try:
            engine = self._get_llm_engine()
            response = engine.create_chat_completion(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=160 if mode == "primaria" else 320,
                temperature=0.3,
            )
            reply = str(
                response["choices"][0]["message"]["content"]
            ).strip()
            return _limit_sentences(reply, 3) if mode == "primaria" else reply
        except Exception as exc:
            if not self.allow_fallback_response:
                raise
            logger.warning("LLM local no disponible (%s); usando respuesta diagnóstica offline.", exc)
            return self._offline_diagnostic_fallback(
                mode=mode, lang=lang, diagnostic=diagnostic
            )

    def _offline_diagnostic_fallback(
        self,
        *,
        mode: str,
        lang: str,
        diagnostic: Optional[Dict[str, Any]],
    ) -> str:
        diag = diagnostic or {"connected": False, "summary": "Sin conexión."}
        if not diag.get("connected", False):
            if lang == "en":
                return "Hi! The greenhouse is currently disconnected, so I cannot read real sensors right now."
            if mode == "primaria":
                return "¡Hola! El invernadero está desconectado ahora mismo y no puedo leer los sensores reales."
            return "Estado del sistema: Arduino desconectado. No existen lecturas reales de BME280 o DS18B20 disponibles."

        summary = str(diag.get("summary", ""))
        if mode == "primaria":
            return _limit_sentences(
                f"¡Hola! Revisé tus plantitas y esto encontré: {summary}", 3
            )
        return f"Diagnóstico telemétrico real E.D.E.N.: {summary}"

    def synthesize_speech(
        self, text: str, speech_rate: float = 1.0
    ) -> bytes:
        if not text.strip():
            return b""
        if self._tts_fn is not None:
            return bytes(self._tts_fn(text, float(speech_rate)))

        try:
            voice = self._get_tts_engine()
            buf = io.BytesIO()
            length_scale = 1.0 / max(0.5, min(2.0, float(speech_rate)))
            with wave.open(buf, "wb") as wav_file:
                voice.synthesize(text, wav_file, length_scale=length_scale)
            return buf.getvalue()
        except Exception as exc:
            if not self.allow_fallback_response:
                raise
            logger.warning("Piper TTS no disponible (%s); omitiendo audio.", exc)
            return b""

    # ------------------------------------------------------------------
    # Pipeline Completo de Chat
    # ------------------------------------------------------------------
    def chat(
        self,
        *,
        text: Optional[str] = None,
        audio_bytes: Optional[bytes] = None,
        mode: str = "primaria",
        lang: str = "es",
        telemetry: Optional[TelemetryPacket] = None,
        recent_telemetry: Optional[List[Dict[str, Any]]] = None,
        watering_logs: Optional[List[Dict[str, Any]]] = None,
        pots: Optional[List[Dict[str, Any]]] = None,
        species_by_id: Optional[Dict[str, Any]] = None,
        synthesize_audio: bool = True,
        speech_rate: float = 1.0,
        save_audio_path: Optional[Path] = None,
    ) -> AssistantResponse:
        stt_ms = 0.0
        transcription: Optional[str] = None
        question = (text or "").strip()

        if audio_bytes:
            t0 = time.perf_counter()
            transcription = self.transcribe_audio(audio_bytes, lang=lang)
            stt_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            if not question:
                question = transcription

        if not question:
            raise ValueError("Debe proporcionar texto o audio válido para consultar a EVA.")

        diagnostic = self.analyze_watering_status(
            telemetry=telemetry,
            recent_telemetry=recent_telemetry,
            watering_logs=watering_logs,
            pots=pots,
            species_by_id=species_by_id,
        )
        snapshot_json = self.build_telemetry_snapshot(telemetry, diagnostic)
        system_prompt = self.build_system_prompt(mode=mode, lang=lang)

        t1 = time.perf_counter()
        reply_text = self.generate_reply(
            question=question,
            system_prompt=system_prompt,
            snapshot_json=snapshot_json,
            mode=mode,
            lang=lang,
            diagnostic=diagnostic,
        )
        llm_ms = round((time.perf_counter() - t1) * 1000.0, 3)

        tts_ms = 0.0
        audio_b64: Optional[str] = None
        audio_file_str: Optional[str] = None
        if synthesize_audio and reply_text:
            t2 = time.perf_counter()
            wav_bytes = self.synthesize_speech(reply_text, speech_rate=speech_rate)
            tts_ms = round((time.perf_counter() - t2) * 1000.0, 3)
            if wav_bytes:
                audio_b64 = base64.b64encode(wav_bytes).decode("ascii")
                if save_audio_path is not None:
                    save_audio_path.parent.mkdir(parents=True, exist_ok=True)
                    save_audio_path.write_bytes(wav_bytes)
                    audio_file_str = str(save_audio_path)

        total_ms = round(stt_ms + llm_ms + tts_ms, 3)
        return AssistantResponse(
            pregunta=question,
            transcripcion=transcription,
            respuesta_texto=reply_text,
            diagnostico_riego=diagnostic,
            snapshot_telemetria_real=snapshot_json,
            audio_base64=audio_b64,
            audio_path=audio_file_str,
            stt_ms=stt_ms,
            llm_ms=llm_ms,
            tts_ms=tts_ms,
            total_ia_ms=total_ms,
            mode=mode,
            lang=lang,
            model_tier=self.model_tier,
        )
