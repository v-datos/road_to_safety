import csv
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from bicycle_collisions.corridor_exposure_link import (
    compute_national_co_involved_lethality,
    compute_toronto_cyclist_exposure,
    run_corridor_exposure_link,
)

ROOT = Path(__file__).resolve().parents[1]
ROAD_TO_SAFETY_PARQUET = ROOT.parent / "road_to_safety/data/derived/corridor_pilot/segment_exposure_crashes.parquet"
BICYCLE_BUILD_DB = ROOT / "data/derived/build.duckdb"
FIXTURES_ONLY = os.environ.get("COLLISIONS_FIXTURES_ONLY") == "1"


class CorridorAndNotebooksTests(unittest.TestCase):
    def report_root(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "data").symlink_to(ROOT / "data", target_is_directory=True)
        return root

    def test_inconsistent_toronto_build_leaves_reports_untouched(self):
        workspace = Path(self.enterContext(TemporaryDirectory()))
        rts = workspace / "road_to_safety"
        root = workspace / "bicycles"
        pilot = rts / "data/derived/corridor_pilot"
        pilot.mkdir(parents=True)
        (pilot / "build.lock").touch()
        tables = rts / "reports/tables"
        tables.mkdir(parents=True)
        parquet = pilot / "segment_exposure_crashes.parquet"
        summary = tables / "corridor_pilot_summary.csv"
        sensitivity = tables / "toronto_matched_year_corridor_sensitivity.csv"
        paths = (
            parquet, summary, sensitivity, tables / "corridor_pilot_by_road_class.csv",
            tables / "corridor_pilot_top_corridors.csv", tables / "toronto_exposure_annual_coverage.csv",
        )
        original = b"cyclist_ksi_on_same_year_segments\n63\n"
        for path in paths:
            path.write_bytes(original)
        digests = {path.relative_to(rts).as_posix(): sha256(original).hexdigest() for path in paths}
        manifest = pilot / "manifest.json"
        manifest.write_text(json.dumps({"artifact_sha256": digests}))

        report = root / "reports/tables/toronto_cyclist_corridor_exposure_by_class.csv"
        report.parent.mkdir(parents=True)
        report.write_bytes(b"previous report")

        for path in (parquet, summary, sensitivity):
            with self.subTest(path=path.name):
                path.write_bytes(original.replace(b"63", b"62"))
                with self.assertRaisesRegex(ValueError, f"checksum mismatch: .*{path.name}"):
                    run_corridor_exposure_link(root, rts)
                path.write_bytes(original)
        summary.unlink()
        with self.assertRaisesRegex(ValueError, "Missing Toronto corridor artifact: .*corridor_pilot_summary.csv"):
            run_corridor_exposure_link(root, rts)
        summary.write_bytes(original)
        manifest.write_text("{}")
        with self.assertRaisesRegex(ValueError, "manifest has no artifact checksums"):
            run_corridor_exposure_link(root, rts)

        self.assertEqual(report.read_bytes(), b"previous report")
        self.assertEqual(list((root / "reports").rglob("*.*")), [report])

    def test_query_ranks_tied_corridors_and_preserves_unmonitored_collisions(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        parquet = root / "segments.parquet"
        pilot = root / "classes.csv"
        pilot.write_text("road_class,eb_expected_ksi_per_100m_vkt\nLocal,3\n")
        with duckdb.connect() as con:
            con.execute("""
                COPY (
                    SELECT name AS LINEAR_NAME_FULL, class AS FEATURE_CODE_DESC, measured AS has_aadt,
                        km AS length_km, vkt AS exposure_100m_vkt, cyclists AS cyclist_ksi_crashes,
                        cyclists AS ksi_crashes, cyclists AS vru_ksi_crashes, cyclists AS eb_expected_crashes,
                        0 AS fatal_crashes, 0 AS pedestrian_ksi_crashes, 0 AS heavy_truck_ksi_crashes,
                        20000 AS aadt
                    FROM (VALUES ('Beta', 'Local', true, 2, 1.0, 3), ('Alpha', 'Local', true, 2, 1.0, 3),
                                 ('College St', 'Major Arterial', false, 1, NULL, 5),
                                 ('Short', 'Local', true, 1.9999, 0.5, 6))
                         AS rows(name, class, measured, km, vkt, cyclists)
                ) TO ? (FORMAT PARQUET)
            """, [str(parquet)])
        classes, corridors = compute_toronto_cyclist_exposure(parquet, pilot)
        by_name = {r["LINEAR_NAME_FULL"]: r for r in corridors}
        self.assertEqual(by_name["Alpha"]["rank_by_cyclist_rate"], 1)
        self.assertEqual(by_name["Beta"]["rank_by_cyclist_rate"], 2)
        self.assertEqual(by_name["Alpha"]["cyclist_ksi_per_100m_vkt"], 3.0)
        self.assertNotIn("Short", by_name)
        self.assertIsNone(by_name["College St"]["cyclist_ksi_per_100m_vkt"])
        self.assertEqual(sum(r["network_cyclist_ksi_crashes"] for r in classes), 17)

    @unittest.skipUnless(
        not FIXTURES_ONLY and ROAD_TO_SAFETY_PARQUET.exists() and BICYCLE_BUILD_DB.exists(),
        "Requires derived segment_exposure_crashes.parquet and build.duckdb",
    )
    def test_corridor_exposure_tables_and_figure_exist_and_reconcile(self):
        root = self.report_root()
        summary = run_corridor_exposure_link(root)
        class_csv = root / "reports/tables/toronto_cyclist_corridor_exposure_by_class.csv"
        corridors_csv = root / "reports/tables/toronto_top_cyclist_ksi_corridors.csv"
        fig_png = root / "reports/figures/cyclist_corridor_exposure_synthesis.png"

        self.assertTrue(class_csv.exists())
        self.assertTrue(corridors_csv.exists())
        self.assertTrue(fig_png.exists())
        self.assertGreater(fig_png.stat().st_size, 50_000)
        self.assertEqual(fig_png.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

        with class_csv.open() as stream:
            class_rows = list(csv.DictReader(stream))
        by_class = {r["road_class"]: r for r in class_rows}
        for required_class in ["Major Arterial", "Minor Arterial", "Collector", "Local", "Expressway"]:
            self.assertIn(required_class, by_class)

        self.assertAlmostEqual(float(by_class["Major Arterial"]["cyclist_ksi_per_100m_vkt"]), 0.459, places=3)
        self.assertAlmostEqual(float(by_class["Major Arterial"]["cyclist_ksi_per_km"]), 0.611, places=3)
        self.assertAlmostEqual(float(by_class["Minor Arterial"]["cyclist_ksi_per_100m_vkt"]), 0.688, places=3)
        self.assertAlmostEqual(float(by_class["Minor Arterial"]["cyclist_ksi_per_km"]), 0.449, places=3)
        self.assertEqual(sum(int(r["cyclist_ksi_crashes"]) for r in class_rows), 456)
        self.assertEqual(sum(int(r["network_cyclist_ksi_crashes"]) for r in class_rows), 830)

        with corridors_csv.open() as stream:
            corridor_rows = list(csv.DictReader(stream))
        top15_by_count = [
            r for r in corridor_rows if r["rank_by_cyclist_ksi"] and int(r["rank_by_cyclist_ksi"]) <= 15
        ]
        top15_by_rate = [
            r for r in corridor_rows if r["rank_by_cyclist_rate"] and int(r["rank_by_cyclist_rate"]) <= 15
        ]
        self.assertEqual(len(top15_by_count), 15)
        self.assertEqual(len(top15_by_rate), 15)

        names = {r["LINEAR_NAME_FULL"] for r in corridor_rows}
        self.assertTrue({"Bloor St W", "Spadina Ave", "College St"} <= names)

        self.assertEqual(summary["toronto_corridor_exposure"]["same_year_cyclist_ksi_crashes"], 63)
        self.assertEqual(summary["national_ncdb_synthesis"]["unique_bicycle_collisions_2010_2021"], 68687)
        self.assertAlmostEqual(
            summary["national_ncdb_synthesis"]["light_duty_co_involvement_share_pct"], 89.82, places=2
        )
        self.assertAlmostEqual(
            summary["national_typology_model_bicyclist"]["test_2020_2021_m0_roc_auc"], 0.6810, places=4
        )
        self.assertAlmostEqual(
            summary["national_typology_model_bicyclist"]["test_2020_2021_m2_roc_auc"], 0.7576, places=4
        )

    @unittest.skipUnless(
        not FIXTURES_ONLY and BICYCLE_BUILD_DB.exists(),
        "Requires derived build.duckdb",
    )
    def test_national_co_involved_lethality_multipliers(self):
        rows = compute_national_co_involved_lethality(ROOT)
        by_group = {r["vehicle_group"]: r for r in rows}
        self.assertEqual(by_group["Light-duty vehicle"]["collisions"], 61698)
        self.assertAlmostEqual(by_group["Light-duty vehicle"]["fatality_rate_pct"], 0.708, places=3)
        self.assertEqual(by_group["Heavy unit truck"]["collisions"], 1102)
        self.assertEqual(by_group["Heavy unit truck"]["fatal_collisions"], 84)
        self.assertGreater(by_group["Heavy unit truck"]["lethality_multiplier_vs_light_duty"], 10.0)
        self.assertEqual(by_group["Road tractor"]["collisions"], 307)
        self.assertEqual(by_group["Road tractor"]["fatal_collisions"], 41)
        self.assertGreater(by_group["Road tractor"]["lethality_multiplier_vs_light_duty"], 18.0)

    @unittest.skipUnless(
        not FIXTURES_ONLY and ROAD_TO_SAFETY_PARQUET.exists() and BICYCLE_BUILD_DB.exists(),
        "Requires derived segment_exposure_crashes.parquet and build.duckdb",
    )
    def test_corridor_exposure_deterministic_tie_breaking_and_order_stability(self):
        root = self.report_root()
        corridors_csv = root / "reports/tables/toronto_top_cyclist_ksi_corridors.csv"
        class_csv = root / "reports/tables/toronto_cyclist_corridor_exposure_by_class.csv"

        # Run 1
        run_corridor_exposure_link(root)
        content_corr_1 = corridors_csv.read_bytes()
        content_class_1 = class_csv.read_bytes()

        # Run 2
        run_corridor_exposure_link(root)
        content_corr_2 = corridors_csv.read_bytes()
        content_class_2 = class_csv.read_bytes()

        self.assertEqual(content_corr_1, content_corr_2, "Corridors table output is not bit-for-bit deterministic across runs")
        self.assertEqual(content_class_1, content_class_2, "Class table output is not bit-for-bit deterministic across runs")

        # Verify no hardcoded machine paths in corridor_rows
        with corridors_csv.open() as stream:
            corr_rows = list(csv.DictReader(stream))
        for r in corr_rows:
            for v in r.values():
                self.assertNotIn("/Applications/miniconda3", str(v))

        # Check deterministic tie-breaking: each rank column has unique values per partition
        ranks_ksi = [int(r["rank_by_cyclist_ksi"]) for r in corr_rows if r["rank_by_cyclist_ksi"]]
        self.assertEqual(len(ranks_ksi), len(set(ranks_ksi)), "Ties in rank_by_cyclist_ksi must be deterministically resolved")
        ranks_rate = [int(r["rank_by_cyclist_rate"]) for r in corr_rows if r["rank_by_cyclist_rate"]]
        self.assertEqual(len(ranks_rate), len(set(ranks_rate)), "Ties in rank_by_cyclist_rate must be deterministically resolved")

    def test_three_companion_notebooks_exist_and_have_executed_outputs(self):
        expected_notebooks = [
            "01_bicycle_dataset_and_online_validation.ipynb",
            "02_bicyclist_casualty_and_condition_trends.ipynb",
            "03_corridor_exposure_and_vru_synthesis.ipynb",
        ]
        for nb_name in expected_notebooks:
            nb_path = ROOT / "notebooks" / nb_name
            self.assertTrue(nb_path.exists(), f"Missing notebook: {nb_name}")
            nb = json.loads(nb_path.read_text())
            self.assertEqual(nb.get("nbformat"), 4)
            code_cells = [c for c in nb.get("cells", []) if c.get("cell_type") == "code"]
            self.assertGreaterEqual(len(code_cells), 3)
            for idx, cell in enumerate(code_cells, 1):
                self.assertIsNotNone(cell.get("execution_count"), f"{nb_name} code cell {idx} unexecuted")
                outputs = cell.get("outputs", [])
                self.assertGreater(len(outputs), 0, f"{nb_name} code cell {idx} has no outputs")
                text = "".join("".join(o.get("text", [])) for o in outputs)
                self.assertGreater(len(text.strip()), 20, f"{nb_name} code cell {idx} output too short")


if __name__ == "__main__":
    unittest.main()
