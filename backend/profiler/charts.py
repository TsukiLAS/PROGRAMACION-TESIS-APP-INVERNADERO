"""Generador offline de los 5 gráficos de tesis (300 DPI, matplotlib Agg).

Lee los CSV exportados en `data/exports/`:
1. `1_microclima.png`         -> `telemetria.csv` (Temperatura y HR BME280 + perturbaciones)
2. `2_comparativa_macetas.png` -> `telemetria.csv` (Humedad sustrato y Temp DS18B20 M1..M4)
3. `3_dosificacion_hidrica.png`-> `dosificacion.csv` (Vp vs Vr con desviación estándar sigma)
4. `4_rendimiento_ia.png`      -> `perfilador.csv` (STT + LLM + TTS ms, % CPU y RAM MB)
5. `5_consumo_ina219.png`      -> `perfilador.csv` + `telemetria.csv` (Potencia W y corriente mA)

Si algún CSV aún no existe o no contiene filas válidas, genera el gráfico vacío
con un aviso limpio sin lanzar excepciones.
"""

from __future__ import annotations

import csv
import math
import statistics
from pathlib import Path
from typing import Any, Dict, Final, List, Optional, Tuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from backend.core.config import CHARTS_DIR, EXPORTS_DIR, POT_IDS
from backend.db.exporters import (
    DOSIFICACION_FILENAME,
    PERFILADOR_FILENAME,
    TELEMETRIA_FILENAME,
    VALID_PROFILER_SCENARIOS,
)

CHART_FILENAMES: Final[Tuple[str, ...]] = (
    "1_microclima.png",
    "2_comparativa_macetas.png",
    "3_dosificacion_hidrica.png",
    "4_rendimiento_ia.png",
    "5_consumo_ina219.png",
)

CHART_DPI: Final[int] = 300

# Paleta Verde Bosque / Tesis
COLOR_GREEN: Final[str] = "#2E7D32"
COLOR_BLUE: Final[str] = "#0288D1"
COLOR_ORANGE: Final[str] = "#E65100"
COLOR_PURPLE: Final[str] = "#7B1FA2"
COLOR_SLATE: Final[str] = "#455A64"
COLOR_BG: Final[str] = "#F4F7F2"


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        num = float(s)
        if math.isnan(num) or math.isinf(num):
            return None
        return num
    except ValueError:
        return None


def _read_csv_rows(csv_path: Path) -> List[Dict[str, str]]:
    if not csv_path.is_file() or csv_path.stat().st_size == 0:
        return []
    with csv_path.open("r", newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        return [dict(row) for row in reader]


def _save_empty_chart(out_path: Path, title: str, message: str) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(9, 5), dpi=CHART_DPI)
    try:
        fig.patch.set_facecolor("#FFFFFF")
        ax.set_facecolor(COLOR_BG)
        ax.set_xticks([])
        ax.set_yticks([])
        for spine in ax.spines.values():
            spine.set_color("#CFD8DC")
        ax.set_title(title, fontsize=13, fontweight="bold", color="#1B5E20", pad=14)
        ax.text(
            0.5,
            0.5,
            message,
            ha="center",
            va="center",
            fontsize=11,
            color=COLOR_SLATE,
            bbox=dict(
                boxstyle="round,pad=0.7",
                facecolor="#FFFFFF",
                edgecolor="#B0BEC5",
                linewidth=1.2,
            ),
            transform=ax.transAxes,
        )
        fig.tight_layout()
        fig.savefig(out_path, dpi=CHART_DPI)
    finally:
        plt.close(fig)


def _format_time_labels(timestamps: List[str]) -> List[str]:
    labels: List[str] = []
    for idx, ts in enumerate(timestamps):
        s = str(ts or "").strip()
        if "T" in s:
            labels.append(s.split("T", 1)[1][:8])
        elif " " in s:
            labels.append(s.split(" ", 1)[1][:8])
        else:
            labels.append(s or str(idx + 1))
    return labels


