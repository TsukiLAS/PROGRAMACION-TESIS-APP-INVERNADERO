"""Pruebas unitarias de Fase 1: configuración, contrato JSON y exportadores CSV."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.core import config
from backend.core.protocol import (
    AckResponse,
    CommandIdGenerator,
    DoneResponse,
    ErrResponse,
    FanCommand,
    MoveCommand,
    StopCommand,
    TelemetryPacket,
    WaterCommand,
    parse_arduino_line,
    serialize_command,
)
from backend.db.exporters import (
    CONSULTAS_IA_FILENAME,
    CONSULTAS_IA_HEADERS,
    DOSIFICACION_FILENAME,
    DOSIFICACION_HEADERS,
    ORDENES_HMI_FILENAME,
    ORDENES_HMI_HEADERS,
    PERFILADOR_FILENAME,
    PERFILADOR_HEADERS,
    TELEMETRIA_FILENAME,
    TELEMETRIA_HEADERS,
    ThesisCSVExporter,
)


def _sample_telemetry_dict(**overrides: object) -> dict:
    base: dict = {
        "type": "TELEMETRY",
        "timestamp": "2026-12-28T12:00:00",
        "temp_c": 24.3,
        "hum_rel_pct": 61.5,
        "hum_m1": 45.0,
        "hum_m2": 52.0,
        "hum_m3": 48.5,
        "hum_m4": 50.0,
        "temp_m1": 22.1,
        "temp_m2": 22.3,
        "temp_m3": 22.0,
        "temp_m4": 22.4,
        "flujo_ml": 0.0,
        "nivel_ok": True,
        "voltaje_v": 12.1,
        "corriente_a": 0.45,
        "potencia_w": 5.45,
        "pos_x": 120.0,
        "pos_y": 240.0,
        "pos_z": 80.0,
        "estado_fsm": "IDLE",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Pruebas de backend/core/config.py
# ---------------------------------------------------------------------------
def test_config_constraints_and_paths() -> None:
    assert config.SIMULATION_MODE is False
    assert config.settings.simulation_mode is False
    assert config.SERIAL_BAUDRATE == 115200
    assert config.AXIS_X_MAX_MM == 400.0
    assert config.AXIS_Y_MAX_MM == 400.0
    assert config.AXIS_Z_MAX_MM == 250.0
    assert config.DEFAULT_MAX_WATER_VOLUME_ML == 150.0
    assert config.DEFAULT_INACTIVITY_TIMEOUT_MIN == 15

    # Todas las rutas clave deben ser absolutas (compatibles con PyInstaller)
    for p in (
        config.BUNDLE_DIR,
        config.APP_ROOT,
        config.BACKEND_DIR,
        config.FRONTEND_DIR,
        config.MODELS_DIR,
        config.DATA_DIR,
        config.EXPORTS_DIR,
        config.CHARTS_DIR,
        config.SQLITE_DB_PATH,
    ):
        assert isinstance(p, Path)
        assert p.is_absolute()


# ---------------------------------------------------------------------------
# Pruebas de backend/core/protocol.py
# ---------------------------------------------------------------------------
def test_telemetry_with_and_without_press_hpa() -> None:
    pkt_without = TelemetryPacket(**_sample_telemetry_dict())
    assert pkt_without.press_hpa is None

    pkt_with = TelemetryPacket(**_sample_telemetry_dict(press_hpa=1013.25))
    assert pkt_with.press_hpa == pytest.approx(1013.25)


def test_telemetry_rejects_invalid_values_and_extra_fields() -> None:
    # Presión atmosférica fuera de rango BME280
    with pytest.raises(ValidationError):
        TelemetryPacket(**_sample_telemetry_dict(press_hpa=1500.0))

    # Recorrido Z fuera de límite 250 mm
    with pytest.raises(ValidationError):
        TelemetryPacket(**_sample_telemetry_dict(pos_z=260.0))

    # Campo extra no permitido
    with pytest.raises(ValidationError):
        TelemetryPacket(**_sample_telemetry_dict(campo_inventado=123))


def test_command_id_generator_uniqueness() -> None:
    gen = CommandIdGenerator()
    ids = [gen.next_id() for _ in range(5)]
    assert ids == ["CMD-0001", "CMD-0002", "CMD-0003", "CMD-0004", "CMD-0005"]
    assert len(set(ids)) == 5


def test_commands_serialization_and_validation() -> None:
    water = WaterCommand(cmd_id="CMD-0001", pot_id=2, volume_ml=50)
    line = serialize_command(water)
    assert line.endswith("\n")
    parsed = json.loads(line)
    assert parsed == {
        "cmd_id": "CMD-0001",
        "cmd": "WATER",
        "pot_id": 2,
        "volume_ml": 50.0,
    }

    move = MoveCommand(cmd_id="CMD-0002", x=400.0, y=200.0, z=150.0)
    assert json.loads(serialize_command(move))["cmd"] == "MOVE"

    fan = FanCommand(cmd_id="CMD-0003", state=True)
    assert json.loads(serialize_command(fan))["state"] is True

    stop = StopCommand(cmd_id="CMD-0004")
    assert json.loads(serialize_command(stop))["cmd"] == "STOP"

    # Maceta fuera de matriz 2x2 (1..4)
    with pytest.raises(ValidationError):
        WaterCommand(cmd_id="CMD-0005", pot_id=5, volume_ml=50)

    # Volumen superior al tope de seguridad (150 mL)
    with pytest.raises(ValidationError):
        WaterCommand(cmd_id="CMD-0006", pot_id=1, volume_ml=151.0)

    # Formato de cmd_id inválido
    with pytest.raises(ValidationError):
        WaterCommand(cmd_id="BAD-1", pot_id=1, volume_ml=20.0)


def test_parse_arduino_line_ack_done_err_and_telemetry() -> None:
    ack = parse_arduino_line('{"type":"ACK","cmd_id":"CMD-0001","ok":true}\n')
    assert isinstance(ack, AckResponse)
    assert ack.cmd_id == "CMD-0001"
    assert ack.ok is True

    done = parse_arduino_line(
        '{"type":"DONE","cmd_id":"CMD-0001","ok":true,"volume_ml":50.2,"pulses":226}'
    )
    assert isinstance(done, DoneResponse)
    assert done.volume_ml == pytest.approx(50.2)
    assert done.pulses == 226

    err = parse_arduino_line(
        '{"type":"ERR","cmd_id":"CMD-0001","error":"TANK_EMPTY"}'
    )
    assert isinstance(err, ErrResponse)
    assert err.error == "TANK_EMPTY"

    tel_json = json.dumps(_sample_telemetry_dict(press_hpa=1011.8))
    tel = parse_arduino_line(tel_json)
    assert isinstance(tel, TelemetryPacket)
    assert tel.press_hpa == pytest.approx(1011.8)

    with pytest.raises(ValidationError):
        parse_arduino_line('{"type":"UNKNOWN","cmd_id":"CMD-0001"}')

    with pytest.raises(ValueError):
        parse_arduino_line("   ")


# ---------------------------------------------------------------------------
# Pruebas de backend/db/exporters.py (usando tmp_path, sin tocar data/exports)
# ---------------------------------------------------------------------------
def _read_csv(path: Path) -> list[list[str]]:
    with path.open("r", newline="", encoding="utf-8") as fh:
        return list(csv.reader(fh))


def test_csv_exporter_creates_exact_headers_and_is_idempotent(tmp_path: Path) -> None:
    exporter = ThesisCSVExporter(exports_dir=tmp_path)

    expected = {
        TELEMETRIA_FILENAME: TELEMETRIA_HEADERS,
        DOSIFICACION_FILENAME: DOSIFICACION_HEADERS,
        PERFILADOR_FILENAME: PERFILADOR_HEADERS,
        ORDENES_HMI_FILENAME: ORDENES_HMI_HEADERS,
        CONSULTAS_IA_FILENAME: CONSULTAS_IA_HEADERS,
    }

    for filename, headers in expected.items():
        csv_path = tmp_path / filename
        assert csv_path.exists()
        rows = _read_csv(csv_path)
        assert len(rows) == 1
        assert rows[0] == headers

    # Re-inicializar no debe duplicar encabezados
    exporter.initialize_all()
    for filename in expected:
        assert len(_read_csv(tmp_path / filename)) == 1


def test_csv_exporter_writes_rows_to_all_5_files(tmp_path: Path) -> None:
    exporter = ThesisCSVExporter(exports_dir=tmp_path)

    pkt = TelemetryPacket(**_sample_telemetry_dict(press_hpa=1012.4))
    p_tel = exporter.append_telemetry(pkt, etiqueta_sesion="perturbacion_riego")
    rows_tel = _read_csv(p_tel)
    assert len(rows_tel) == 2
    assert len(rows_tel[1]) == len(TELEMETRIA_HEADERS)
    assert rows_tel[1][0] == "2026-12-28T12:00:00"
    assert rows_tel[1][-1] == "perturbacion_riego"

    p_dos = exporter.append_dosificacion(
        ensayo_id=1,
        maceta=2,
        volumen_objetivo_ml=50.0,
        volumen_sensor_Vp_ml=50.2,
        pulsos_flujo=226,
        volumen_probeta_Vr_ml=49.8,
    )
    rows_dos = _read_csv(p_dos)
    assert len(rows_dos) == 2
    assert rows_dos[1] == ["1", "2", "50.0", "50.2", "226", "49.8"]

    p_perf = exporter.append_perfilador(
        escenario="4_simultaneo",
        stt_ms=320.5,
        llm_ms=1450.0,
        tts_ms=210.5,
        cpu_pct=68.4,
        ram_mb=3420.0,
        potencia_w=14.2,
    )
    rows_perf = _read_csv(p_perf)
    assert len(rows_perf) == 2
    assert rows_perf[1] == [
        "4_simultaneo",
        "320.5",
        "1450.0",
        "210.5",
        "1981.0",
        "68.4",
        "3420.0",
        "14.2",
    ]

    p_ord = exporter.append_orden_hmi(
        cmd_id="CMD-0001",
        comando="WATER",
        t_envio="2026-12-28T12:00:01.000",
        t_ack="2026-12-28T12:00:01.018",
        t_done="2026-12-28T12:00:04.250",
        latencia_ms=18.0,
        estado_final="DONE",
    )
    rows_ord = _read_csv(p_ord)
    assert len(rows_ord) == 2
    assert rows_ord[1][0] == "CMD-0001"
    assert rows_ord[1][-1] == "DONE"

    p_ia = exporter.append_consulta_ia(
        consulta_id=1,
        pregunta="¿Cómo está la humedad de la maceta 2?",
        snapshot_telemetria_real=json.dumps({"hum_m2": 52.0}),
        respuesta_llm="La maceta 2 registra 52.0 % de humedad de sustrato.",
        stt_ms=310.0,
        llm_ms=1200.0,
        tts_ms=190.0,
        interpretacion=1,
        recuperacion_datos=1,
        coherencia=1,
        fidelidad=1,
        timestamp="2026-12-28T12:01:00",
    )
    rows_ia = _read_csv(p_ia)
    assert len(rows_ia) == 2
    assert len(rows_ia[1]) == len(CONSULTAS_IA_HEADERS)
    assert rows_ia[1][0] == "1"
    assert rows_ia[1][-1] == "1"


def test_csv_exporter_validates_scenario_and_pot(tmp_path: Path) -> None:
    exporter = ThesisCSVExporter(exports_dir=tmp_path)

    with pytest.raises(ValueError):
        exporter.append_perfilador(
            escenario="escenario_invalido",
            stt_ms=10.0,
            llm_ms=20.0,
            tts_ms=10.0,
            cpu_pct=15.0,
            ram_mb=500.0,
            potencia_w=5.0,
        )

    with pytest.raises(ValueError):
        exporter.append_dosificacion(
            ensayo_id=1,
            maceta=9,
            volumen_objetivo_ml=50.0,
            volumen_sensor_Vp_ml=50.0,
            pulsos_flujo=225,
        )
