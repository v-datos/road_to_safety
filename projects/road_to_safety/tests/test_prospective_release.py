"""Exercise the annual CSV workflow with known collision-level probabilities."""
from pathlib import Path
import json
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import duckdb
import pandas as pd
from scipy.special import expit

from road_to_safety.audit_data import COLUMNS, FRENCH, sha256
from road_to_safety.monitor_prospective import (
    check_ckan_catalog, evaluate_release_drift, ingest_and_score_release, validate_release_schema,
)
from road_to_safety.typology_severity import (
    FROZEN_MODELS, FROZEN_SCORING_PATH, P_USER_FEATURES, TYPOLOGY_PARQUET, V_TYPE_FEATURES,
    extract_typology_for_resource,
)


PROJECT = Path(__file__).resolve().parents[1]
CONDITIONS = {
    "C_MNTH": "1", "C_WDAY": "1", "C_HOUR": "8", "C_RCFG": "1", "C_WTHR": "1",
    "C_RSUR": "1", "C_RALN": "1", "C_TRAF": "18",
}


class ProspectiveReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.output = self.root / "receipts"
        self.csv = self.root / "annual.csv"
        common = {"C_YEAR": "2022", "P_ID": "01", "V_ID": "01", "P_USER": "1",
                  **CONDITIONS, "C_MNTH": "01"}
        self.rows = pd.DataFrame([
            {**common, "C_CASE": "0001", "C_SEV": "01", "V_TYPE": "08"},
            {**common, "C_CASE": "1", "C_SEV": "1", "V_ID": "02", "V_TYPE": "17", "P_USER": "4"},
            {**common, "C_CASE": "2", "C_SEV": "02", "V_TYPE": "01", "C_WTHR": "2"},
        ])
        self.rows.to_csv(self.csv, index=False)

    def write_models(self):
        ref = self.root / TYPOLOGY_PARQUET
        ref.parent.mkdir(parents=True)
        baseline = pd.DataFrame([
            {**CONDITIONS, **dict.fromkeys(P_USER_FEATURES + V_TYPE_FEATURES, 0),
             "C_YEAR": str(year), "is_fatal": fatal}
            for year, fatal in [(2017, 0), (2017, 0), (2018, 1), (2018, 0)]
        ])
        with duckdb.connect() as con:
            con.register("baseline", baseline)
            con.execute("COPY baseline TO ? (FORMAT PARQUET)", [str(ref)])
        typical = {"intercept": -4.0, "calibration_delta": 0.2, "binary": {},
                   "categorical": {field: {code: 0.0} for field, code in CONDITIONS.items()}}
        typical["categorical"]["C_WTHR"]["2"] = 0.75
        bundle = {
            "version": 1, "drift_reference_years": [2017, 2018],
            "inputs": {"typology_parquet_sha256": sha256(ref)},
            "models": {FROZEN_MODELS[0]: typical, FROZEN_MODELS[1]: {
                **typical, "binary": {"has_road_tractor": 1.25, "heavy_freight_x_vru": 0.5},
            }},
        }
        model = self.root / FROZEN_SCORING_PATH
        model.write_text(json.dumps(bundle))
        model.with_name("manifest.json").write_text(json.dumps({"frozen_scoring_sha256": sha256(model)}))
        return model

    def test_french_release_scores_each_collision_with_the_frozen_model(self):
        model = self.write_models()
        self.rows.rename(columns=dict(zip(COLUMNS, FRENCH))).to_csv(self.csv, index=False, encoding="cp1252")
        receipt, scored = ingest_and_score_release(self.csv, self.root, self.output, expected_year=2022)
        self.assertEqual(receipt["status"], "INGESTED_AND_SCORED", receipt)
        self.assertEqual(receipt["frozen_scoring_sha256"], sha256(model))
        self.assertEqual(scored["C_CASE"].tolist(), ["1", "2"])
        self.assertEqual(scored["person_vehicle_rows"].tolist(), [2, 1])
        self.assertEqual(scored["is_fatal"].tolist(), [True, False])
        self.assertEqual(scored["heavy_freight_x_vru"].tolist(), [1, 0])
        self.assertAlmostEqual(scored.loc[0, "p_M0_conditions_only"], expit(-4.0))
        self.assertAlmostEqual(scored.loc[1, "p_M0_conditions_only"], expit(-3.25))
        self.assertAlmostEqual(scored.loc[0, "p_M2_full_typology"], expit(-2.25))
        self.assertAlmostEqual(scored.loc[0, "p_M2_full_typology_recal"], expit(-2.05))
        self.assertEqual(receipt["summary_metrics"]["reference_fatality_pct"], 25.0)
        self.assertEqual(receipt["summary_metrics"]["observed_fatality_pct"], 50.0)
        captured = Path(receipt["receipt_path"]).with_name("source.csv")
        self.assertEqual(captured.read_bytes(), self.csv.read_bytes())

    def test_rebuild_writes_the_requested_parquet_with_exact_source_key(self):
        resource = {
            "local_path": self.csv.name, "sha256": sha256(self.csv),
            "year": 2022, "resource_id": "fixture's resource",
        }
        result = extract_typology_for_resource((str(self.root), resource, str(self.root)))
        with duckdb.connect() as con:
            observed = con.execute("""
                SELECT source_id, C_CASE, person_vehicle_rows, heavy_freight_x_vru
                FROM read_parquet(?) ORDER BY C_CASE
            """, [result["parquet"]]).fetchall()
        self.assertEqual(observed, [("fixture's resource", "1", 2, 1),
                                    ("fixture's resource", "2", 1, 0)])

    def test_cli_rejects_conflicting_severity_and_preserves_original_bytes(self):
        options = ["--input-file", str(self.csv), "--root", str(self.root),
                   "--out-dir", str(self.output), "--year", "2022", "--validate-only"]
        cli = PROJECT.parent.parent / "scripts/ingest_new_release.py"
        ok = subprocess.run([sys.executable, str(cli), *options], capture_output=True, text=True, check=True)
        original = json.loads(ok.stdout)
        source = Path(original["receipt_path"]).with_name("source.csv")
        payload = source.read_bytes()
        self.rows.loc[1, "C_SEV"] = "2"
        self.rows.to_csv(self.csv, index=False)
        bad = subprocess.run([sys.executable, str(cli), *options], capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1, bad.stderr)
        receipt = json.loads(bad.stdout)
        self.assertEqual(receipt["status"], "REJECTED_SCHEMA")
        self.assertEqual(receipt["validation"]["conflicting_event_fields"], {"C_SEV": 1})
        self.assertNotEqual(receipt["sha256"], original["sha256"])
        self.assertEqual(source.read_bytes(), payload)

    def test_rejects_conflicting_identified_vehicle_and_person(self):
        conflicting = self.rows.iloc[[0]].assign(V_ID="1", P_ID="1", V_TYPE="1", P_USER="3")
        combined = pd.concat([self.rows, conflicting], ignore_index=True)
        combined.to_csv(self.csv, index=False)
        receipt, scored = ingest_and_score_release(self.csv, self.root, self.output)
        self.assertEqual(receipt["status"], "REJECTED_SCHEMA")
        self.assertEqual(receipt["validation"]["conflicting_child_fields"], {"V_TYPE": 1, "P_USER": 1})
        self.assertTrue(scored.empty)

        for vehicle, person in (("99", "NN"), ("UU", "UU")):
            with self.subTest(vehicle=vehicle, person=person):
                rows = combined.iloc[[0, -1]].assign(V_ID=vehicle, P_ID=person)
                self.assertEqual(validate_release_schema(rows)["status"], "valid")

    def test_single_class_preserves_feature_alerts_in_both_directions(self):
        predictors = dict.fromkeys(P_USER_FEATURES + V_TYPE_FEATURES, 0)
        ref = pd.DataFrame([{**CONDITIONS, **predictors, "is_fatal": int(i == 0),
                             "p_M0_conditions_only": .01, "p_M2_full_typology": .01,
                             "p_M2_full_typology_recal": .01} for i in range(100)])
        ref.loc[:52, "C_WTHR"] = "U"
        domains = {field: [code] for field, code in CONDITIONS.items()}
        domains["C_WTHR"] = ["1", "U"]
        for unknown_count, alert in ((47, "RED"), (50, "AMBER"), (53, "INSUFFICIENT_OUTCOMES"), (59, "RED")):
            with self.subTest(unknown_count=unknown_count):
                current = ref.assign(is_fatal=0, C_WTHR="1")
                current.loc[:unknown_count-1, "C_WTHR"] = "U"
                summary, _ = evaluate_release_drift(ref, current, "fixture", domains)
                self.assertEqual(summary["alert_status"], alert)
                self.assertEqual(summary["calibration_status"], "INSUFFICIENT_OUTCOMES")
                self.assertIsNone(summary["m2_roc_auc"])
                self.assertEqual(summary["max_unknown_sentinel_delta_pp"], abs(unknown_count - 53))

    def test_rejects_mismatched_year_and_unverified_scoring_inputs(self):
        receipt, _ = ingest_and_score_release(self.csv, self.root, self.output, expected_year=2023)
        self.assertEqual(receipt["status"], "REJECTED_YEAR")
        receipt, _ = ingest_and_score_release(self.csv, self.root, self.output)
        self.assertEqual(receipt["status"], "SCORING_UNAVAILABLE")
        model = self.write_models()
        model.write_bytes(model.read_bytes() + b" ")
        receipt, scored = ingest_and_score_release(self.csv, self.root, self.output)
        self.assertIn("checksum", receipt["error"])
        self.assertTrue(scored.empty)

    def test_catalog_reports_saved_and_failed_live_checks_distinctly(self):
        rules = self.root / "data/sources.json"
        rules.parent.mkdir()
        rules.write_text(json.dumps({"resources": [
            {"resource_id": "old", "selected": True, "year": 2021, "local_path": "absent", "sha256": "old"}
        ]}))
        saved = self.root / "data/raw/data_gap_2026_11_04/records/ncdb_catalog.json"
        saved.parent.mkdir(parents=True)
        saved.write_text(json.dumps({"result": {"resources": [
            {"id": "new", "name": "ncdb_2030_en", "format": "CSV", "url": "https://example.org/ncdb_2030.csv"}
        ]}}))
        self.assertEqual(check_ckan_catalog(self.root)["post_2021_candidates"][0]["years"], [2030])
        with patch("road_to_safety.monitor_prospective.urllib.request.urlopen", side_effect=TimeoutError):
            catalog = check_ckan_catalog(self.root, online=True)
        self.assertIn("offline_snapshot_fallback", catalog["fetch_mode"])