def _generate_microclima(telemetria_csv: Path, out_path: Path) -> Tuple[bool, int]:
    rows = _read_csv_rows(telemetria_csv)
    parsed: List[Tuple[str, float, float, str]] = []
    for r in rows:
        t = _to_float(r.get("temp_c"))
        h = _to_float(r.get("hum_rel_pct"))
        if t is None or h is None:
            continue
        ts = str(r.get("timestamp", "")).strip()
        label = str(r.get("etiqueta_sesion", "normal") or "normal").strip()
        parsed.append((ts, t, h, label))

    title = "1. Microclima BME280 (Temperatura y Humedad Relativa)"
    if not parsed:
        _save_empty_chart(
            out_path,
            title,
            "Sin datos registrados aún en telemetria.csv.\nConecta el hardware para capturar lecturas reales.",
        )
        return False, 0

    x = list(range(len(parsed)))
    temps = [p[1] for p in parsed]
    hums = [p[2] for p in parsed]
    labels = [p[3] for p in parsed]
    x_labels = _format_time_labels([p[0] for p in parsed])

    fig, ax1 = plt.subplots(figsize=(10, 5.2), dpi=CHART_DPI)
    try:
        ax1.set_facecolor("#FAFAFA")
        l1 = ax1.plot(
            x, temps, color=COLOR_ORANGE, linewidth=2.0, marker="o", markersize=3, label="Temp. Ambiente (°C)"
        )
        ax1.set_xlabel("Muestra / Hora (PC)", fontsize=10)
        ax1.set_ylabel("Temperatura (°C)", color=COLOR_ORANGE, fontsize=10)
        ax1.tick_params(axis="y", labelcolor=COLOR_ORANGE)
        ax1.grid(True, linestyle="--", alpha=0.35)

        ax2 = ax1.twinx()
        l2 = ax2.plot(
            x, hums, color=COLOR_BLUE, linewidth=2.0, marker="s", markersize=3, label="Humedad Relativa (%)"
        )
        ax2.set_ylabel("Humedad Relativa (%)", color=COLOR_BLUE, fontsize=10)
        ax2.tick_params(axis="y", labelcolor=COLOR_BLUE)

        # Marcar franjas con etiqueta de perturbación distinta de "normal"
        span_colors = ["#FFE0B2", "#E1BEE7", "#B3E5FC", "#C8E6C9"]
        seen_tags: Dict[str, str] = {}
        i = 0
        while i < len(labels):
            tag = labels[i]
            if tag.lower() != "normal":
                j = i
                while j + 1 < len(labels) and labels[j + 1] == tag:
                    j += 1
                color = seen_tags.setdefault(
                    tag, span_colors[len(seen_tags) % len(span_colors)]
                )
                ax1.axvspan(max(0, i - 0.4), min(len(labels) - 1, j + 0.4), color=color, alpha=0.35)
                mid = (i + j) / 2.0
                ax1.text(
                    mid,
                    0.96,
                    tag,
                    transform=ax1.get_xaxis_transform(),
                    ha="center",
                    va="top",
                    fontsize=8,
                    fontweight="bold",
                    color=COLOR_SLATE,
                    bbox=dict(boxstyle="round,pad=0.2", facecolor="#FFFFFF", alpha=0.85, edgecolor="#B0BEC5"),
                )
                i = j + 1
            else:
                i += 1

        step = max(1, len(x) // 8)
        tick_pos = x[::step]
        ax1.set_xticks(tick_pos)
        ax1.set_xticklabels([x_labels[idx] for idx in tick_pos], rotation=25, ha="right", fontsize=8)

        lines = l1 + l2
        leg_labels = [ln.get_label() for ln in lines]
        ax1.legend(lines, leg_labels, loc="upper left", fontsize=9, frameon=True)
        ax1.set_title(title, fontsize=12, fontweight="bold", color="#1B5E20", pad=12)

        fig.tight_layout()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_path, dpi=CHART_DPI)
    finally:
        plt.close(fig)
    return True, len(parsed)


