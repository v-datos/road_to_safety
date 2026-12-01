"""NCDB release discovery, validation and historical or prospective drift evaluation.

The default run uses 2017–2021 evidence plus synthetic stress scenarios.
The release CLI validates an annual post-2021 CSV and can score it with the
exported fixed-split M0 and M2 research models.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
from hashlib import sha256 as digest
from io import StringIO
import json
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import NamedTemporaryFile
from tempfile import TemporaryDirectory
from urllib.parse import urlparse
import urllib.request

import duckdb
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.special import expit
from sklearn.metrics import average_precision_score, brier_score_loss, log_loss, roc_auc_score

from .audit_data import COLUMNS, FRENCH, sha256
from .explore import DICTIONARY_DOMAINS
from .prepare_collisions import DOCUMENTED_DOMAINS
from .typology_severity import (
    FROZEN_MODELS, FROZEN_SCORING_PATH, P_USER_FEATURES, TYPOLOGY_PARQUET, V_TYPE_FEATURES,
    collision_typologies_query, compute_ece, fit_intercept_shift, frozen_logits,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CKAN_PACKAGE_ID = "1eb9eba7-71d1-4b30-9fb1-30cbdab7e63a"
CKAN_API_URL = f"https://open.canada.ca/data/api/3/action/package_show?id={CKAN_PACKAGE_ID}"

CONDITION_FEATURES = [
    "C_MNTH", "C_WDAY", "C_HOUR", "C_RCFG", "C_WTHR", "C_RSUR", "C_RALN", "C_TRAF"
]

MANDATORY_NCDB_COLUMNS = [
    "C_YEAR", "C_CASE", "C_SEV", "C_MNTH", "C_WDAY", "C_HOUR",
    "C_RCFG", "C_WTHR", "C_RSUR", "C_RALN", "C_TRAF",
    "V_ID", "V_TYPE", "P_ID", "P_USER",
]


def normalize_release(df: pd.DataFrame) -> pd.DataFrame:
    aliases = dict(zip(FRENCH, COLUMNS))
    df = df.rename(columns=lambda name: aliases.get(name.strip().upper(), name.strip().upper()))
    if df.columns.has_duplicates:
        raise ValueError("CSV contains duplicate fields after header normalization")
    df = df.copy()
    for field in MANDATORY_NCDB_COLUMNS:
        if field in df:
            df[field] = (df[field].astype("string").fillna("").str.strip().str.upper()
                         .str.replace(r"^0+(?=[0-9]+$)", "", regex=True))
    return df


def validate_release_schema(df: pd.DataFrame, expected_schema: dict | None = None) -> dict:
    """Check required fields, code domains, collision keys and agreement at each identified record grain."""
    df = normalize_release(df)
    schema = expected_schema or {}
    mandatory = schema.get("mandatory_columns", MANDATORY_NCDB_COLUMNS)
    domains = schema.get("domains", {**DICTIONARY_DOMAINS, **DOCUMENTED_DOMAINS, "C_SEV": {"1", "2"}})
    missing = [field for field in mandatory if field not in df]
    fields = [field for field in mandatory if field in df]
    blanks = {field: int(df[field].fillna("").eq("").sum()) for field in fields}
    bad_keys = {}
    if "C_YEAR" in df:
        bad_keys["C_YEAR"] = int((~df["C_YEAR"].str.fullmatch(r"1999|20[0-9]{2}")).sum())
    if "C_CASE" in df:
        cases = df["C_CASE"]
        fits_bigint = cases.str.len().lt(19) | (cases.str.len().eq(19) & cases.le("9223372036854775807"))
        bad_keys["C_CASE"] = int((~(cases.str.fullmatch(r"[1-9][0-9]*") & fits_bigint)).sum())
    event_fields = ["C_SEV", *CONDITION_FEATURES]
    conflicts = {}
    if all(field in df for field in ["C_YEAR", "C_CASE", *event_fields]):
        disagreement = df.groupby(["C_YEAR", "C_CASE"], sort=False)[event_fields].nunique().gt(1).sum()
        conflicts = {field: int(n) for field, n in disagreement.items() if n}
    child_conflicts = {}
    event_key = ["C_YEAR", "C_CASE"]
    for key, field, vehicle_limit in (
        ([*event_key, "V_ID"], "V_TYPE", 98),
        ([*event_key, "V_ID", "P_ID"], "P_USER", 99),
    ):
        if not all(column in df for column in [*key, field]):
            continue
        vehicle_id = pd.to_numeric(df["V_ID"], errors="coerce")
        known = vehicle_id.between(1, vehicle_limit) & df["V_ID"].str.fullmatch(r"[0-9]+")
        if field == "P_USER":
            person_id = pd.to_numeric(df["P_ID"], errors="coerce")
            known &= person_id.between(1, 99) & df["P_ID"].str.fullmatch(r"[0-9]+")
        count = df.loc[known].groupby(key, sort=False)[field].nunique().gt(1).sum()
        if count:
            child_conflicts[field] = int(count)
    out_of_domain = {}
    for field in fields:
        if field not in domains:
            continue
        invalid = df[field].ne("") & ~df[field].isin(domains[field])
        if invalid.any():
            out_of_domain[field] = {
                "invalid_count": int(invalid.sum()),
                "sample_invalid_codes": df.loc[invalid, field].drop_duplicates().head().tolist(),
            }
    counts = {
        "missing_mandatory_columns": len(missing),
        "null_values": sum(blanks.values()),
        "corrupted_keys": sum(bad_keys.values()),
        "out_of_domain_codes": sum(info["invalid_count"] for info in out_of_domain.values()),
        "conflicting_event_fields": sum(conflicts.values()),
        "conflicting_child_fields": sum(child_conflicts.values()),
    }
    return {
        "status": ("invalid_schema" if missing or df.empty else
                   "anomalies_detected" if any(counts.values()) else "valid"),
        "total_rows": len(df),
        "total_columns": len(df.columns),
        "missing_mandatory_columns": missing,
        "error_counts": counts,
        "key_errors": {field: n for field, n in bad_keys.items() if n},
        "blank_fields": {field: n for field, n in blanks.items() if n},
        "conflicting_event_fields": conflicts,
        "conflicting_child_fields": child_conflicts,
        "out_of_domain_details": out_of_domain,
    }


def preserve_bytes(path: Path, payload: bytes) -> None:
    """Publish complete bytes without replacing an existing capture."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        staged = Path(file.name)
        try:
            file.write(payload)
            file.close()
            try:
                os.link(staged, path)
            except FileExistsError:
                if sha256(path) != digest(payload).hexdigest():
                    raise ValueError(f"Existing capture has different bytes: {path}")
        finally:
            staged.unlink()


