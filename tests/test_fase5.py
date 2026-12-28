"""Pruebas unitarias e integración de la Fase 5:
- Generador offline de los 5 gráficos PNG de tesis (300 DPI, matplotlib Agg) en `tmp_path`
  tanto con CSVs poblados como con CSVs vacíos/faltantes.
- Endpoints `POST /api/thesis/charts/generate` y `POST /api/thesis/open-exports` (RBAC Admin).
- Servido estático de `frontend/index.html`, `/css/styles.css` y `/js/app.js` en `/`.
- Auditoría Zero-CDN: cero URLs externas (`http://`, `https://`, CDNs) en `frontend/`.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from backend.ai.assistant import EdenAssistant
from backend.core.config import FRONTEND_DIR
from backend.core.protocol import TelemetryPacket
from backend.db.database import Database
from backend.db.exporters import ThesisCSVExporter
from backend.main import create_app
from backend.profiler.charts import CHART_FILENAMES, generate_thesis_charts
from backend.profiler.profiler_worker import ProfilerWorker
from backend.serial_comm.serial_worker import SerialWorker

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _build_test_client(tmp_path: Path) -> tuple[TestClient, ThesisCSVExporter]:
    db = Database(
        db_path=tmp_path / "eden_test.db",
        backup_dir=tmp_path / "backups",
    )
    exporter = ThesisCSVExporter(exports_dir=tmp_path / "exports")
    worker = SerialWorker(exporter=exporter)
    assistant = EdenAssistant(
        llm_dir=tmp_path / "models_llm",
        stt_dir=tmp_path / "models_stt",
        tts_dir=tmp_path / "models_tts",
        llm_fn=lambda _sys, _usr: "Todo en orden.",
        tts_fn=lambda _txt, _rate: b"RIFF0000WAVE",
    )
    profiler = ProfilerWorker(exporter=exporter)
    app = create_app(
        db=db,
        exporter=exporter,
        serial_worker=worker,
        assistant=assistant,
        profiler=profiler,
        start_serial=False,
        start_scheduler=False,
        frontend_dir=FRONTEND_DIR,
    )
    return TestClient(app), exporter


def test_generate_charts_with_empty_csvs(tmp_path: Path) -> None:
    exports_dir = tmp_path / "exports"
    exporter = ThesisCSVExporter(exports_dir=exports_dir)
    assert exporter.exports_dir.is_dir()

    result = generate_thesis_charts(exports_dir=exports_dir)
    assert result["ok"] is True
    assert len(result["charts"]) == 5

    for chart_info in result["charts"]:
        p = Path(chart_info["path"])
        assert p.name in CHART_FILENAMES
        assert p.is_file()
        assert chart_info["has_data"] is False
        assert p.read_bytes().startswith(PNG_MAGIC)


def test_generate_charts_with_populated_csvs(tmp_path: Path) -> None:
    exports_dir = tmp_path / "exports"
    exporter = ThesisCSVExporter(exports_dir=exports_dir)

    for idx, label in enumerate(("normal", "normal", "calor", "calor", "normal")):
        pkt = TelemetryPacket(
            temp_c=22.0 + idx * 0.8,
            hum_rel_pct=60.0 - idx * 1.2,
            press_hpa=1013.2,
            hum_m1=58.0 + idx,
            hum_m2=64.0 - idx,
            hum_m3=52.0 + idx * 0.5,
            hum_m4=70.0 - idx * 0.5,
            temp_m1=20.0 + idx * 0.2,
            temp_m2=20.5 + idx * 0.2,
            temp_m3=19.8 + idx * 0.2,
            temp_m4=21.0 + idx * 0.2,
            flujo_ml=0.0,
            nivel_ok=True,
            voltaje_v=12.1,
            corriente_a=0.85,
            potencia_w=10.285,
            pos_x=100.0,
            pos_y=100.0,
            pos_z=150.0,
            estado_fsm="IDLE",
        )
        exporter.append_telemetry(
            pkt,
            etiqueta_sesion=label,
            timestamp=f"2026-12-28T10:00:0{idx}",
        )

    for ensayo_id in range(1, 5):
        exporter.append_dosificacion(
            ensayo_id=ensayo_id,
            maceta=((ensayo_id - 1) % 4) + 1,
            volumen_objetivo_ml=50.0,
            volumen_sensor_Vp_ml=49.5 + ensayo_id * 0.3,
            pulsos_flujo=224 + ensayo_id,
            volumen_probeta_Vr_ml=50.0 + (ensayo_id % 2) * 0.4,
        )

    for scen, stt, llm, tts, cpu, ram, pwr in (
        ("1_reposo", 0.0, 0.0, 0.0, 8.5, 110.0, 3.2),
        ("2_movimiento_sin_ia", 0.0, 0.0, 0.0, 14.0, 118.0, 11.4),
        ("3_solo_ia", 320.0, 1450.0, 210.0, 62.0, 920.0, 8.9),
        ("4_simultaneo", 340.0, 1520.0, 230.0, 74.0, 945.0, 15.8),
    ):
        exporter.append_perfilador(
            escenario=scen,
            stt_ms=stt,
            llm_ms=llm,
            tts_ms=tts,
            cpu_pct=cpu,
            ram_mb=ram,
            potencia_w=pwr,
        )

    result = generate_thesis_charts(exports_dir=exports_dir)
    assert result["ok"] is True
    assert len(result["charts"]) == 5

    for chart_info in result["charts"]:
        p = Path(chart_info["path"])
        assert p.is_file()
        assert chart_info["has_data"] is True
        assert chart_info["rows"] > 0
        raw = p.read_bytes()
        assert raw.startswith(PNG_MAGIC)
        assert len(raw) > 10_000


def test_thesis_endpoints_and_static_frontend(tmp_path: Path, monkeypatch) -> None:
    raw_client, exporter = _build_test_client(tmp_path)
    with raw_client as client:
        # 1. Frontend servido en / y API intacta
        r_index = client.get("/")
        assert r_index.status_code == 200
        assert "E.D.E.N." in r_index.text

        r_css = client.get("/css/styles.css")
        assert r_css.status_code == 200
        assert "--primary" in r_css.text

        r_js = client.get("/js/app.js")
        assert r_js.status_code == 200
        assert "ws/telemetry" in r_js.text

        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["simulation_mode"] is False

        # 2. Sin auth rechaza endpoints de tesis
        assert client.post("/api/thesis/charts/generate").status_code == 401
        assert client.post("/api/thesis/open-exports").status_code == 401

        # 3. Login Admin y probar endpoints
        login_resp = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin"},
        )
        assert login_resp.status_code == 200
        token = login_resp.json()["token"]
        headers = {"X-Session-Token": token}

        r_gen = client.post("/api/thesis/charts/generate", headers=headers)
        assert r_gen.status_code == 200
        gen_data = r_gen.json()
        assert gen_data["ok"] is True
        assert len(gen_data["charts"]) == 5
        for c in gen_data["charts"]:
            assert Path(c["path"]).is_file()

        opened_paths = []
        monkeypatch.setattr(
            "backend.main.open_folder_in_explorer",
            lambda folder: opened_paths.append(str(folder)) or {"ok": True, "path": str(folder)},
        )
        r_open = client.post("/api/thesis/open-exports", headers=headers)
        assert r_open.status_code == 200
        assert r_open.json()["ok"] is True
        assert opened_paths == [str(exporter.exports_dir)]

        # 4. Login equipo (no admin) debe recibir 403
        pin_resp = client.post(
            "/api/auth/pin-login",
            json={"pot_id": 1, "pin": "1111"},
        )
        assert pin_resp.status_code == 200
        team_headers = {"X-Session-Token": pin_resp.json()["token"]}
        assert client.post("/api/thesis/charts/generate", headers=team_headers).status_code == 403
        assert client.post("/api/thesis/open-exports", headers=team_headers).status_code == 403


def test_frontend_has_zero_external_urls_or_cdn() -> None:
    files = [
        FRONTEND_DIR / "index.html",
        FRONTEND_DIR / "css" / "styles.css",
        FRONTEND_DIR / "js" / "app.js",
    ]
    forbidden_pattern = re.compile(
        r"(https?://|fonts\.googleapis|fonts\.gstatic|cdn\.jsdelivr|unpkg\.com|cdnjs\.cloudflare)",
        re.IGNORECASE,
    )
    for file_path in files:
        assert file_path.is_file(), f"Falta archivo frontend: {file_path}"
        content = file_path.read_text(encoding="utf-8")
        match = forbidden_pattern.search(content)
        assert match is None, (
            f"Referencia externa/CDN prohibida encontrada en {file_path.name}: {match.group(0)}"
        )
