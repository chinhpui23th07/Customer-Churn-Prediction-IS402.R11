"""Slide figures for the simulated new-period demo, drawn only from its saved evidence JSON."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

SURFACE, INK, MUTED, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
FLAGGED, CALM = "#2a78d6", "#c3c2b7"  # reference palette: series-1 blue, neutral gray
OLD, NEW = "#c3c2b7", "#2a78d6"


def style(ax):
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=MUTED, length=0)


def drift_figure(monitor: dict, path: Path, slide: bool = False) -> None:
    features = monitor["drift"]["features"]
    rows = sorted(features.items(), key=lambda item: item[1]["psi"])
    fig, ax = plt.subplots(figsize=(10, 5.6), dpi=200, facecolor=SURFACE)
    style(ax)
    names = [name for name, _ in rows]
    values = [max(detail["psi"], 1e-4) for _, detail in rows]
    colors = [FLAGGED if detail["drift_flag"] else CALM for _, detail in rows]
    ax.barh(names, values, color=colors, height=0.62, edgecolor=SURFACE, linewidth=2)
    ax.set_xscale("log")
    ax.axvline(0.2, color=INK, linestyle=(0, (4, 3)), linewidth=1.2)
    ax.text(0.21, len(rows) - 0.4, "ngưỡng PSI 0,2", color=INK, fontsize=9, va="bottom")
    for index, value in enumerate(values):
        ax.text(value * 1.12, index, f"{value:.3g}".replace(".", ","), va="center", fontsize=8.5, color=MUTED,
                bbox={"facecolor": SURFACE, "edgecolor": "none", "pad": 1.5}, zorder=3)
    ax.grid(axis="x", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.tick_params(axis="y", colors=INK, labelsize=9.5)
    ax.set_xlabel("PSI so với kỳ mốc 2017-02 (thang log)", color=MUTED)
    flagged = monitor["drift"]["flagged_features"]
    if not slide:
        fig.suptitle(f"Tháng 4 giả lập: {len(flagged)}/12 đặc trưng bị drift, monitor thoát mã 1 (báo động)",
                     x=0.02, ha="left", color=INK, fontsize=13, fontweight="bold")
    ax.set_title(f"{monitor['drift']['samples']} lượt tra cứu trong log phục vụ · xanh = bị cờ drift, xám = ổn định",
                 loc="left", color=MUTED, fontsize=9.5)
    if not slide:
        fig.text(0.02, 0.01, "Dữ liệu: snapshot tháng 3 thật (mẫu 1/1000) + hành vi giả lập. Chứng minh cơ chế, không phải chất lượng model.",
                 color=MUTED, fontsize=8)
    fig.tight_layout(rect=(0, 0 if slide else 0.03, 1, 1))
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def gate_figure(summary: dict, path: Path, slide: bool = False) -> None:
    promotion = summary["round2"]["promotion"]
    labels = [f"Champion v{promotion['previous_champion_version']}\n(train 2017-02)",
              f"Ứng viên v{promotion['candidate_version']}\n(train 2017-04-sim)"]
    values = [promotion["previous_champion_validation_pr_auc"], promotion["candidate_validation_pr_auc"]]
    fig, ax = plt.subplots(figsize=(8, 5.2), dpi=200, facecolor=SURFACE)
    style(ax)
    ax.bar(labels, values, color=[OLD, NEW], width=0.5, edgecolor=SURFACE, linewidth=2)
    for index, value in enumerate(values):
        ax.text(index, value + 0.015, f"{value:.3f}".replace(".", ","), ha="center", color=INK, fontsize=12,
                fontweight="bold")
    ax.set_ylim(0, 1)
    ax.grid(axis="y", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.tick_params(axis="x", colors=INK, labelsize=10.5)
    ax.set_ylabel("PR-AUC trên validation 2017-04-sim", color=MUTED)
    decision = "THAY champion" if promotion["decision"] == "promoted" else "GIỮ champion"
    if not slide:
        fig.suptitle(f"Gate: ứng viên ≥ champion → {decision}, alias chuyển sang v{summary['champion_alias']}",
                     x=0.02, ha="left", color=INK, fontsize=13, fontweight="bold")
    ax.set_title("Cùng một tập validation (chia hash), cả hai model đều chưa thấy khi train", loc="left",
                 color=MUTED, fontsize=9.5)
    tags = " · ".join(f"v{item['version']}: {item['promotion_reason']}" for item in summary["registry"])
    if not slide:
        fig.text(0.02, 0.01, f"Tag trong MLflow: {tags}. Nhãn tháng 4/5 là giả lập.", color=MUTED, fontsize=8)
    fig.tight_layout(rect=(0, 0 if slide else 0.03, 1, 1))
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def monitor_card(monitor: dict, summary: dict, path: Path) -> None:
    """The monitor's own report fields, typeset as a terminal card (values copied, not retyped)."""
    lines = [
        "$ python -m src.kkbox.monitor --log api_events.jsonl ...",
        f'  "requests": {monitor["requests"]},  "error_rate": {monitor["error_rate"]},'
        f'  "latency_p95_ms": {monitor["latency_p95_ms"]}',
        f'  "reference_period": "{monitor["reference_period"]}"',
        f'  "retrain_recommended": {str(monitor["retrain_recommended"]).lower()}',
        f'  "alerts": {json.dumps(monitor["alerts"], ensure_ascii=False)}',
        f"exit code: {summary['monitor']['exit_code']}",
    ]
    fig = plt.figure(figsize=(12, 3.0), dpi=200, facecolor="#1a1a19")
    for index, line in enumerate(lines):
        color = "#e66767" if index in (4, 5) else "#f0efec"
        fig.text(0.02, 0.86 - index * 0.15, line, family="monospace", fontsize=10, color=color)
    # Vietnamese note in a proportional font: monospace misplaces the stacked diacritics.
    fig.text(0.13, 0.86 - 5 * 0.15, "→ job GitHub Actions thất bại, GitHub gửi email cho người phụ trách",
             fontsize=10.5, color="#e66767")
    fig.savefig(path, facecolor="#1a1a19")
    plt.close(fig)