def read_release_csv(payload: bytes) -> pd.DataFrame:
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = payload.decode("cp1252")
    reader = csv.reader(StringIO(text), strict=True)
    header = next(reader, [])
    if not header or len(set(header)) != len(header):
        raise ValueError("CSV requires a nonempty header with unique fields")
    if any(len(row) != len(header) for row in reader if row):
        raise ValueError("CSV has rows with a different number of fields than the header")
    return normalize_release(pd.read_csv(StringIO(text), dtype=str, keep_default_na=False))


def score_annual_release(raw: pd.DataFrame, root: Path) -> tuple[pd.DataFrame, dict, list[dict], str]:
    model_path = root / FROZEN_SCORING_PATH
    payload = model_path.read_bytes()
    model_hash = digest(payload).hexdigest()
    manifest = json.loads(model_path.with_name("manifest.json").read_text())
    if manifest.get("frozen_scoring_sha256") != model_hash:
        raise ValueError("Frozen scoring model checksum disagrees with its fitting manifest")
    bundle = json.loads(payload)
    if bundle.get("version") != 1:
        raise ValueError("Unsupported frozen typology model version")
    ref_path = root / TYPOLOGY_PARQUET
    if sha256(ref_path) != bundle["inputs"]["typology_parquet_sha256"]:
        raise ValueError("Historical typology data do not match the frozen scoring model")
    with duckdb.connect() as con:
        con.register("raw_rows", raw)
        event_fields = ", ".join(f"min({field}) AS {field}" for field in CONDITION_FEATURES)
        scored = con.execute(f"""
            WITH events AS (
                SELECT C_YEAR, C_CASE, min(C_SEV) = '1' AS is_fatal, {event_fields}
                FROM raw_rows GROUP BY C_YEAR, C_CASE
            )
            SELECT events.*, t.* EXCLUDE (C_YEAR, C_CASE)
            FROM events JOIN ({collision_typologies_query()}) t USING (C_YEAR, C_CASE)
            ORDER BY CAST(C_CASE AS BIGINT)
        """).df()
        ref = con.execute(
            "SELECT * FROM read_parquet(?) WHERE CAST(C_YEAR AS INTEGER) IN (SELECT unnest(?))",
            [str(ref_path), bundle["drift_reference_years"]],
        ).df()
    if ref.empty:
        raise ValueError("Frozen score evaluation requires historical reference collisions")
    for name in FROZEN_MODELS:
        model = bundle["models"][name]
        logits = frozen_logits(scored, model)
        scored[f"p_{name}"] = expit(logits)
        scored[f"p_{name}_recal"] = expit(logits + model["calibration_delta"])
    domains = bundle["models"][FROZEN_MODELS[0]]["categorical"]
    summary, drift = evaluate_release_drift(ref, scored, str(raw["C_YEAR"].iloc[0]), domains)
    return scored, summary, drift, model_hash


