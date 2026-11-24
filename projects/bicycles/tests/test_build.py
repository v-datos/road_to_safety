"""Protect the last successful bicycle build on a failed reconstruction."""
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import duckdb

from bicycle_collisions import build


class BuildTests(unittest.TestCase):
    def test_failed_build_preserves_existing_outputs(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "data").mkdir()
            source = root / "annual.csv"
            years = list(range(2010, 2022))
            with source.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=build.COLUMNS)
                writer.writeheader()
                for year in years:
                    writer.writerow({"C_YEAR": year, "C_CASE": "1", "C_SEV": "2",
                                     "V_ID": "01", "V_TYPE": "17", "P_ID": "01",
                                     "P_USER": "4", "P_ISEV": "2"})
            (root / "data/sources.json").write_text(json.dumps([{
                "id": "fixture", "path": source.name, "sha256": build.sha256(source),
                "first_year": 2010, "last_year": 2021, "selected_years": years,
            }]))
            output = root / "data/derived"
            with patch.object(build.Path, "cwd", return_value=root):
                build.main()
                before = {path.name: build.sha256(path) for path in output.iterdir()}
                with patch.object(build, "export", side_effect=OSError("export failed")):
                    with self.assertRaisesRegex(OSError, "export failed"):
                        build.main()
                source.unlink()
                with self.assertRaises(FileNotFoundError):
                    build.main()
            self.assertEqual({path.name: build.sha256(path) for path in output.iterdir()}, before)
            with duckdb.connect(str(output / "build.duckdb"), read_only=True) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM records").fetchone()[0], 12)
