"""Plot the full KKBox five-model and threshold benchmark reports."""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter


LABELS = {
    "logistic_regression": "Logistic Regression",
    "xgboost": "XGBoost",
    "lightgbm": "LightGBM",
    "catboost": "CatBoost",
    "tabm_mini": "TabM-mini",
}


def save_figure(fig, directory, name):
    fig.savefig(directory / f"{name}.svg")
    fig.savefig(directory / f"{name}.png", dpi=300)
    plt.close(fig)


def load(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    if report["mode"] != "full" or report["test_rows"] != 970_960:
        raise ValueError(f"Expected full benchmark: {path}")
    return report["models"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("five_models", type=Path)
    parser.add_argument("thresholds", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--importance", type=Path)
    args = parser.parse_args()
    models, thresholds = load(args.five_models), load(args.thresholds)
    if set(models) != set(LABELS) or set(thresholds) != {"xgboost", "lightgbm"}:
        parser.error("Expected five models and an XGBoost/LightGBM threshold comparison")
    args.out.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.family": "DejaVu Sans", "svg.fonttype": "none", "font.size": 11})
    blue, teal = "#365B90", "#00836F"

    names = sorted(models, key=lambda name: models[name]["test"]["recall_70"]["pr_auc"])
    ap = [models[name]["test"]["recall_70"]["pr_auc"] for name in names]
    fig, ax = plt.subplots(figsize=(8.5, 4.5), layout="constrained")
    bars = ax.barh([LABELS[name] for name in names], ap,
                   color=[teal if name == names[-1] else blue for name in names], height=.59)
    ax.bar_label(bars, labels=[f"{value:.4f}" for value in ap], padding=5)
    ax.set(xlim=(0, .65), xlabel="PR-AUC", title="So sánh năm mô hình trên tập test tháng 3")
    ax.set_axisbelow(True)
    ax.grid(axis="x", alpha=.22)
    ax.spines[["top", "right", "left"]].set_visible(False)
    save_figure(fig, args.out, "kkbox_five_models_test_pr_auc")

    fig, ax = plt.subplots(figsize=(8.5, 5), layout="constrained")
    for name, color in (("xgboost", blue), ("lightgbm", teal)):
        m = thresholds[name]["test"]
        targets = (70, 75, 80)
        points = [m[f"recall_{target}"] for target in targets]
        x = [point["recall"] for point in points]
        y = [point["precision"] for point in points]
        ax.plot(x, y, marker="o", linewidth=2, label=LABELS[name], color=color)
        for target, recall, precision in zip(targets, x, y):
            ax.annotate(f"val {target}%", (recall, precision), xytext=(5, 6),
                        textcoords="offset points", fontsize=9, color=color)
    ax.axvline(.70, linestyle="--", linewidth=1, color="#777777", label="Mục tiêu recall test 70%")
    ax.xaxis.set_major_formatter(PercentFormatter(1))
    ax.yaxis.set_major_formatter(PercentFormatter(1))
    ax.set(xlim=(.60, .83), ylim=(.15, .51),
           title="Tăng recall làm giảm precision trên tháng 3",
           xlabel="Recall trên test tháng 3", ylabel="Precision trên test tháng 3")
    ax.grid(alpha=.22)
    ax.legend(loc="upper right", frameon=False)
    ax.spines[["top", "right"]].set_visible(False)
    save_figure(fig, args.out, "kkbox_threshold_tradeoff")

    if args.importance:
        importance = json.loads(args.importance.read_text(encoding="utf-8"))
        if importance["analysis"] != "champion_permutation_importance":
            parser.error("Expected champion permutation importance report")
        rows = list(reversed(importance["features"]))
        fig, ax = plt.subplots(figsize=(8.5, 6), layout="constrained")
        ax.barh([row["feature"] for row in rows], [row["mean_ap_drop"] for row in rows],
                xerr=[row["std_ap_drop"] for row in rows], color=blue, capsize=2)
        ax.axvline(0, color="#777777", linewidth=.8)
        ax.set(title=f'Đặc trưng quan trọng với XGBoost v{importance["model_version"]}',
               xlabel="Mức giảm PR-AUC sau khi xáo trộn đặc trưng (trung bình +/- độ lệch chuẩn)")
        ax.grid(axis="x", alpha=.22)
        ax.set_axisbelow(True)
        ax.spines[["top", "right"]].set_visible(False)
        save_figure(fig, args.out, "kkbox_champion_permutation_importance")


if __name__ == "__main__":
    main()