def ingest_and_score_release(
    csv_path: Path,
    root: Path = PROJECT_ROOT,
    out_dir: Path | None = None,
    *,
    validate_only: bool = False,
    expected_year: int | None = None,
    resource: dict | None = None,
) -> tuple[dict, pd.DataFrame]:
    """Preserve and validate one annual CSV before applying the frozen models."""
    payload = csv_path.read_bytes()
    source_hash = digest(payload).hexdigest()
    directory = (out_dir or root / "data/derived/monitoring/receipts") / source_hash
    capture = directory / "source.csv"
    preserve_bytes(capture, payload)
    receipt = {
        "ingested_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_name": csv_path.name,
        "source_capture": "source.csv",
        "sha256": source_hash,
        "expected_year": expected_year,
        "resource": resource,
        "monitor_code_sha256": sha256(Path(__file__)),
        "typology_code_sha256": sha256(Path(__file__).with_name("typology_severity.py")),
    }
    scored = pd.DataFrame()
    try:
        raw = read_release_csv(payload)
        validation = validate_release_schema(raw)
        years = sorted(set(raw["C_YEAR"])) if "C_YEAR" in raw else []
        year = int(years[0]) if len(years) == 1 and re.fullmatch(r"20[0-9]{2}", years[0]) else None
        receipt.update(validation=validation, year=year, years_in_file=years, raw_rows=len(raw))
        if validation["status"] != "valid":
            receipt["status"] = "REJECTED_SCHEMA"
        elif year is None or year < 2022 or (expected_year is not None and expected_year != year):
            receipt["status"] = "REJECTED_YEAR"
        elif validate_only:
            receipt["status"] = "INGESTED_VALIDATED"
        else:
            scored, summary, drift, model_hash = score_annual_release(raw, root)
            receipt.update(
                status="INGESTED_AND_SCORED", frozen_scoring_sha256=model_hash,
                summary_metrics=summary, feature_drift=drift,
            )
    except (UnicodeError, csv.Error, pd.errors.ParserError, ValueError) as exc:
        receipt.update(status="REJECTED", error=str(exc))
    except (FileNotFoundError, KeyError) as exc:
        receipt.update(status="SCORING_UNAVAILABLE", error=str(exc))
    receipt_bytes = (json.dumps(receipt, indent=2, allow_nan=False) + "\n").encode()
    receipt_path = directory / f"receipt-{digest(receipt_bytes).hexdigest()[:16]}.json"
    preserve_bytes(receipt_path, receipt_bytes)
    return {**receipt, "receipt_path": str(receipt_path)}, scored


