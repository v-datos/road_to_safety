"""Unit and integration tests for the 4-phase Operational Decision-Support Action Plan."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import duckdb
import numpy as np
import pandas as pd

from road_to_safety.corridor_pilot import (
    build_segment_year_audit, collapse_ksi_events, point_to_polyline_dist, snap_collisions_to_segments, valid_traffic_counts,
)
from road_to_safety.monitor_prospective import (
    compute_psi_and_jsd,
    validate_release_schema,
)
from road_to_safety.operational_triage import get_context_masks, threshold_metrics
from road_to_safety.audit_data import sha256
from road_to_safety.typology_severity import compute_rolling_calibration_step, read_rolling_cache

ROOT = Path(__file__).resolve().parents[1]
FIXTURES_ONLY = os.environ.get("COLLISIONS_FIXTURES_ONLY") == "1"


class TestPhase1CorridorPilot(unittest.TestCase):
    def test_geometry_point_to_polyline_distance(self):
        chunks = [(np.array([0.0, 100.0]), np.array([0.0, 0.0]))]
        dist = point_to_polyline_dist(50.0, 12.5, chunks)
        self.assertAlmostEqual(dist, 12.5, places=5)

    def test_snap_considers_long_edges_and_respects_direction(self):
        # A long edge passes through the search area with both vertices well outside it.
        polylines = [
            [(np.array([-1000., 800.]), np.array([10., 10.]))],
            [(np.linspace(-10., 10., 50), np.full(50, 2.))],
            [(np.array([-10., 10.]), np.array([51., 51.]))],
        ]
        roads = pd.DataFrame({
            "LINEAR_NAME_FULL": ["Jopling Ave N", "Jopling Ave S", "Far Rd"],
            "LINEAR_NAME": ["Jopling", "Jopling", "Far"],
            "FEATURE_CODE_DESC": ["Local", "Local", "Local"],
            "CENTRELINE_ID": [100, 200, 300],
        })
        events = pd.DataFrame({
            "longitude": [-79.4] * 3, "latitude": [43.7] * 3,
            "road_class": ["Local"] * 3,
            "stname1": ["123 Jopling Avenue North", "Jopling", "Far Road"],
            "stname2": [None] * 3,
        })
        snapped = snap_collisions_to_segments(events, roads, polylines)
        self.assertEqual(snapped["matched_centreline_id"].tolist(), [100, 200, 200])
        self.assertEqual(snapped["snap_distance_m"].tolist(), [10., 2., 2.])
        self.assertEqual(snapped["match_quality"].tolist(),
                         ["spatial_and_name", "spatial_and_name", "spatial_only"])

    def test_collapse_ksi_events_parses_boolean_strings(self):
        sample = pd.DataFrame([
            {
                "_id": "1", "collision_id": "2020:1", "accdate": "2020-05-01",
                "stname1": "YONGE ST", "stname2": "BLOOR ST", "road_class": "Major Arterial",
                "acclass": "Fatal Injury", "accloc": "At Intersection", "traffictl": "Traffic Signal",
                "light": "Daylight", "rdsfcond": "Dry", "longitude": "-79.38", "latitude": "43.67",
                "neighbourhood": "Bay", "pedestrian": "true", "cyclist": "false",
                "motorcyclist": "false", "heavy_truck": "true", "aggressive": "false", "red_light": "false",
            },
            {
                "_id": "2", "collision_id": "2020:1", "accdate": "2020-05-01",
                "stname1": "YONGE ST", "stname2": "BLOOR ST", "road_class": "Major Arterial",
                "acclass": "Fatal Injury", "accloc": "At Intersection", "traffictl": "Traffic Signal",
                "light": "Daylight", "rdsfcond": "Dry", "longitude": "-79.38", "latitude": "43.67",
                "neighbourhood": "Bay", "pedestrian": "true", "cyclist": "false",
                "motorcyclist": "false", "heavy_truck": "true", "aggressive": "false", "red_light": "false",
            },
        ])
        events = collapse_ksi_events(sample)
        self.assertEqual(len(events), 1)
        self.assertEqual(int(events.iloc[0]["is_fatal"]), 1)
        self.assertEqual(int(events.iloc[0]["has_vru"]), 1)
        self.assertTrue(bool(events.iloc[0]["has_heavy_truck"]))

    def test_segment_year_proxy_uses_the_matching_year_only(self):
        roads = pd.DataFrame({
            "CENTRELINE_ID": ["1", "2"], "length_km": [2.0, 1.0],
            "LINEAR_NAME_FULL": ["A", "B"], "FEATURE_CODE_DESC": ["Local", "Local"],
        })
        traffic = pd.DataFrame(
            [
                ("a", "1", "2020-04-01", "2020-04-03", 48, 1000),
                ("b", "1", "2020-05-01", "2020-05-03", 48, 1000),
                ("c", "1", "2020-06-01", "2020-06-03", 48, 4000),
                ("d", "2", "2023-01-01", "2023-01-03", 48, 500),
                ("e", "2", "2024-01-01", "2024-01-03", 48, 9000),
                ("f", "2", "2020-12-31", "2021-01-02", 48, 9000),
            ],
            columns=["count_id", "centreline_id", "count_date_start", "count_date_end", "count_duration", "avg_daily_vol"],
        )
        events = pd.DataFrame(
            [("1", 2020, "a", True), ("1", 2021, "b", True), ("2", 2020, "c", True), ("2", 2024, "d", True)],
            columns=["matched_centreline_id", "year", "collision_id", "has_cyclist"],
        )
        panel, coverage = build_segment_year_audit(roads, events, valid_traffic_counts(traffic))
        self.assertEqual(panel[["CENTRELINE_ID", "year", "ksi_crashes"]].values.tolist(),
                         [["1", 2020, 1], ["2", 2023, 0]])
        row = panel.iloc[0]
        self.assertAlmostEqual(row.proxy_100m_vkt_mean, 2000 * 2 * 366 / 1e8)
        self.assertAlmostEqual(row.proxy_100m_vkt_median, 1000 * 2 * 366 / 1e8)
        self.assertEqual(coverage["snapped_ksi"].sum(), 3)
        self.assertEqual(coverage["ksi_on_same_year_segments"].sum(), 1)

    @unittest.skipUnless(
        not FIXTURES_ONLY and (ROOT / "data/derived/corridor_pilot/segment_exposure_crashes.parquet").exists()
        and (ROOT / "data/derived/corridor_pilot/manifest.json").exists(),
        "Requires derived corridor pilot dataset and manifest (run corridor_pilot.py)",
    )
    def test_corridor_pilot_artifacts_and_conservation(self):
        manifest_path = ROOT / "data/derived/corridor_pilot/manifest.json"
        parquet_path = ROOT / "data/derived/corridor_pilot/segment_exposure_crashes.parquet"
        self.assertTrue(manifest_path.exists())
        self.assertTrue(parquet_path.exists())

        manifest = json.loads(manifest_path.read_text())
        summary = manifest["summary"]
        self.assertEqual(summary["total_ksi_collisions"], 6909)
        self.assertEqual(summary["fatal_ksi_collisions"], 956)
        self.assertGreater(summary["snapped_Within_50m_pct"], 99.0)
        self.assertEqual(summary["total_road_segments"], 50083)
        self.assertEqual(summary["exposure_monitored_segments"], 11809)
        self.assertGreater(summary["nb2_overdispersion_alpha"], 0.1)
        self.assertEqual(summary["quebec_mtq_sections"], 7911)

        con = duckdb.connect()
        n_rows = con.execute(f"SELECT COUNT(*) FROM read_parquet('{parquet_path.as_posix()}')").fetchone()[0]
        con.close()
        self.assertEqual(n_rows, 50083)

        tables = [
            "corridor_pilot_summary.csv",
            "corridor_pilot_by_road_class.csv",
            "corridor_pilot_top_corridors.csv",
            "corridor_pilot_model_coefficients.csv",
            "toronto_exposure_study_audit.csv",
            "corridor_ranking_sensitivity.csv",
            "toronto_exposure_annual_coverage.csv",
            "toronto_matched_year_corridor_sensitivity.csv",
        ]
        for tbl in tables:
            p = ROOT / "reports/tables" / tbl
            self.assertTrue(p.exists(), f"Missing {tbl}")
            self.assertGreater(len(pd.read_csv(p)), 0)

        expected_artifacts = {
            parquet_path, parquet_path.with_name("segment_year_exposure_proxy.parquet"),
            *(ROOT / "reports/tables" / table for table in tables),
        }
        self.assertEqual(manifest["artifact_sha256"], {
            path.relative_to(ROOT).as_posix(): sha256(path) for path in expected_artifacts
        })

        # Verify exposure audit values and ranking sensitivity correlation
        audit_p = ROOT / "reports/tables/toronto_exposure_study_audit.csv"
        audit_map = dict(zip(pd.read_csv(audit_p)["metric"], pd.read_csv(audit_p)["value"]))
        self.assertEqual(str(audit_map["study_year_span"]), "1993-2026")
        self.assertEqual(int(audit_map["studies_post_2023"]), 1882)
        self.assertEqual(int(audit_map["segments_with_studies_only_post_2023"]), 615)
        self.assertEqual(int(audit_map["segments_with_single_year_count"]), 6273)
        self.assertEqual(float(audit_map["median_study_duration_hours"]), 72.0)

        coverage = pd.read_csv(ROOT / "reports/tables/toronto_exposure_annual_coverage.csv")
        self.assertEqual(coverage["year"].tolist(), list(range(2006, 2024)))
        self.assertEqual(int(coverage["snapped_ksi"].sum()), summary["snapped_within_50m_collisions"])
        self.assertEqual(int(coverage["ksi_on_same_year_segments"].sum()), 626)
        self.assertEqual(int(coverage["cyclist_ksi_on_same_year_segments"].sum()), 63)
        self.assertEqual(
            summary["total_ksi_collisions"] + summary["collisions_outside_study_window"],
            summary["source_ksi_collisions"],
        )

        # Check coverage and ranks without requiring the ranking assumptions to agree.
        sens = pd.read_csv(ROOT / "reports/tables/toronto_matched_year_corridor_sensitivity.csv")
        for _, scenario in sens.groupby("scenario"):
            self.assertEqual(sorted(scenario["ksi_rank"]), list(range(1, len(scenario) + 1)))


class TestPhase2TypologySeverity(unittest.TestCase):
    @unittest.skipUnless(
        not FIXTURES_ONLY and (ROOT / "data/derived/typology_severity/collision_typologies.parquet").exists()
        and (ROOT / "data/derived/typology_severity/manifest.json").exists(),
        "Requires derived typology dataset and manifest (run typology_severity.py)",
    )
    def test_typology_reconciliation_and_discrimination_lift(self):
        manifest_path = ROOT / "data/derived/typology_severity/manifest.json"
        typ_parquet = ROOT / "data/derived/typology_severity/collision_typologies.parquet"
        pred_parquet = ROOT / "data/derived/typology_severity/eval_predictions_2017_2021.parquet"
        self.assertTrue(manifest_path.exists())
        self.assertTrue(typ_parquet.exists())
        self.assertTrue(pred_parquet.exists())

        manifest = json.loads(manifest_path.read_text())
        self.assertEqual(manifest["total_collisions"], 2949846)
        self.assertEqual(manifest["fatal_collisions"], 47793)

        comp = manifest["test_2020_2021_comparison"]
        self.assertGreater(comp["M1_plus_p_user"]["roc_auc"], comp["M0_conditions_only"]["roc_auc"])
        self.assertGreater(comp["M2_full_typology"]["roc_auc"], comp["M1_plus_p_user"]["roc_auc"])
        self.assertGreater(comp["M1_plus_p_user"]["pr_auc"], comp["M0_conditions_only"]["pr_auc"])
        self.assertGreater(comp["M2_full_typology"]["pr_auc"], comp["M1_plus_p_user"]["pr_auc"])
        self.assertLess(comp["M2_full_typology"]["log_loss"], comp["M0_conditions_only"]["log_loss"])

        or_df = pd.read_csv(ROOT / "reports/tables/typology_odds_ratios.csv").set_index("feature")
        for key_driver in ["has_pedestrian", "has_motorcyclist", "has_heavy_truck", "has_road_tractor"]:
            self.assertGreater(float(or_df.loc[key_driver, "odds_ratio"]), 1.5)

    @unittest.skipUnless(
        not FIXTURES_ONLY and (ROOT / "data/derived/typology_severity/eval_predictions_2017_2021.parquet").exists()
        and (ROOT / "reports/tables/triage_intake_vs_post_comparison.csv").exists(),
        "Requires derived evaluation predictions and triage intake vs post comparison table",
    )
    def test_intake_severity_model_construction_and_monotonicity(self):
        """Verify M_intake construction, discrimination hierarchy, and triage monotonicity."""
        manifest_path = ROOT / "data/derived/typology_severity/manifest.json"
        self.assertTrue(manifest_path.exists())
        manifest = json.loads(manifest_path.read_text())
        comp = manifest["test_2020_2021_comparison"]

        self.assertIn("M_intake", comp)
        # Discrimination hierarchy: M0 < M_intake < M2_full_typology (M_post)
        self.assertGreater(comp["M_intake"]["roc_auc"], comp["M0_conditions_only"]["roc_auc"])
        self.assertGreater(comp["M_intake"]["pr_auc"], comp["M0_conditions_only"]["pr_auc"])
        self.assertLess(comp["M_intake"]["roc_auc"], comp["M2_full_typology"]["roc_auc"])
        self.assertLess(comp["M_intake"]["pr_auc"], comp["M2_full_typology"]["pr_auc"])

        # Check prediction columns in eval_predictions_2017_2021.parquet
        pred_parquet = ROOT / "data/derived/typology_severity/eval_predictions_2017_2021.parquet"
        con = duckdb.connect()
        cols = con.execute(f"SELECT * FROM read_parquet('{pred_parquet.as_posix()}') LIMIT 1").df().columns.tolist()
        con.close()
        self.assertIn("p_M_intake", cols)
        self.assertIn("p_M_intake_recal", cols)

        # Check comparison table and triage monotonicity
        comp_df = pd.read_csv(ROOT / "reports/tables/triage_intake_vs_post_comparison.csv")
        test_in_tuned = comp_df[
            (comp_df["split"] == "test_2020_2021")
            & (comp_df["model"] == "M_intake_recal")
            & (comp_df["threshold_policy"] == "m_intake_separately_tuned_validation_cost_optimal")
        ].set_index("tier_id")

        t1 = test_in_tuned.loc["Tier_1_10_to_1"]
        t2 = test_in_tuned.loc["Tier_2_25_to_1"]
        t3 = test_in_tuned.loc["Tier_3_50_to_1"]

        # Triage monotonicity: precision decreases, alert rate and recall increase
        self.assertGreater(t1["precision_pct"], t2["precision_pct"])
        self.assertGreater(t2["precision_pct"], t3["precision_pct"])
        self.assertLess(t1["alert_rate_pct"], t2["alert_rate_pct"])
        self.assertLess(t2["alert_rate_pct"], t3["alert_rate_pct"])
        self.assertLess(t1["recall_pct"], t2["recall_pct"])
        self.assertLess(t2["recall_pct"], t3["recall_pct"])
        self.assertGreater(t1["relative_risk_vs_routine"], t2["relative_risk_vs_routine"])
        self.assertGreater(t2["relative_risk_vs_routine"], t3["relative_risk_vs_routine"])

        # Verify exact validated drop: Tier 1 precision and recall deficit vs M_post
        test_post = comp_df[
            (comp_df["split"] == "test_2020_2021")
            & (comp_df["model"] == "M_post_recal")
        ].set_index("tier_id")
        post_t1 = test_post.loc["Tier_1_10_to_1"]

        # Tier 1 precision drops from 14.27% to ~10.43%
        self.assertLess(t1["precision_pct"], post_t1["precision_pct"])
        self.assertGreater(post_t1["precision_pct"] - t1["precision_pct"], 3.5)
        # Tier 1 recall drops from 7.96% to ~2.88%
        self.assertLess(t1["recall_pct"], post_t1["recall_pct"])
        self.assertGreater(post_t1["recall_pct"] - t1["recall_pct"], 5.0)

    def test_rolling_calibration_cache_validity_and_disjoint_masks(self):
        """Verify calibration logic computes and caches distinct shifts when cal_year differs.

        Asserts that:
          1. Masks for training (year <= train_cutoff) and calibration (year == cal_year)
             are strictly disjoint. Overlap raises ValueError.
          2. When called with identical train_cutoff (e.g. 2017) but differing cal_year
             (e.g. 2018 vs 2019), distinct intercept shifts are stored in cache under
             distinct keys (model_name, train_cutoff, cal_year).
        """
        rng = np.random.default_rng(2026)
        n = 400
        years = np.array([2016] * 100 + [2017] * 100 + [2018] * 100 + [2019] * 100)
        X = rng.normal(0, 1, size=(n, 2))
        y = np.zeros(n, dtype=int)
        y[:200] = (rng.uniform(0, 1, 200) < 0.10).astype(int)
        y[200:300] = (rng.uniform(0, 1, 100) < 0.05).astype(int)
        y[300:400] = (rng.uniform(0, 1, 100) < 0.25).astype(int)

        models: dict = {}
        deltas: dict = {}

        # 1. Disjoint mask verification: call with train_cutoff=2017, cal_year=2018
        clf_1, delta_2018 = compute_rolling_calibration_step(
            model_name="M_test",
            X_mat=X,
            y=y,
            year=years,
            train_cutoff=2017,
            cal_year=2018,
            fitted_models=models,
            fitted_deltas=deltas,
        )
        self.assertIn(("M_test", 2017), models)
        self.assertIn(("M_test", 2017, 2018), deltas)

        # 2. Call with identical train_cutoff (2017) but differing cal_year (2019)
        clf_2, delta_2019 = compute_rolling_calibration_step(
            model_name="M_test",
            X_mat=X,
            y=y,
            year=years,
            train_cutoff=2017,
            cal_year=2019,
            fitted_models=models,
            fitted_deltas=deltas,
        )
        self.assertIs(clf_1, clf_2)
        self.assertIn(("M_test", 2017, 2019), deltas)
        self.assertNotEqual(delta_2018, delta_2019)
        self.assertEqual(len(deltas), 2)

        # 3. Disjoint mask assertion: training (year <= 2018) and calibration (year == 2018) must fail
        with self.assertRaises(ValueError):
            compute_rolling_calibration_step(
                model_name="M_test",
                X_mat=X,
                y=y,
                year=years,
                train_cutoff=2018,
                cal_year=2018,
                fitted_models=models,
                fitted_deltas=deltas,
            )


    def test_rolling_cache_rejects_unbound_or_changed_artifacts(self):
        with TemporaryDirectory() as directory:
            table = Path(directory) / "folds.csv"
            receipt = Path(directory) / "receipt.json"
            table.write_text("cal_year,intercept_shift\n2019,0.03\n")
            inputs = {"protocol": "abc", "typologies": "123"}
            self.assertIsNone(read_rolling_cache(table, receipt, inputs))
            receipt.write_text(json.dumps({"inputs": inputs, "table_sha256": sha256(table)}))
            self.assertEqual(read_rolling_cache(table, receipt, inputs).iloc[0]["cal_year"], 2019)
            self.assertIsNone(read_rolling_cache(table, receipt, {**inputs, "protocol": "changed"}))
            table.write_text("cal_year,intercept_shift\n2018,0.03\n")
            self.assertIsNone(read_rolling_cache(table, receipt, inputs))


class TestPhase3OperationalTriage(unittest.TestCase):
    def test_research_subgroups_follow_recorded_fields_and_may_overlap(self):
        rows = pd.DataFrame({
            "C_RCFG": ["1", "1", "1", "2", "3", "4"],
            "C_TRAF": ["18", "1", "1", "18", "1", "1"],
            "C_RALN": ["1", "3", "1", "1", "1", "1"],
            "has_heavy_freight": [0, 0, 1, 0, 0, 0],
            "has_vru": [1, 0, 0, 0, 0, 0],
        })
        masks = get_context_masks(rows)
        self.assertEqual(masks["non_intersection_uncontrolled_alignment_or_freight"].tolist(),
                         [True, True, True, False, False, False])
        self.assertEqual(masks["intersection_or_vru"].tolist(), [True, False, False, True, True, False])

    def test_threshold_metrics_unit(self):
        y = np.array([0, 0, 1, 1])
        p = np.array([0.01, 0.05, 0.04, 0.20])
        m = threshold_metrics(y, p, threshold=0.05, cost_ratio=10.0)
        self.assertEqual(m["tp"], 1)
        self.assertEqual(m["fp"], 1)
        self.assertEqual(m["fn"], 1)
        self.assertEqual(m["tn"], 1)
        self.assertAlmostEqual(m["precision_pct"], 50.0)
        self.assertAlmostEqual(m["recall_pct"], 50.0)

    @unittest.skipUnless(
        not FIXTURES_ONLY and (ROOT / "data/derived/operational_triage/triage_evaluation.json").exists()
        and (ROOT / "reports/tables/triage_tiered_operating_points.csv").exists(),
        "Requires operational triage derived evaluation and tables",
    )
    def test_tiered_triage_monotonicity_and_band_conservation(self):
        eval_path = ROOT / "data/derived/operational_triage/triage_evaluation.json"
        self.assertTrue(eval_path.exists())

        tiers_df = pd.read_csv(ROOT / "reports/tables/triage_tiered_operating_points.csv")
        test_tiers = tiers_df[tiers_df["split"] == "test_2020_2021"].set_index("tier_id")

        t1 = test_tiers.loc["Tier_1_10_to_1"]
        t2 = test_tiers.loc["Tier_2_25_to_1"]
        t3 = test_tiers.loc["Tier_3_50_to_1"]

        self.assertGreater(t1["precision_pct"], t2["precision_pct"])
        self.assertGreater(t2["precision_pct"], t3["precision_pct"])
        self.assertLess(t1["alert_rate_pct"], t2["alert_rate_pct"])
        self.assertLess(t2["alert_rate_pct"], t3["alert_rate_pct"])
        self.assertLess(t1["recall_pct"], t2["recall_pct"])
        self.assertLess(t2["recall_pct"], t3["recall_pct"])

        bands_df = pd.read_csv(ROOT / "reports/tables/triage_mutually_exclusive_bands.csv")
        self.assertEqual(int(bands_df["collisions"].sum()), 163580)
        self.assertEqual(int(bands_df["fatal_collisions"].sum()), 3230)
        rates = list(bands_df["within_band_fatality_rate_pct"])
        self.assertEqual(rates, sorted(rates, reverse=True))


class TestPhase4MonitoringPipeline(unittest.TestCase):
    def test_psi_and_jsd_zero_when_identical(self):
        p = np.array([0.2, 0.5, 0.3])
        psi, jsd = compute_psi_and_jsd(p, p)
        self.assertAlmostEqual(psi, 0.0, places=7)
        self.assertAlmostEqual(jsd, 0.0, places=7)

    @unittest.skipUnless(
        not FIXTURES_ONLY and (ROOT / "data/derived/monitoring/prospective_monitor_report.json").exists()
        and (ROOT / "reports/tables/monitoring_annual_drift_summary.csv").exists(),
        "Requires prospective monitoring derived report and tables",
    )
    def test_prospective_monitor_outputs_and_alerts(self):
        report_path = ROOT / "data/derived/monitoring/prospective_monitor_report.json"
        self.assertTrue(report_path.exists())
        report = json.loads(report_path.read_text())

        cat = report["catalog_status"]
        self.assertEqual(cat["verified_local_releases"], 24)
        self.assertEqual(cat["mismatched_local_releases"], [])

        drift_df = pd.read_csv(ROOT / "reports/tables/monitoring_annual_drift_summary.csv").set_index("release")
        self.assertEqual(drift_df.loc["2017", "alert_status"], "GREEN")
        self.assertEqual(drift_df.loc["2018", "alert_status"], "GREEN")
        self.assertIn(drift_df.loc["2020", "alert_status"], ("AMBER", "RED"))
        self.assertEqual(drift_df.loc["2023_prospective_sentinel_shift_sim", "alert_status"], "RED")

    def test_validate_release_schema_valid_and_corrupted(self):
        """Test validate_release_schema detects valid schema, anomalies, and invalid schemas."""
        valid_data = {
            "C_YEAR": ["2022", "2022"],
            "C_CASE": ["1001", "1002"],
            "C_SEV": ["1", "2"],
            "C_MNTH": ["01", "12"],
            "C_WDAY": ["1", "7"],
            "C_HOUR": ["08", "23"],
            "C_RCFG": ["01", "02"],
            "C_WTHR": ["1", "2"],
            "C_RSUR": ["1", "2"],
            "C_RALN": ["1", "2"],
            "C_TRAF": ["01", "18"],
            "V_ID": ["01", "01"],
            "V_TYPE": ["01", "07"],
            "P_ID": ["01", "01"],
            "P_USER": ["1", "2"],
        }
        df_valid = pd.DataFrame(valid_data)
        report_valid = validate_release_schema(df_valid)
        self.assertEqual(report_valid["status"], "valid")
        self.assertEqual(report_valid["error_counts"]["missing_mandatory_columns"], 0)
        self.assertEqual(report_valid["error_counts"]["null_values"], 0)
        self.assertEqual(report_valid["error_counts"]["corrupted_keys"], 0)
        self.assertEqual(report_valid["error_counts"]["out_of_domain_codes"], 0)

        # Corrupted input 1: Missing mandatory column -> invalid_schema
        df_missing = df_valid.drop(columns=["C_SEV"])
        report_missing = validate_release_schema(df_missing)
        self.assertEqual(report_missing["status"], "invalid_schema")
        self.assertIn("C_SEV", report_missing["missing_mandatory_columns"])

        # Corrupted input 2: Nulls, corrupted keys, out-of-domain codes -> anomalies_detected
        df_corrupt = df_valid.copy()
        df_corrupt.loc[0, "C_CASE"] = "0"  # Invalid case ID
        df_corrupt.loc[0, "C_WTHR"] = "99"  # Out-of-domain weather code
        df_corrupt.loc[1, "C_MNTH"] = None  # Null value
        report_corrupt = validate_release_schema(df_corrupt)
        self.assertEqual(report_corrupt["status"], "anomalies_detected")
        self.assertGreater(report_corrupt["error_counts"]["null_values"], 0)
        self.assertGreater(report_corrupt["error_counts"]["corrupted_keys"], 0)
        self.assertGreater(report_corrupt["error_counts"]["out_of_domain_codes"], 0)

    def test_ingest_new_release_cli_script_exists_and_runs(self):
        """Test that scripts/ingest_new_release.py exists, is executable, and runs."""
        import subprocess

        cli_path = ROOT.parent.parent / "scripts/ingest_new_release.py"
        if not cli_path.exists():
            cli_path = ROOT / "scripts/ingest_new_release.py"
        self.assertTrue(cli_path.exists(), f"Missing CLI at {cli_path}")

        # Run with --help
        res = subprocess.run([sys.executable, str(cli_path), "--help"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        self.assertIn("Prospective NCDB Microdata Ingestion", res.stdout)
        self.assertIn("--simulate-synthetic", res.stdout)
        self.assertIn("--input-file", res.stdout)


if __name__ == "__main__":
    unittest.main()
