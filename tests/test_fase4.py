"""Pruebas unitarias e integración de la Fase 4:
- EdenAssistant (Qwen 2.5 CPU-only, autoselección RAM, prompts Primaria/Secundaria,
  fidelidad física RAG, analizador contextual de riego, STT/TTS locales con mocks).
- ProfilerWorker (4 escenarios de tesis, muestreo en hilo independiente y perfilador.csv).
- Endpoints FastAPI: /api/ai/chat, /api/thesis/dosificacion, /api/thesis/profiler,
  /api/thesis/eval-ia.
- Verificación de escritura correcta en los 5 CSV de tesis dentro de `tmp_path`.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import time
import wave
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from backend.ai.assistant import EdenAssistant, select_qwen_model_tier
from backend.core.protocol import TelemetryPacket, WaterCommand
from backend.db.database import Database, load_encarta_botanica
from backend.db.exporters import (
    CONSULTAS_IA_FILENAME,
    CSV_SCHEMAS,
    DOSIFICACION_FILENAME,
    ORDENES_HMI_FILENAME,
    PERFILADOR_FILENAME,
    TELEMETRIA_FILENAME,
    ThesisCSVExporter,
)
from backend.main import create_app
from backend.profiler.profiler_worker import ProfilerWorker
from backend.serial_comm.serial_worker import CommandRecord


def _make_wav_bytes(duration_frames: int = 800) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * duration_frames)
    return buf.getvalue()


def _sample_packet(
    *,
    hum_m1: float = 40.0,
    hum_m2: float = 88.0,
    hum_m3: float = 65.0,
    hum_m4: float = 62.0,
    nivel_ok: bool = True,
) -> TelemetryPacket:
    return TelemetryPacket(
        temp_c=23.5,
        hum_rel_pct=62.0,
        press_hpa=1012.8,
        hum_m1=hum_m1,
        hum_m2=hum_m2,
        hum_m3=hum_m3,
        hum_m4=hum_m4,
        temp_m1=20.1,
        temp_m2=20.4,
        temp_m3=19.8,
        temp_m4=20.0,
        flujo_ml=0.0,
        nivel_ok=nivel_ok,
        voltaje_v=12.1,
        corriente_a=0.85,
        potencia_w=10.285,
        pos_x=100.0,
        pos_y=100.0,
        pos_z=150.0,
        estado_fsm="IDLE",
    )


class _FakeSerialWorker:
    """Stub liviano de SerialWorker para pruebas de integración sin hardware físico."""

    def __init__(self, exporter: ThesisCSVExporter, telemetry: TelemetryPacket) -> None:
        self._exporter = exporter
        self._telemetry = telemetry
        self.status = "CONNECTED"
        self.active_port = "MOCK_COM"
        self.manual_port = None
        self.is_running = False
        self._on_telemetry = None

    def start(self) -> None:
        self.is_running = True

    def stop(self) -> None:
        self.is_running = False

    def get_latest_telemetry(self) -> TelemetryPacket:
        return self._telemetry

    def enqueue_command(self, cmd: Any) -> CommandRecord:
        now = "2026-12-28T12:00:00"
        self._exporter.append_orden_hmi(
            cmd_id=cmd.cmd_id,
            comando=cmd.cmd,
            t_envio=now,
            t_ack=now,
            t_done=now,
            latencia_ms=12.5,
            estado_final="DONE",
        )
        return CommandRecord(
            cmd_id=cmd.cmd_id,
            comando=cmd.cmd,
            payload=cmd.model_dump(),
            t_envio=now,
            t_ack=now,
            t_done=now,
            latencia_ms=12.5,
            estado_final="DONE",
        )


def test_eden_assistant_prompts_and_ram_selection(tmp_path: Path) -> None:
    tier_8 = select_qwen_model_tier(ram_gb=8.0)
    tier_16 = select_qwen_model_tier(ram_gb=16.0)
    assert tier_8["tier"] == "1.5B"
    assert tier_16["tier"] == "3B"

    assistant = EdenAssistant(
        llm_dir=tmp_path / "llm",
        stt_dir=tmp_path / "stt",
        tts_dir=tmp_path / "tts",
        llm_fn=lambda sys_p, usr_p: "Primera oración. Segunda oración. Tercera oración. Cuarta oración extra.",
    )
    prompt_prim = assistant.build_system_prompt(mode="primaria", lang="es")
    assert "Primaria" in prompt_prim
    assert "MÁXIMO 3 oraciones" in prompt_prim
    assert "snapshot_telemetria_real" in prompt_prim

    prompt_sec = assistant.build_system_prompt(mode="secundaria", lang="es")
    assert "Secundaria" in prompt_sec
    assert "evapotranspiración" in prompt_sec
    assert "balance hídrico" in prompt_sec
    assert "BME280" in prompt_sec
    assert "DS18B20" in prompt_sec

    resp = assistant.chat(
        text="¿Cómo están las plantas?",
        mode="primaria",
        lang="es",
        telemetry=None,
        synthesize_audio=False,
    )
    # Modo Primaria recorta a máximo 3 oraciones
    assert "Cuarta oración" not in resp.respuesta_texto
    assert resp.diagnostico_riego["overall_status"] == "desconectado"
    assert json.loads(resp.snapshot_telemetria_real)["estado"] == "DESCONECTADO"


def test_watering_diagnostic_deficit_excess_optimal_and_disconnected() -> None:
    encarta = load_encarta_botanica()
    species_by_id = {sp["id"]: sp for sp in encarta["species"]}
    assistant = EdenAssistant(species_by_id=species_by_id)

    pots = [
        {"pot_id": 1, "species_id": "rabanito"},            # ideal 55-75
        {"pot_id": 2, "species_id": "lechuga_crespa_baby"}, # ideal 60-80
        {"pot_id": 3, "species_id": "albahaca"},            # ideal 50-70
        {"pot_id": 4, "species_id": "menta"},               # ideal 55-78
    ]
    # M1 baja (40%), M2 saturada (88%), M3 óptima (65%), M4 óptima (62%)
    pkt = _sample_packet(hum_m1=40.0, hum_m2=88.0, hum_m3=65.0, hum_m4=62.0)
    recent = [
        {"hum_m1": 43.0, "hum_m2": 82.0, "hum_m3": 64.0, "hum_m4": 60.0},
        {"hum_m1": 41.0, "hum_m2": 85.0, "hum_m3": 65.0, "hum_m4": 61.0},
        {"hum_m1": 40.0, "hum_m2": 88.0, "hum_m3": 65.0, "hum_m4": 62.0},
    ]
    watering_logs = [
        {"pot_id": 2, "status": "DONE"},
        {"pot_id": 2, "status": "DISPATCHED"},
    ]

    diag = assistant.analyze_watering_status(
        telemetry=pkt,
        recent_telemetry=recent,
        watering_logs=watering_logs,
        pots=pots,
        species_by_id=species_by_id,
    )
    assert diag["connected"] is True
    assert diag["overall_status"] == "alerta_riego"
    assert diag["pots"][1]["status"] == "falta_de_riego"
    assert diag["pots"][2]["status"] == "exceso_de_agua"
    assert diag["pots"][3]["status"] == "optimo"
    assert diag["pots"][4]["status"] == "optimo"

    # Desconectado: sin datos inventados
    diag_off = assistant.analyze_watering_status(
        telemetry=None, pots=pots, species_by_id=species_by_id
    )
    assert diag_off["connected"] is False
    assert diag_off["overall_status"] == "desconectado"
    assert diag_off["pots"][1]["status"] == "sin_datos"


def test_profiler_worker_four_scenarios_csv(tmp_path: Path) -> None:
    exporter = ThesisCSVExporter(exports_dir=tmp_path)
    pkt = _sample_packet()
    profiler = ProfilerWorker(
        exporter=exporter,
        telemetry_provider=lambda: pkt,
        sample_interval_s=0.05,
    )

    for scenario in (
        "1_reposo",
        "2_movimiento_sin_ia",
        "3_solo_ia",
        "4_simultaneo",
    ):
        profiler.start_session(scenario, sample_interval_s=0.05)
        time.sleep(0.08)
        if scenario in ("3_solo_ia", "4_simultaneo"):
            sample = profiler.record_inference_sample(
                stt_ms=110.5, llm_ms=420.2, tts_ms=95.3
            )
            assert sample is not None
            assert sample["total_ia_ms"] == pytest.approx(626.0, abs=0.1)
            assert "timestamp" in sample
        status = profiler.stop_session()
        assert status["active"] is False
        assert status["samples_count"] >= 1

    csv_path = exporter.get_path(PERFILADOR_FILENAME)
    with csv_path.open("r", newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == CSV_SCHEMAS[PERFILADOR_FILENAME]
    recorded_scenarios = {r[0] for r in rows[1:]}
    assert recorded_scenarios == {
        "1_reposo",
        "2_movimiento_sin_ia",
        "3_solo_ia",
        "4_simultaneo",
    }


def test_fase4_api_endpoints_and_all_five_csvs(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "eden_fase4.db")
    exporter = ThesisCSVExporter(exports_dir=tmp_path / "exports")
    pkt = _sample_packet(hum_m1=42.0, hum_m2=86.0)
    fake_worker = _FakeSerialWorker(exporter, pkt)

    wav_in = _make_wav_bytes(400)
    wav_out = _make_wav_bytes(600)

    mock_assistant = EdenAssistant(
        llm_dir=tmp_path / "models" / "llm",
        stt_dir=tmp_path / "models" / "stt",
        tts_dir=tmp_path / "models" / "tts",
        llm_fn=lambda sys_p, usr_p: "La maceta 1 tiene 42% de humedad y necesita riego.",
        stt_fn=lambda audio_b, lang: "¿Qué maceta necesita agua?",
        tts_fn=lambda text, rate: wav_out,
    )
    profiler = ProfilerWorker(
        exporter=exporter,
        telemetry_provider=fake_worker.get_latest_telemetry,
        sample_interval_s=0.05,
    )

    app = create_app(
        db=db,
        exporter=exporter,
        serial_worker=fake_worker,  # type: ignore[arg-type]
        assistant=mock_assistant,
        profiler=profiler,
        start_serial=False,
        start_scheduler=False,
    )

    try:
        with TestClient(app) as client:
            # Login Admin
            r_login = client.post(
                "/api/auth/login", json={"username": "admin", "password": "admin"}
            )
            assert r_login.status_code == 200
            hdr = {"X-Session-Token": r_login.json()["token"]}

            # 1. Telemetría real y Orden HMI para poblar telemetria.csv y ordenes_hmi.csv
            exporter.append_telemetry(pkt, etiqueta_sesion="fase4_test")
            fake_worker.enqueue_command(WaterCommand(pot_id=1, volume_ml=35.0))

            # 2. Iniciar perfilador en escenario 4_simultaneo
            r_prof_start = client.post(
                "/api/thesis/profiler",
                json={
                    "action": "start",
                    "escenario": "4_simultaneo",
                    "sample_interval_s": 0.05,
                },
                headers=hdr,
            )
            assert r_prof_start.status_code == 200
            assert r_prof_start.json()["active"] is True

            # 3. Chat con EVA por texto
            r_chat_txt = client.post(
                "/api/ai/chat",
                json={"text": "¿Cómo está la maceta 1?", "mode": "secundaria"},
                headers=hdr,
            )
            assert r_chat_txt.status_code == 200
            body_txt = r_chat_txt.json()
            assert "42%" in body_txt["respuesta_texto"]
            assert body_txt["diagnostico_riego"]["pots"]["1"]["status"] == "falta_de_riego"
            assert body_txt["audio_base64"] == base64.b64encode(wav_out).decode("ascii")
            assert body_txt["metricas"]["total_ia_ms"] >= 0.0

            # 4. Chat con EVA por audio (STT + LLM + TTS + log_for_eval)
            r_chat_aud = client.post(
                "/api/ai/chat",
                json={
                    "audio_base64": base64.b64encode(wav_in).decode("ascii"),
                    "log_for_eval": True,
                },
                headers=hdr,
            )
            assert r_chat_aud.status_code == 200
            body_aud = r_chat_aud.json()
            assert body_aud["transcripcion"] == "¿Qué maceta necesita agua?"
            assert body_aud["pregunta"] == "¿Qué maceta necesita agua?"

            # Detener perfilador
            r_prof_stop = client.post(
                "/api/thesis/profiler", json={"action": "stop"}, headers=hdr
            )
            assert r_prof_stop.status_code == 200
            assert r_prof_stop.json()["active"] is False
            assert r_prof_stop.json()["samples_count"] >= 2

            # 5. Dosificación hídrica (2 ensayos con V_p y V_r -> errores y desviación)
            r_d1 = client.post(
                "/api/thesis/dosificacion",
                json={
                    "ensayo_id": 1,
                    "pot_id": 1,
                    "volumen_objetivo_ml": 50.0,
                    "volumen_sensor_vp_ml": 50.5,
                    "pulsos_flujo": 227,
                    "volumen_probeta_vr_ml": 49.8,
                },
                headers=hdr,
            )
            assert r_d1.status_code == 201
            assert r_d1.json()["error_vp_ml"] == pytest.approx(0.5)
            assert r_d1.json()["error_sensor_vs_probeta_ml"] == pytest.approx(0.7)

            r_d2 = client.post(
                "/api/thesis/dosificacion",
                json={
                    "ensayo_id": 2,
                    "pot_id": 2,
                    "volumen_objetivo_ml": 50.0,
                    "volumen_sensor_vp_ml": 49.5,
                    "pulsos_flujo": 223,
                    "volumen_probeta_vr_ml": 50.0,
                },
                headers=hdr,
            )
            assert r_d2.status_code == 201
            r_d_list = client.get("/api/thesis/dosificacion", headers=hdr)
            assert r_d_list.status_code == 200
            summary_d = r_d_list.json()["summary"]
            assert summary_d["total_ensayos"] == 2
            assert summary_d["ensayos_con_probeta"] == 2
            assert summary_d["mae_vp_ml"] == pytest.approx(0.5)
            assert summary_d["std_error_vp_ml"] > 0.0

            # 6. Validador de 50 consultas IA
            r_eval = client.post(
                "/api/thesis/eval-ia",
                json={
                    "pregunta": "¿Cuál es la temperatura del BME280?",
                    "respuesta_llm": "La temperatura ambiente real es 23.5 °C.",
                    "stt_ms": 95.0,
                    "llm_ms": 380.0,
                    "tts_ms": 80.0,
                    "interpretacion": 5,
                    "recuperacion_datos": 5,
                    "coherencia": 5,
                    "fidelidad": 5,
                },
                headers=hdr,
            )
            assert r_eval.status_code == 201
            r_eval_get = client.get("/api/thesis/eval-ia", headers=hdr)
            assert r_eval_get.status_code == 200
            # 1 de chat(log_for_eval=True) + 1 manual = 2 consultas
            assert r_eval_get.json()["summary"]["total"] == 2
            assert r_eval_get.json()["summary"]["remaining"] == 48

            # 7. Verificación de los 5 archivos CSV de tesis en tmp_path
            for filename in (
                TELEMETRIA_FILENAME,
                DOSIFICACION_FILENAME,
                PERFILADOR_FILENAME,
                ORDENES_HMI_FILENAME,
                CONSULTAS_IA_FILENAME,
            ):
                csv_file = exporter.get_path(filename)
                assert csv_file.is_file(), f"Falta CSV: {filename}"
                with csv_file.open("r", newline="", encoding="utf-8") as fh:
                    rows = list(csv.reader(fh))
                assert rows[0] == CSV_SCHEMAS[filename]
                assert len(rows) >= 2, f"CSV sin filas de datos: {filename}"
    finally:
        db.close()