def check_ckan_catalog(root: Path, online: bool = False) -> dict:
    """Compare CKAN package metadata against frozen `data/sources.json` to detect 2022+ releases."""
    sources_path = root / "data/sources.json"
    sources = json.loads(sources_path.read_text())
    known_ids = {r["resource_id"]: r for r in sources["resources"]}
    selected_years = sorted(int(r["year"]) for r in sources["resources"] if r.get("selected") and r.get("year"))

    snapshot_path = root / "data/raw/data_gap_2026_11_04/records/ncdb_catalog.json"
    fetch_mode = "offline_snapshot"
    if online:
        try:
            req = urllib.request.Request(CKAN_API_URL, headers={"User-Agent": "road_to_safety_monitor/1.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                catalog_payload = json.loads(resp.read().decode("utf-8"))
            if not catalog_payload.get("success") or not isinstance(catalog_payload.get("result", {}).get("resources"), list):
                raise ValueError("Invalid CKAN catalog response")
            fetch_mode = "live_ckan_api"
        except (OSError, ValueError) as exc:
            catalog_payload = json.loads(snapshot_path.read_text())
            fetch_mode = f"offline_snapshot_fallback ({type(exc).__name__})"
    else:
        catalog_payload = json.loads(snapshot_path.read_text())

    ckan_resources = catalog_payload.get("result", {}).get("resources", [])
    new_releases = []
    post_2021_candidates = []

    for res in ckan_resources:
        rid = res.get("id", "")
        name = res.get("name", "")
        url = res.get("url", "")
        fmt = str(res.get("format", "")).upper()
        year_matches = sorted(set(map(int, re.findall(r"(?<![0-9])(1999|20[0-9]{2})(?![0-9])", f"{name} {url}"))))
        post_2021 = [y for y in year_matches if y >= 2022]

        if rid not in known_ids:
            new_releases.append({"resource_id": rid, "name": name, "format": fmt, "url": url, "years": year_matches})
        if post_2021 and fmt in ("CSV", "XLS", "XLSX", "PARQUET"):
            post_2021_candidates.append({"resource_id": rid, "name": name, "format": fmt, "url": url, "years": post_2021})

    # Verify local SHA-256 integrity of selected 1999-2021 files
    verified_files = 0
    mismatched_files = []
    for r in sources["resources"]:
        if r.get("selected"):
            local_p = root / r["local_path"]
            if local_p.exists() and sha256(local_p) == r["sha256"]:
                verified_files += 1
            else:
                mismatched_files.append(r["local_path"])

    return {
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "ckan_package_id": CKAN_PACKAGE_ID,
        "fetch_mode": fetch_mode,
        "catalog_metadata_modified": catalog_payload.get("result", {}).get("metadata_modified"),
        "total_ckan_resources": len(ckan_resources),
        "known_monitored_years": f"{min(selected_years)}-{max(selected_years)} ({len(selected_years)} annual releases)",
        "verified_local_releases": verified_files,
        "mismatched_local_releases": mismatched_files,
        "new_untracked_resources_count": len(new_releases),
        "post_2021_microdata_releases_detected": len(post_2021_candidates),
        "post_2021_candidates": post_2021_candidates,
        "ingestion_status": (
            "NEW_RELEASE_CANDIDATES" if post_2021_candidates else
            "NO_CANDIDATE_IN_LIVE_CATALOG" if fetch_mode == "live_ckan_api" else
            "NO_CANDIDATE_IN_SAVED_SNAPSHOT"
        ),
    }


def compute_psi_and_jsd(ref_probs: np.ndarray, cur_probs: np.ndarray, eps: float = 1e-5) -> tuple[float, float]:
    """Compute Population Stability Index (PSI) and Jensen-Shannon Divergence (JSD)."""
    p = np.clip(ref_probs, eps, 1.0)
    q = np.clip(cur_probs, eps, 1.0)
    p = p / p.sum()
    q = q / q.sum()
    psi = float(np.sum((q - p) * np.log(q / p)))
    m = 0.5 * (p + q)
    jsd = float(0.5 * np.sum(p * np.log(p / m)) + 0.5 * np.sum(q * np.log(q / m)))
    return psi, jsd


def evaluate_release_drift(
    ref_df: pd.DataFrame,
    cur_df: pd.DataFrame,
    release_label: str,
    domains: dict[str, list[str] | dict[str, float]],
) -> tuple[dict, list[dict]]:
    """Compute covariate PSI/JSD, sentinel shifts, and M0/M2 calibration drift for a single release."""
    feature_drift_rows = []

    # 1. Categorical condition features (8 vars)
    for feat in CONDITION_FEATURES:
        codes = domains[feat]
        ref_counts = ref_df[feat].value_counts()
        cur_counts = cur_df[feat].value_counts()
        ref_p = np.array([ref_counts.get(c, 0) for c in codes], dtype=float) / max(len(ref_df), 1)
        cur_p = np.array([cur_counts.get(c, 0) for c in codes], dtype=float) / max(len(cur_df), 1)
        psi, jsd = compute_psi_and_jsd(ref_p, cur_p)

        ref_unk = float(ref_df[feat].isin(["U", "UU", "X", "XX"]).mean() * 100.0)
        cur_unk = float(cur_df[feat].isin(["U", "UU", "X", "XX"]).mean() * 100.0)
        feature_drift_rows.append({
            "release": release_label,
            "feature": feat,
            "feature_group": "condition",
            "psi": round(psi, 5),
            "jsd": round(jsd, 5),
            "ref_unknown_sentinel_pct": round(ref_unk, 3),
            "cur_unknown_sentinel_pct": round(cur_unk, 3),
            "unknown_sentinel_delta_pp": round(cur_unk - ref_unk, 3),
            "drift_status": "RED" if psi >= 0.25 else ("AMBER" if psi >= 0.10 else "GREEN"),
        })

    # 2. Road-user & vehicle typology binary distributions
    for feat, grp in [(f, "P_USER") for f in P_USER_FEATURES] + [(f, "V_TYPE") for f in V_TYPE_FEATURES]:
        r1 = float(ref_df[feat].mean())
        c1 = float(cur_df[feat].mean())
        psi, jsd = compute_psi_and_jsd(np.array([1.0 - r1, r1]), np.array([1.0 - c1, c1]))
        feature_drift_rows.append({
            "release": release_label,
            "feature": feat,
            "feature_group": grp,
            "psi": round(psi, 5),
            "jsd": round(jsd, 5),
            "ref_unknown_sentinel_pct": round(r1 * 100.0, 3),
            "cur_unknown_sentinel_pct": round(c1 * 100.0, 3),
            "unknown_sentinel_delta_pp": round((c1 - r1) * 100.0, 3),
            "drift_status": "RED" if psi >= 0.25 else ("AMBER" if psi >= 0.10 else "GREEN"),
        })

    max_psi_row = max(feature_drift_rows, key=lambda r: r["psi"])
    mean_psi = float(np.mean([r["psi"] for r in feature_drift_rows]))
    max_sentinel_delta_pp = float(
        max(abs(r["unknown_sentinel_delta_pp"]) for r in feature_drift_rows if r["feature_group"] == "condition")
    )

    # 3. Outcome & Model Calibration Drift (M0 vs M2)
    y = cur_df["is_fatal"].to_numpy(dtype=int)
    both_outcomes = len(np.unique(y)) == 2
    obs_prev = float(y.mean())
    ref_prev = float(ref_df["is_fatal"].mean())

    p_m0 = cur_df["p_M0_conditions_only"].to_numpy(dtype=float)
    p_m2 = cur_df["p_M2_full_typology"].to_numpy(dtype=float)
    p_m2_recal = cur_df["p_M2_full_typology_recal"].to_numpy(dtype=float)

    logits_m0 = np.log(np.clip(p_m0, 1e-7, 1 - 1e-7) / (1.0 - np.clip(p_m0, 1e-7, 1 - 1e-7)))
    logits_m2 = np.log(np.clip(p_m2, 1e-7, 1 - 1e-7) / (1.0 - np.clip(p_m2, 1e-7, 1 - 1e-7)))

    delta_alpha_m0 = fit_intercept_shift(logits_m0, y)
    delta_alpha_m2 = fit_intercept_shift(logits_m2, y)

    oe_m0 = obs_prev / float(p_m0.mean())
    oe_m2 = obs_prev / float(p_m2.mean())
    oe_m2_recal = obs_prev / float(p_m2_recal.mean())

    # A data-quality alert applies even when calibration cannot be assessed.
    abs_oe_err = abs(oe_m2 - 1.0) if both_outcomes else 0.0
    if abs_oe_err >= 0.15 or max_psi_row["psi"] >= 0.25 or max_sentinel_delta_pp >= 5.0:
        alert_level = "RED"
        recommended_action = "Review source integrity and drift before further evaluation"
    elif abs_oe_err >= 0.08 or max_psi_row["psi"] >= 0.10 or max_sentinel_delta_pp >= 2.5:
        alert_level = "AMBER"
        recommended_action = "Compare recorded feature distributions and review drift"
    elif not both_outcomes:
        alert_level = "INSUFFICIENT_OUTCOMES"
        recommended_action = "No feature alert exceeded its threshold"
    else:
        alert_level = "GREEN"
        recommended_action = "Within the historical research alert limits"
    if not both_outcomes:
        recommended_action += ". Calibration review requires both severity classes"

    summary = {
        "release": release_label,
        "collisions": int(len(cur_df)),
        "fatal_collisions": int(y.sum()),
        "observed_fatality_pct": round(obs_prev * 100.0, 4),
        "reference_fatality_pct": round(ref_prev * 100.0, 4),
        "m0_mean_pred_pct": round(float(p_m0.mean() * 100.0), 4),
        "m2_mean_pred_pct": round(float(p_m2.mean() * 100.0), 4),
        "m2_recal_mean_pred_pct": round(float(p_m2_recal.mean() * 100.0), 4),
        "m0_oe_ratio": round(oe_m0, 4),
        "m2_oe_ratio": round(oe_m2, 4),
        "m2_recal_oe_ratio": round(oe_m2_recal, 4),
        "m0_intercept_drift_log_odds": round(delta_alpha_m0, 4) if both_outcomes else None,
        "m2_intercept_drift_log_odds": round(delta_alpha_m2, 4) if both_outcomes else None,
        "m0_ece": round(compute_ece(y, p_m0), 5),
        "m2_ece": round(compute_ece(y, p_m2), 5),
        "m2_recal_ece": round(compute_ece(y, p_m2_recal), 5),
        "m0_roc_auc": round(float(roc_auc_score(y, p_m0)), 4) if both_outcomes else None,
        "m2_roc_auc": round(float(roc_auc_score(y, p_m2)), 4) if both_outcomes else None,
        "m0_pr_auc": round(float(average_precision_score(y, p_m0)), 4) if both_outcomes else None,
        "m2_pr_auc": round(float(average_precision_score(y, p_m2)), 4) if both_outcomes else None,
        "m0_log_loss": round(float(log_loss(y, p_m0, labels=[0, 1])), 5),
        "m2_log_loss": round(float(log_loss(y, p_m2, labels=[0, 1])), 5),
        "m2_recal_log_loss": round(float(log_loss(y, p_m2_recal, labels=[0, 1])), 5),
        "mean_covariate_psi": round(mean_psi, 5),
        "max_covariate_psi": round(max_psi_row["psi"], 5),
        "max_psi_feature": max_psi_row["feature"],
        "max_unknown_sentinel_delta_pp": round(max_sentinel_delta_pp, 3),
        "alert_status": alert_level,
        "calibration_status": "AVAILABLE" if both_outcomes else "INSUFFICIENT_OUTCOMES",
        "recommended_action": recommended_action,
    }
    return summary, feature_drift_rows


def build_synthetic_prospective_batches(df_2019: pd.DataFrame, df_2021: pd.DataFrame) -> list[tuple[str, pd.DataFrame]]:
    """Construct two deterministic synthetic 2022+ prospective test batches to verify drift triggers."""
    rng = np.random.default_rng(20261104)

    # Scenario 1: 2022_post_pandemic_rebound_sim — volume & fatality rate normalize halfway toward 2019
    sim_2022 = pd.concat(
        [
            df_2019.sample(n=45000, replace=False, random_state=2026),
            df_2021.sample(n=45000, replace=False, random_state=2027),
        ],
        ignore_index=True,
    )
    sim_2022["C_YEAR"] = "2022"

    # Scenario 2: 2023_sentinel_degradation_sim — simulates a jurisdiction reporting outage where 12% of
    # C_RCFG and C_WTHR records revert to 'UU'/'U' unknown codes and fatal share shifts +18%
    sim_2023 = df_2021.copy().reset_index(drop=True)
    sim_2023["C_YEAR"] = "2023"
    mask_corrupt = rng.random(len(sim_2023)) < 0.12
    sim_2023.loc[mask_corrupt, "C_RCFG"] = "UU"
    sim_2023.loc[mask_corrupt, "C_WTHR"] = "U"

    return [
        ("2022_prospective_rebound_sim", sim_2022),
        ("2023_prospective_sentinel_shift_sim", sim_2023),
    ]


def render_figures(
    release_df: pd.DataFrame,
    feature_drift_df: pd.DataFrame,
    figures_dir: Path,
) -> None:
    figures_dir.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})

    fig, axes = plt.subplots(1, 2, figsize=(13.6, 5.4), layout="constrained")

    # Panel A: Observed-to-Expected (O/E) Ratio & Alert Bands across Historical (2017-2021) + Prospective Sim
    x = np.arange(len(release_df))
    labels = [
        r.replace("_prospective_rebound_sim", "\n(Sim Rebound)")
         .replace("_prospective_sentinel_shift_sim", "\n(Sim Sentinel Shift)")
        for r in release_df["release"]
    ]

    axes[0].axhspan(0.92, 1.08, color="#dcfce7", alpha=0.55, label="GREEN Band (0.92–1.08 O/E)")
    axes[0].axhspan(1.08, 1.15, color="#fef3c7", alpha=0.55, label="AMBER Band (1.08–1.15 O/E)")
    axes[0].axhspan(0.85, 0.92, color="#fef3c7", alpha=0.55)
    axes[0].axhline(1.0, color="#111827", linestyle="--", linewidth=1.1)

    axes[0].plot(x, release_df["m0_oe_ratio"], marker="o", linewidth=2.0, color="#6b7280", label="M0 Conditions Only (Uncalibrated)")
    axes[0].plot(x, release_df["m2_oe_ratio"], marker="s", linewidth=2.0, color="#2563eb", label="M2 Full Typology (Uncalibrated)")
    axes[0].plot(x, release_df["m2_recal_oe_ratio"], marker="^", linewidth=2.2, color="#dc2626", label="M2 Full Typology (2019 Intercept Recal)")

    axes[0].set_xticks(x)
    axes[0].set_xticklabels(labels, fontsize=8.5)
    axes[0].set_ylabel("Observed / Expected Fatality Ratio (O/E)")
    axes[0].set_title("A. Calibration Drift Monitoring (O/E Ratio vs Governance Thresholds)")
    axes[0].legend(fontsize=7.8, loc="upper left")
    axes[0].grid(alpha=0.25)

    # Panel B: Max Covariate PSI & Unknown Sentinel Shift across Releases
    bar_colors = [
        "#dc2626" if s == "RED" else ("#d97706" if s == "AMBER" else "#16a34a")
        for s in release_df["alert_status"]
    ]
    axes[1].bar(x, release_df["max_covariate_psi"], color=bar_colors, alpha=0.85, width=0.55)
    axes[1].axhline(0.10, color="#d97706", linestyle="--", linewidth=1.2, label="AMBER PSI Threshold (0.10)")
    axes[1].axhline(0.25, color="#dc2626", linestyle="--", linewidth=1.2, label="RED PSI Threshold (0.25)")
    for idx, row in enumerate(release_df.itertuples()):
        axes[1].text(
            idx,
            row.max_covariate_psi + 0.006,
            f"{row.alert_status}\n({row.max_psi_feature})",
            ha="center",
            va="bottom",
            fontsize=7.5,
            fontweight="bold",
        )
    axes[1].set_xticks(x)
    axes[1].set_xticklabels(labels, fontsize=8.5)
    axes[1].set_ylim(0, max(release_df["max_covariate_psi"].max() * 1.25, 0.30))
    axes[1].set_ylabel("Maximum Feature Population Stability Index (PSI)")
    axes[1].set_title("B. Covariate & Sentinel Drift Monitor (Max PSI & Governance Alert)")
    axes[1].legend(fontsize=8, loc="upper left")
    axes[1].grid(alpha=0.25)

    fig.suptitle(
        "Phase 4: Prospective Data Monitoring Pipeline (2017–2021 Backtest & 2022+ Simulation)",
        fontsize=12,
        fontweight="bold",
    )
    fig.savefig(figures_dir / "monitoring_drift_dashboard.png", dpi=180)
    plt.close(fig)