def _generate_comparativa_macetas(telemetria_csv: Path, out_path: Path) -> Tuple[bool, int]:
    rows = _read_csv_rows(telemetria_csv)
    parsed: List[Dict[str, Any]] = []
    for r in rows:
        hum_vals = [_to_float(r.get(f"hum_m{p}")) for p in POT_IDS]
        temp_vals = [_to_float(r.get(f"temp_m{p}")) for p in POT_IDS]
        if any(v is None for v in hum_vals) or any(v is None for v in temp_vals):
            continue
        parsed.append(
            {
                "ts": str(r.get("timestamp", "")).strip(),
                "hum": [float(v) for v in hum_vals if v is not None],
                "temp": [float(v) for v in temp_vals if v is not None],
            }
        )

    title = "2. Comparativa de Sustrato y Temperatura Radicular (M1–M4)"
    if not parsed:
        _save_empty_chart(
            out_path,
            title,
            "Sin datos registrados aún en telemetria.csv.\nConecta el hardware para comparar las 4 macetas.",
        )
        return False, 0

    x = list(range(len(parsed)))
    x_labels = _format_time_labels([p["ts"] for p in parsed])
    pot_colors = [COLOR_GREEN, COLOR_BLUE, COLOR_ORANGE, COLOR_PURPLE]

    fig, (ax_hum, ax_temp) = plt.subplots(2, 1, figsize=(10, 6.8), dpi=CHART_DPI, sharex=True)
    try:
        for idx, pid in enumerate(POT_IDS):
            ax_hum.plot(
                x,
                [p["hum"][idx] for p in parsed],
                color=pot_colors[idx],
                linewidth=1.9,
                label=f"Maceta {pid}",
            )
            ax_temp.plot(
                x,
                [p["temp"][idx] for p in parsed],
                color=pot_colors[idx],
                linewidth=1.9,
                label=f"Maceta {pid}",
            )

        ax_hum.set_title(title, fontsize=12, fontweight="bold", color="#1B5E20", pad=10)
        ax_hum.set_ylabel("Humedad Sustrato (%)", fontsize=10)
        ax_hum.grid(True, linestyle="--", alpha=0.35)
        ax_hum.legend(loc="upper right", ncol=4, fontsize=8.5)

        ax_temp.set_ylabel("Temp. Radicular DS18B20 (°C)", fontsize=10)
        ax_temp.set_xlabel("Muestra / Hora (PC)", fontsize=10)
        ax_temp.grid(True, linestyle="--", alpha=0.35)

        step = max(1, len(x) // 8)
        tick_pos = x[::step]
        ax_temp.set_xticks(tick_pos)
        ax_temp.set_xticklabels([x_labels[idx] for idx in tick_pos], rotation=25, ha="right", fontsize=8)

        fig.tight_layout()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_path, dpi=CHART_DPI)
    finally:
        plt.close(fig)
    return True, len(parsed)


