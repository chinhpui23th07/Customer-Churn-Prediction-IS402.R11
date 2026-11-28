"""Compare five KKBox classifiers on existing Parquet snapshots."""

import argparse
import hashlib
import json
import time
from importlib.metadata import version
from pathlib import Path

import duckdb
import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, precision_recall_curve
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from src.kkbox.contract import FEATURE_COLUMNS
from src.kkbox.train import feature_matrix, f1_threshold, load_period, metrics

MODEL_PACKAGES = {
    "xgboost": ("xgboost",),
    "lightgbm": ("lightgbm",),
    "catboost": ("catboost",),
    "tabm_mini": ("torch", "tabm"),
}


def selected_package_versions(selected_models) -> dict[str, str]:
    packages = ["numpy", "scikit-learn"]
    for name in selected_models:
        for pkg in MODEL_PACKAGES.get(name, ()):
            if pkg not in packages:
                packages.append(pkg)
    return {pkg: version(pkg) for pkg in packages}


def target_threshold(y, probabilities, target_recall):
    precision, recall, thresholds = precision_recall_curve(y, probabilities)
    eligible = np.flatnonzero(recall[:-1] >= target_recall)
    # On equal precision, prefer the higher threshold.
    best = max(eligible, key=lambda i: (precision[i], thresholds[i]))
    return float(thresholds[best])


def tree_and_linear_models(threads, selected=None):
    wanted = set(selected) if selected is not None else {
        "logistic_regression", "xgboost", "lightgbm", "catboost"
    }
    models = {}
    if "logistic_regression" in wanted:
        models["logistic_regression"] = make_pipeline(
            SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
            StandardScaler(),
            LogisticRegression(max_iter=500, class_weight="balanced"),
        )
    if "xgboost" in wanted:
        from xgboost import XGBClassifier

        models["xgboost"] = XGBClassifier(
            n_estimators=180, max_depth=4, learning_rate=0.06, subsample=0.8,
            colsample_bytree=0.8, tree_method="hist", n_jobs=threads,
            random_state=42, eval_metric="logloss",
        )
    if "lightgbm" in wanted:
        from lightgbm import LGBMClassifier

        models["lightgbm"] = LGBMClassifier(
            n_estimators=240, num_leaves=31, learning_rate=0.05,
            n_jobs=threads, random_state=42, verbosity=-1,
        )
    if "catboost" in wanted:
        from catboost import CatBoostClassifier

        models["catboost"] = CatBoostClassifier(
            iterations=300, depth=6, learning_rate=0.05,
            thread_count=threads, random_seed=42, verbose=False,
            allow_writing_files=False,
        )
    return models