def monitor_card_slide(monitor: dict, summary: dict, path: Path) -> None:
    """Narrow terminal card for a slide column; alert features one per line so they stay legible."""
    flagged = monitor["drift"]["flagged_features"] if monitor["drift"] else []
    lines = [("$ python -m src.kkbox.monitor", "#f0efec"),
             (f"requests {monitor['requests']} · 5xx {monitor['error_rate']} · p95 {monitor['latency_p95_ms']} ms", "#f0efec"),
             (f"reference_period: {monitor['reference_period']}", "#f0efec"),
             (f"retrain_recommended: {str(monitor['retrain_recommended']).lower()}", "#f0efec"),
             (f"ALERT drift on {len(flagged)} features:", "#e66767")]
    lines += [(f"  • {name}", "#e66767") for name in flagged]
    lines += [(f"exit code: {summary['monitor']['exit_code']}", "#e66767")]
    fig = plt.figure(figsize=(7.67, 5.2), dpi=200, facecolor="#1a1a19")
    step = 0.84 / (len(lines) + 1)
    for index, (line, color) in enumerate(lines):
        fig.text(0.05, 0.92 - index * step, line, family="monospace", fontsize=12.5, color=color)
    fig.text(0.05, 0.92 - len(lines) * step, "→ job thất bại, GitHub gửi email", fontsize=13, color="#e66767")
    fig.savefig(path, facecolor="#1a1a19")
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, default=Path("docs/evidence/simulated_new_period/2026-11-28"))
    args = parser.parse_args()
    monitor = json.loads((args.evidence / "monitor_report.json").read_text(encoding="utf-8"))
    summary = json.loads((args.evidence / "summary.json").read_text(encoding="utf-8"))
    out = args.evidence / "figures"
    out.mkdir(exist_ok=True)
    drift_figure(monitor, out / "01_drift_psi_by_feature.png")
    monitor_card(monitor, summary, out / "02_monitor_alert.png")
    gate_figure(summary, out / "03_gate_champion_vs_candidate.png")
    # Slide variants: the slide carries the headline and the simulation caption itself.
    drift_figure(monitor, out / "slide_01_drift.png", slide=True)
    gate_figure(summary, out / "slide_03_gate.png", slide=True)
    monitor_card_slide(monitor, summary, out / "slide_02_monitor.png")
    print(f"wrote figures to {out}")


if __name__ == "__main__":
    main()