def _generate_dosificacion_hidrica(dosificacion_csv: Path, out_path: Path) -> Tuple[bool, int]:
    rows = _read_csv_rows(dosificacion_csv)
    by_pot_vp: Dict[int, List[float]] = {pid: [] for pid in POT_IDS}
    by_pot_vr: Dict[int, List[float]] = {pid: [] for pid in POT_IDS}
    valid_rows = 0

    for r in rows:
        pid_f = _to_float(r.get("maceta"))
        vp = _to_float(r.get("volumen_sensor_Vp_ml"))
        if pid_f is None or vp is None:
            continue
        pid = int(pid_f)
        if pid not in POT_IDS:
            continue
        valid_rows += 1
        by_pot_vp[pid].append(vp)
        vr = _to_float(r.get("volumen_probeta_Vr_ml"))
        if vr is not None:
            by_pot_vr[pid].append(vr)

    title = "3. Dosificación Hídrica: Sensor YF-S201 ($V_p$) vs. Probeta ($V_r$)"
    if valid_rows == 0:
        _save_empty_chart(
            out_path,
            "3. Dosificación Hídrica: Sensor YF-S201 (Vp) vs. Probeta (Vr)",
            "Sin ensayos registrados aún en dosificacion.csv.\nRegistra ensayos de dosificación en el panel Tesis.",
        )
        return False, 0

    active_pots = [pid for pid in POT_IDS if by_pot_vp[pid] or by_pot_vr[pid]]
    vp_means: List[float] = []
    vp_stds: List[float] = []
    vr_means: List[float] = []
    vr_stds: List[float] = []

    for pid in active_pots:
        vps = by_pot_vp[pid]
        vrs = by_pot_vr[pid]
        vp_means.append(statistics.mean(vps) if vps else 0.0)
        vp_stds.append(statistics.stdev(vps) if len(vps) > 1 else 0.0)
        vr_means.append(statistics.mean(vrs) if vrs else 0.0)
        vr_stds.append(statistics.stdev(vrs) if len(vrs) > 1 else 0.0)

    x = list(range(len(active_pots)))
    width = 0.35

    fig, ax = plt.subplots(figsize=(9.5, 5.2), dpi=CHART_DPI)
    try:
        ax.bar(
            [i - width / 2 for i in x],
            vp_means,
            width,
            yerr=vp_stds,
            capsize=5,
            color=COLOR_BLUE,
            label="Sensor YF-S201 $V_p$ (mL ± $\\sigma$)",
        )
        ax.bar(
            [i + width / 2 for i in x],
            vr_means,
            width,
            yerr=vr_stds,
            capsize=5,
            color=COLOR_GREEN,
            label="Probeta $V_r$ (mL ± $\\sigma$)",
        )

        ax.set_xticks(x)
        ax.set_xticklabels([f"Maceta {pid}" for pid in active_pots], fontsize=10)
        ax.set_ylabel("Volumen (mL)", fontsize=10)
        ax.set_title(title, fontsize=12, fontweight="bold", color="#1B5E20", pad=12)
        ax.grid(True, axis="y", linestyle="--", alpha=0.35)
        ax.legend(loc="upper right", fontsize=9)

        fig.tight_layout()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_path, dpi=CHART_DPI)
    finally:
        plt.close(fig)
    return True, valid_rows


def _load_profiler_by_scenario(perfilador_csv: Path) -> Tuple[Dict[str, List[Dict[str, float]]], int]:
    rows = _read_csv_rows(perfilador_csv)
    grouped: Dict[str, List[Dict[str, float]]] = {s: [] for s in VALID_PROFILER_SCENARIOS}
    valid_rows = 0

    for r in rows:
        scen = str(r.get("escenario", "")).strip()
        if scen not in grouped:
            continue
        stt = _to_float(r.get("stt_ms")) or 0.0
        llm = _to_float(r.get("llm_ms")) or 0.0
        tts = _to_float(r.get("tts_ms")) or 0.0
        cpu = _to_float(r.get("cpu_pct"))
        ram = _to_float(r.get("ram_mb"))
        pwr = _to_float(r.get("potencia_w"))
        if cpu is None or ram is None or pwr is None:
            continue
        valid_rows += 1
        grouped[scen].append(
            {
                "stt_ms": stt,
                "llm_ms": llm,
                "tts_ms": tts,
                "cpu_pct": cpu,
                "ram_mb": ram,
                "potencia_w": pwr,
            }
        )
    return grouped, valid_rows


