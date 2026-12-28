"""Pruebas automatizadas de la Fase 6: Lanzador de Escritorio, Empaquetado y Docs."""

from __future__ import annotations

import ast
import urllib.error
import urllib.request
from pathlib import Path

import httpx

import run_desktop
from backend.core.config import SIMULATION_MODE
from backend.db.database import Database
from backend.db.exporters import ThesisCSVExporter
from backend.main import create_app


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_run_desktop_imports_and_cli_args() -> None:
    assert SIMULATION_MODE is False
    assert run_desktop.WINDOW_TITLE == "E.D.E.N. — Invernadero Mecatrónico Educativo"
    assert run_desktop.WINDOW_WIDTH == 1280
    assert run_desktop.WINDOW_HEIGHT == 800

    parser = run_desktop.build_arg_parser()
    args = parser.parse_args(["--browser", "--windowed", "--port", "8123", "--no-open"])
    assert args.browser is True
    assert args.windowed is True
    assert args.port == 8123
    assert args.no_open is True


def test_find_free_port() -> None:
    port = run_desktop.find_free_port("127.0.0.1")
    assert isinstance(port, int)
    assert 1024 <= port <= 65535


def test_desktop_server_lifecycle_health_root_and_encarta(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "eden_fase6.db")
    exporter = ThesisCSVExporter(exports_dir=tmp_path / "exports")
    app = create_app(
        db=db,
        exporter=exporter,
        start_serial=False,
        start_scheduler=False,
    )

    server = run_desktop.DesktopServer(app=app, host="127.0.0.1", port=0)
    try:
        base_url = server.start(wait_health=True, timeout_s=15.0)
        assert server.is_running
        assert base_url.startswith("http://127.0.0.1:")

        with httpx.Client(base_url=base_url, timeout=5.0) as client:
            health_resp = client.get("/api/health")
            assert health_resp.status_code == 200
            health_data = health_resp.json()
            assert health_data["ok"] is True
            assert health_data["simulation_mode"] is False

            root_resp = client.get("/")
            assert root_resp.status_code == 200
            assert "E.D.E.N." in root_resp.text

            unauth_encarta = client.get("/api/encarta")
            assert unauth_encarta.status_code == 401

            login_resp = client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "admin"},
            )
            assert login_resp.status_code == 200
            token = login_resp.json()["token"]

            encarta_resp = client.get(
                "/api/encarta",
                headers={"X-Session-Token": token},
            )
            assert encarta_resp.status_code == 200
            encarta_data = encarta_resp.json()
            assert len(encarta_data["species"]) >= 1
    finally:
        server.shutdown(join_timeout_s=10.0)
        db.close()

    assert not server.is_running

    # Verificar que el puerto ya no responde tras el apagado ordenado
    try:
        urllib.request.urlopen(f"{base_url}/api/health", timeout=0.5)
        raised = False
    except (urllib.error.URLError, OSError):
        raised = True
    assert raised is True


def test_build_exe_spec_valid_syntax_and_contents() -> None:
    spec_path = PROJECT_ROOT / "build_exe.spec"
    assert spec_path.is_file()

    content = spec_path.read_text(encoding="utf-8")
    tree = ast.parse(content, filename=str(spec_path))
    compile(tree, filename=str(spec_path), mode="exec")

    assert "run_desktop.py" in content
    assert "frontend" in content
    assert "encarta_botanica.json" in content
    assert "eden_icon.ico" in content
    assert "COLLECT(" in content
    assert "exclude_binaries=True" in content


def test_phase6_packaging_and_docs_present() -> None:
    ps1_path = PROJECT_ROOT / "scripts" / "build_windows.ps1"
    readme_path = PROJECT_ROOT / "README.md"
    req_path = PROJECT_ROOT / "requirements.txt"

    assert ps1_path.is_file()
    assert readme_path.is_file()
    assert req_path.is_file()

    ps1_text = ps1_path.read_text(encoding="utf-8")
    assert "build_exe.spec" in ps1_text
    assert "models\\llm" in ps1_text

    req_text = req_path.read_text(encoding="utf-8")
    for pkg in ("pywebview", "pyinstaller", "llama-cpp-python", "faster-whisper", "piper-tts"):
        assert pkg in req_text

    readme_text = readme_path.read_text(encoding="utf-8")
    for token in ("pytest", "run_desktop.py", "models/llm/", "models/stt/", "models/tts/"):
        assert token in readme_text