class TabMClassifier:
    def __init__(self, device, epochs):
        import torch

        self.device = torch.device(device)
        self.epochs = epochs
        self.preprocess = make_pipeline(
            SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
            StandardScaler(),
        )

    def fit(self, x, y, x_val, y_val):
        import torch
        from tabm import TabM

        generator = torch.Generator().manual_seed(42)
        torch.manual_seed(42)
        x_tensor = torch.from_numpy(self.preprocess.fit_transform(x)).float()
        y_tensor = torch.from_numpy(y).float()
        loader = torch.utils.data.DataLoader(
            torch.utils.data.TensorDataset(x_tensor, y_tensor),
            batch_size=256 if len(y) < 10_000 else 2048, shuffle=True, generator=generator,
        )
        self.model = TabM.make(n_num_features=x_tensor.shape[1], d_out=1,
                               arch_type="tabm-mini", n_blocks=2, d_block=96, k=16).to(self.device)
        optimizer = torch.optim.AdamW(self.model.parameters(), lr=0.002, weight_decay=0.0003)
        best_score = -1.0
        stale = 0
        for epoch in range(1, self.epochs + 1):
            self.model.train()
            for xb, yb in loader:
                optimizer.zero_grad()
                logits = self.model(xb.to(self.device)).squeeze(-1)
                labels = yb.to(self.device)[:, None].expand_as(logits)
                loss = torch.nn.functional.binary_cross_entropy_with_logits(logits, labels)
                loss.backward()
                optimizer.step()
            score = average_precision_score(y_val, self.predict_score(x_val))
            if score > best_score:
                best_score, stale = score, 0
                best_state = {name: value.detach().cpu().clone()
                              for name, value in self.model.state_dict().items()}
                self.best_epoch = epoch
            else:
                stale += 1
                if stale == 5:
                    break
        self.model.load_state_dict(best_state)

    def predict_score(self, x):
        import torch

        self.model.eval()
        with torch.inference_mode():
            inputs = torch.from_numpy(self.preprocess.transform(x)).float()
            return torch.cat([
                self.model(batch.to(self.device)).sigmoid().mean(dim=1).flatten().cpu()
                for batch in inputs.split(4096)
            ]).numpy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["pilot", "full"], required=True)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--tabm-device", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--tabm-epochs", type=int, default=30)
    model_names = ("logistic_regression", "xgboost", "lightgbm", "catboost", "tabm_mini")
    parser.add_argument("--models", nargs="+", choices=model_names, default=model_names)
    parser.add_argument("--recall-targets", nargs="+", type=int, default=[70],
                        metavar="PERCENT", help="Minimum recall targets on validation")
    parser.add_argument("--compare-test-at-70", action="store_true",
                        help="Include a descriptive test-set comparison at >=70%% recall")
    args = parser.parse_args()
    if min(args.threads, args.tabm_epochs) < 1:
        parser.error("Threads and epochs must be positive")
    if args.report.exists():
        parser.error("Use a new report path to preserve existing results")
    if any(not 1 <= target <= 100 for target in args.recall_targets):
        parser.error("Recall targets must be between 1 and 100")
    recall_targets = sorted(set(args.recall_targets))

    if "tabm_mini" in args.models:
        import torch

        torch.set_num_threads(args.threads)
    pattern = (args.features / "**" / "*.parquet").as_posix()
    with duckdb.connect() as connection:
        connection.execute("SET memory_limit='3GB'")
        feb = load_period(connection, pattern, "2017-02")
        mar = load_period(connection, pattern, "2017-03")
    full_counts = (len(feb), len(mar)) == (992_931, 970_960)
    if (args.mode == "full") != full_counts:
        parser.error("Selected mode does not match KKBox full cohort counts")
    validation = np.array([
        int.from_bytes(hashlib.blake2b(str(key).encode(), digest_size=8).digest(), "big") % 5 == 0
        for key in feb["subscriber_key"]
    ])
    x_train, x_val, x_test = map(feature_matrix, (feb.loc[~validation], feb.loc[validation], mar))
    y_train, y_val, y_test = (frame["is_churn"].to_numpy(dtype=np.int8)
                             for frame in (feb.loc[~validation], feb.loc[validation], mar))
    if any(len(np.unique(y)) != 2 for y in (y_train, y_val, y_test)):
        parser.error("Every split needs both churn classes")
    report = {
        "mode": args.mode, "features": FEATURE_COLUMNS,
        "train_rows": len(y_train), "validation_rows": len(y_val), "test_rows": len(y_test),
        "split": "2017-02 BLAKE2b subscriber split; 2017-03 time holdout",
        "target_validation_recalls": [target / 100 for target in recall_targets],
        "threads": args.threads,
        "tabm_device": args.tabm_device, "tabm_max_epochs": args.tabm_epochs,
        "versions": selected_package_versions(args.models),
        "models": {},
    }
    estimators = tree_and_linear_models(args.threads, selected=args.models)
    if "tabm_mini" in args.models:
        estimators["tabm_mini"] = TabMClassifier(args.tabm_device, args.tabm_epochs)
    scored = {}
    for name, model in estimators.items():
        if name not in args.models:
            continue
        started = time.perf_counter()
        if isinstance(model, TabMClassifier):
            model.fit(x_train, y_train, x_val, y_val)
            predict = model.predict_score
        else:
            model.fit(x_train, y_train)
            predict = lambda x, estimator=model: estimator.predict_proba(x)[:, 1]
        train_seconds = time.perf_counter() - started
        scored[name] = predict
        p_val = predict(x_val)
        entry = {"fit_seconds": round(train_seconds, 3), "validation": {}}
        if isinstance(model, TabMClassifier):
            entry["best_epoch"] = model.best_epoch
        policies = {"max_f1": f1_threshold(y_val, p_val)}
        policies.update({f"recall_{target}": target_threshold(y_val, p_val, target / 100)
                         for target in recall_targets})
        for policy, threshold in policies.items():
            entry["validation"][policy] = {"threshold": threshold, **metrics(y_val, p_val, threshold)}
        report["models"][name] = entry
        print(f"{name} validation AP={entry['validation']['max_f1']['pr_auc']:.4f}", flush=True)

    # Fix validation-based selection and all policies before scoring March.
    report["best_validation_ap"] = max(report["models"], key=lambda name:
                                      report["models"][name]["validation"]["max_f1"]["pr_auc"])
    report["best_validation_precision_by_target"] = {
        str(target): max(
            report["models"],
            key=lambda name: report["models"][name]["validation"][f"recall_{target}"]["precision"],
        )
        for target in recall_targets
    }
    if len(recall_targets) == 1:
        target = recall_targets[0]
        report["target_validation_recall"] = target / 100
        report["best_validation_precision_at_target"] = report["best_validation_precision_by_target"][str(target)]
    for name, entry in report["models"].items():
        p_test = scored[name](x_test)
        entry["test"] = {policy: metrics(y_test, p_test, result["threshold"])
                         for policy, result in entry["validation"].items()}
        if args.compare_test_at_70:
            diagnostic_threshold = target_threshold(y_test, p_test, 0.70)
            entry["test_diagnostic_at_recall_70"] = metrics(y_test, p_test, diagnostic_threshold)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    print(args.report)


if __name__ == "__main__":
    main()