def _generate_rendimiento_ia(perfilador_csv: Path, out_path: Path) -> Tuple[bool, int]:
    grouped, valid_rows = _load_profiler_by_scenario(perfilador_csv)
    title = "4. Rendimiento Edge AI por Escenario (Latencias, CPU y RAM)"
    if valid_rows == 0:
        _save_empty_chart(
            out_path,
            title,
            "Sin muestras registradas aún en perfilador.csv.\nEjecuta los 4 escenarios en el panel Tesis.",
        )
        return False, 0

    scenarios = [s for s in VALID_PROFILER_SCENARIOS if grouped[s]]
    stt_avg = [statistics.mean(item["stt_ms"] for item in grouped[s]) for s in scenarios]
    llm_avg = [statistics.mean(item["llm_ms"] for item in grouped[s]) for s in scenarios]
    tts_avg = [statistics.mean(item["tts_ms"] for item in grouped[s]) for s in scenarios]
    cpu_avg = [statistics.mean(item["cpu_pct"] for item in grouped[s]) for s in scenarios]
    ram_avg = [statistics.mean(item["ram_mb"] for item in grouped[s]) for s in scenarios]

    x = list(range(len(scenarios)))
    fig, (ax_lat, ax_sys) = plt.subplots(1, 2, figsize=(11.5, 5.0), dpi=CHART_DPI)
    try:
        # Subgráfico izquierdo: barras apiladas STT + LLM + TTS
        ax_lat.bar(x, stt_avg, width=0.5, color=COLOR_BLUE, label="STT (ms)")
        ax_lat.bar(x, llm_avg, width=0.5, bottom=stt_avg, color=COLOR_GREEN, label="LLM (ms)")
        bottom_tts = [s + l for s, l in zip(stt_avg, llm_avg)]
        ax_lat.bar(x, tts_avg, width=0.5, bottom=bottom_tts, color=COLOR_ORANGE, label="TTS (ms)")
        ax_lat.set_xticks(x)
        ax_lat.set_xticklabels(scenarios, rotation=15, ha="right", fontsize=8.5)
        ax_lat.set_ylabel("Latencia promedio (ms)", fontsize=9.5)
        ax_lat.set_title("Latencias STT + LLM + TTS", fontsize=10.5, fontweight="bold", color="#1B5E20")
        ax_lat.grid(True, axis="y", linestyle="--", alpha=0.35)
        ax_lat.legend(loc="upper left", fontsize=8.5)

        # Subgráfico derecho: % CPU y RAM MB
        width = 0.35
        b1 = ax_sys.bar(
            [i - width / 2 for i in x],
            cpu_avg,
            width,
            color=COLOR_PURPLE,
            label="CPU (%)",
        )
        ax_sys.set_ylabel("CPU (%)", color=COLOR_PURPLE, fontsize=9.5)
        ax_sys.tick_params(axis="y", labelcolor=COLOR_PURPLE)
        ax_sys.set_xticks(x)
        ax_sys.set_xticklabels(scenarios, rotation=15, ha="right", fontsize=8.5)
        ax_sys.grid(True, axis="y", linestyle="--", alpha=0.35)

        ax_ram = ax_sys.twinx()
        b2 = ax_ram.bar(
            [i + width / 2 for i in x],
            ram_avg,
            width,
            color=COLOR_SLATE,
            label="RAM (MB)",
        )
        ax_ram.set_ylabel("RAM Proceso (MB)", color=COLOR_SLATE, fontsize=9.5)
        ax_ram.tick_params(axis="y", labelcolor=COLOR_SLATE)
        ax_sys.set_title("Uso de CPU (%) y RAM (MB)", fontsize=10.5, fontweight="bold", color="#1B5E20")

        handles = [b1, b2]
        ax_sys.legend(handles, ["CPU (%)", "RAM (MB)"], loc="upper left", fontsize=8.5)

        fig.suptitle(title, fontsize=12, fontweight="bold", color="#1B5E20", y=1.01)
        fig.tight_layout()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_path, dpi=CHART_DPI, bbox_inches="tight")
    finally:
        plt.close(fig)
    return True, valid_rows