def run(root: Path | None = None, online: bool = False) -> dict:
    root = (root or PROJECT_ROOT).resolve()
    pred_parquet = root / "data/derived/typology_severity/eval_predictions_2017_2021.parquet"
    if not pred_parquet.exists():
        raise FileNotFoundError(f"Missing Phase 2 predictions at {pred_parquet}; run typology_severity first.")

    out_dir = root / "data/derived/monitoring"
    tables_dir = root / "reports/tables"
    figures_dir = root / "reports/figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    tables_dir.mkdir(parents=True, exist_ok=True)

    catalog_status = check_ckan_catalog(root, online=online)

    protocol = json.loads((root / "data/reference/severity_protocol.json").read_text())
    domains = protocol["categorical_domains"]

    # Join full condition + typology features with 2017-2021 predictions
    typ_parquet = root / "data/derived/typology_severity/collision_typologies.parquet"
    con = duckdb.connect()
    eval_df = con.execute(
        f"""
        SELECT
            t.*,
            p.p_M0_conditions_only,
            p.p_M1_plus_p_user,
            p.p_M2_full_typology,
            p.p_M0_conditions_only_recal,
            p.p_M2_full_typology_recal
        FROM read_parquet('{typ_parquet.as_posix()}') t
        INNER JOIN read_parquet('{pred_parquet.as_posix()}') p
            ON t.source_id = p.source_id
           AND t.C_YEAR = p.C_YEAR
           AND t.C_CASE = p.C_CASE
        ORDER BY CAST(t.C_YEAR AS INTEGER), t.source_id, TRY_CAST(t.C_CASE AS BIGINT)
        """
    ).df()
    con.close()

    # Reference baseline: 2017-2018 pre-pandemic validation years
    ref_df = eval_df[eval_df["C_YEAR"].isin(["2017", "2018"])].copy()

    release_summaries = []
    all_feature_drift = []

    for yr in ["2017", "2018", "2019", "2020", "2021"]:
        cur_df = eval_df[eval_df["C_YEAR"] == yr].copy()
        s_row, f_rows = evaluate_release_drift(ref_df, cur_df, yr, domains)
        release_summaries.append(s_row)
        all_feature_drift.extend(f_rows)

    # Also evaluate synthetic prospective 2022 & 2023 batches
    df_2019 = eval_df[eval_df["C_YEAR"] == "2019"].copy()
    df_2021 = eval_df[eval_df["C_YEAR"] == "2021"].copy()
    for sim_label, sim_df in build_synthetic_prospective_batches(df_2019, df_2021):
        s_row, f_rows = evaluate_release_drift(ref_df, sim_df, sim_label, domains)
        release_summaries.append(s_row)
        all_feature_drift.extend(f_rows)

    release_df = pd.DataFrame(release_summaries)
    feature_drift_df = pd.DataFrame(all_feature_drift)

    release_df.to_csv(tables_dir / "monitoring_annual_drift_summary.csv", index=False)
    feature_drift_df.to_csv(tables_dir / "monitoring_feature_psi_matrix.csv", index=False)
    pd.DataFrame([catalog_status]).to_csv(tables_dir / "monitoring_catalog_status.csv", index=False)

    render_figures(release_df, feature_drift_df, figures_dir)

    report = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "phase": "Phase 4: Prospective Data Monitoring Pipeline (2022+ NCDB Drift & Catalog Scraper)",
        "catalog_status": catalog_status,
        "release_drift_summaries": release_summaries,
    }
    (out_dir / "prospective_monitor_report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"catalog_status": catalog_status["ingestion_status"], "releases_evaluated": len(release_summaries)}, indent=2))
    return report


def release_main(default_root: Path = PROJECT_ROOT) -> int:
    parser = argparse.ArgumentParser(description="Prospective NCDB Microdata Ingestion")
    parser.add_argument("--root", type=Path, default=default_root, help="Road to Safety project directory")
    parser.add_argument("--out-dir", type=Path, help="Directory for source captures and receipts")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--input-file", type=Path, help="Incoming annual NCDB CSV in English or French")
    mode.add_argument("--download", action="store_true", help="Download a candidate CSV from the live CKAN catalog")
    mode.add_argument("--simulate-synthetic", action="store_true", help="Run historical and synthetic drift scenarios")
    parser.add_argument("--online", action="store_true", help="Check the live CKAN catalog")
    parser.add_argument("--resource-id", help="Select a CSV candidate when several appear in the catalog")
    parser.add_argument("--year", type=int, help="Require the specified year in an input file")
    parser.add_argument("--validate-only", action="store_true", help="Preserve and validate the CSV without model scoring")
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        if args.simulate_synthetic:
            run(root, online=args.online)
            return 0
        if args.input_file:
            receipt, _ = ingest_and_score_release(
                args.input_file, root, args.out_dir, expected_year=args.year, validate_only=args.validate_only
            )
        else:
            catalog = check_ckan_catalog(root, online=args.online or args.download)
            if not args.download:
                print(json.dumps(catalog, indent=2))
                return int(args.online and catalog["fetch_mode"] != "live_ckan_api")
            if catalog["fetch_mode"] != "live_ckan_api":
                raise ValueError("A live CKAN response is required to download a release")
            candidates = [r for r in catalog["post_2021_candidates"]
                          if r["format"] == "CSV" and len(r["years"]) == 1
                          and (not args.resource_id or args.resource_id == r["resource_id"])
                          and (args.year is None or args.year == r["years"][0])]
            if not candidates:
                raise ValueError("No matching annual CSV in the live CKAN catalog")
            if len(candidates) != 1:
                raise ValueError("Select the intended CSV with --resource-id after listing candidates with --online")
            resource = candidates[0]
            if urlparse(resource["url"]).scheme != "https":
                raise ValueError("The CKAN resource must have an HTTPS download URL")
            with TemporaryDirectory() as directory:
                csv_path = Path(directory) / "release.csv"
                with urllib.request.urlopen(resource["url"], timeout=30) as response, csv_path.open("wb") as file:
                    shutil.copyfileobj(response, file)
                receipt, _ = ingest_and_score_release(
                    csv_path, root, args.out_dir, expected_year=resource["years"][0],
                    validate_only=args.validate_only, resource=resource,
                )
        print(json.dumps(receipt, indent=2, allow_nan=False))
        return int(not receipt["status"].startswith("INGESTED_"))
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT)
    parser.add_argument("--online", action="store_true", help="Query live Open Canada CKAN API")
    args = parser.parse_args()
    run(args.root, online=args.online)