def _generate_consumo_ina219(
    perfilador_csv: Path,
    telemetria_csv: Path,
    out_path: Path,
) -> Tuple[bool, int]:
    grouped, valid_rows = _load_profiler_by_scenario(perfilador_csv)
    title = "5. Consumo Energético INA219 por Escenario (Potencia W y Corriente mA)"
    if valid_rows == 0:
        _save_empty_chart(
            out_path,
            title,
            "Sin muestras registradas aún en perfilador.csv.\nEjecuta los escenarios para graficar el consumo INA219.",
        )
        return False, 0

    # Calcular voltaje promedio real desde telemetria.csv si existe (fallback 12.0 V nominal)
    tel_rows = _read_csv_rows(telemetria_csv)
    voltages = [
        v for v in (_to_float(r.get("voltaje_v")) for r in tel_rows) if v is not None and v > 0.5
    ]
    mean_voltage = statistics.mean(voltages) if voltages else 12.0

    scenarios = [s for s in VALID_PROFILER_SCENARIOS if grouped[s]]
    watts_avg = [statistics.mean(item["potencia_w"] for item in grouped[s]) for s in scenarios]
    ma_avg = [(w / mean_voltage) * 1000.0 for w in watts_avg]

    x = list(range(len(scenarios)))
    width = 0.35

    fig, ax1 = plt.subplots(figsize=(9.8, 5.2), dpi=CHART_DPI)
    try:
        b1 = ax1.bar(
            [i - width / 2 for i in x],
            watts_avg,
            width,
            color=COLOR_ORANGE,
            label="Potencia promedio (W)",
        )
        ax1.set_ylabel("Potencia (W)", color=COLOR_ORANGE, fontsize=10)
        ax1.tick_params(axis="y", labelcolor=COLOR_ORANGE)
        ax1.set_xticks(x)
        ax1.set_xticklabels(scenarios, rotation=15, ha="right", fontsize=9)
        ax1.grid(True, axis="y", linestyle="--", alpha=0.35)

        ax2 = ax1.twinx()
        b2 = ax2.bar(
            [i + width / 2 for i in x],
            ma_avg,
            width,
            color=COLOR_BLUE,
            label=f"Corriente est. (mA @ {mean_voltage:.1f} V)",
        )
        ax2.set_ylabel("Corriente (mA)", color=COLOR_BLUE, fontsize=10)
        ax2.tick_params(axis="y", labelcolor=COLOR_BLUE)

        ax1.set_title(title, fontsize=12, fontweight="bold", color="#1B5E20", pad=12)
        ax1.legend([b1, b2], [b1.get_label(), b2.get_label()], loc="upper left", fontsize=9)

        fig.tight_layout()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out_path, dpi=CHART_DPI)
    finally:
        plt.close(fig)
    return True, valid_rows


def generate_thesis_charts(
    exports_dir: Optional[Path] = None,
    charts_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Genera los 5 gráficos PNG de tesis a 300 DPI de forma 100 % offline."""
    resolved_exports = (exports_dir or EXPORTS_DIR).resolve()
    resolved_charts = (
        charts_dir
        if charts_dir is not None
        else (resolved_exports / "charts" if exports_dir is not None else CHARTS_DIR)
    ).resolve()
    resolved_charts.mkdir(parents=True, exist_ok=True)

    telemetria_csv = resolved_exports / TELEMETRIA_FILENAME
    dosificacion_csv = resolved_exports / DOSIFICACION_FILENAME
    perfilador_csv = resolved_exports / PERFILADOR_FILENAME

    specs = [
        (
            CHART_FILENAMES[0],
            lambda out: _generate_microclima(telemetria_csv, out),
        ),
        (
            CHART_FILENAMES[1],
            lambda out: _generate_comparativa_macetas(telemetria_csv, out),
        ),
        (
            CHART_FILENAMES[2],
            lambda out: _generate_dosificacion_hidrica(dosificacion_csv, out),
        ),
        (
            CHART_FILENAMES[3],
            lambda out: _generate_rendimiento_ia(perfilador_csv, out),
        ),
        (
            CHART_FILENAMES[4],
            lambda out: _generate_consumo_ina219(perfilador_csv, telemetria_csv, out),
        ),
    ]

    results: List[Dict[str, Any]] = []
    for filename, builder in specs:
        out_path = resolved_charts / filename
        has_data, rows_count = builder(out_path)
        results.append(
            {
                "name": filename,
                "path": str(out_path),
                "has_data": has_data,
                "rows": rows_count,
            }
        )

    return {
        "ok": True,
        "exports_dir": str(resolved_exports),
        "charts_dir": str(resolved_charts),
        "charts": results,
    }
