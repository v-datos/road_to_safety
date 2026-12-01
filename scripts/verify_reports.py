"""Reconcile the public reports with versioned evidence from a clean checkout."""
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
TRUCKS = ROOT / "projects/trucks"
RTS = ROOT / "projects/road_to_safety"


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def verify_trucks():
    reports = TRUCKS / "reports"
    outputs = [reports / name for name in ("index.html", "canada-truck-collisions-1999-2021.html")]
    published = [path.read_bytes() for path in outputs]
    subprocess.run(["make", "report-trucks"], cwd=ROOT, check=True)
    assert all(path.read_bytes() == original for path, original in zip(outputs, published)), (
        "Rebuild and commit both Trucks HTML reports")
    html = outputs[0].read_text(encoding="utf-8")
    data = json.loads(re.search(r"^    const DATA = (.*);$", html, re.MULTILINE)[1])
    casualty_counts = read_csv(reports / "casualties/annual_group_counts.csv")
    pooled = read_csv(reports / "casualties/pooled_group_shares.csv")
    annual = read_csv(reports / "trends/annual_counts.csv")
    assert data["cas_counts"] == [r for r in casualty_counts if r["subset"] == "observed"]
    assert data["cas_pooled"] == [r for r in pooled if r["subset"] == "observed"]
    assert data["trends_annual"] == annual
    conditions = read_csv(reports / "conditions/category_fatal_shares.csv")
    assert data["cond_shares"] == [
        r for r in conditions if r["subset"] == "observed"
        and r["period"] in {"primary_2012_2021", "early_2012_2016", "late_2017_2021"}
    ]
    contributions = read_csv(reports / "decomposition/category_contributions.csv")
    assert data["decomp_cats"] == [
        r for r in contributions if (r["source"], r["scenario"], r["subset"])
        == ("active", "primary", "observed")
    ]
    assert data["vkt_annual"] == read_csv(reports / "tables/vkt_sensitivity_annual.csv")
    cohorts = read_csv(reports / "tables/vehicle_age_severity_cohorts.csv")
    assert data["age_cohorts"] == [r for r in cohorts if r["subset"] == "observed"]
    observed = {r["year"]: int(r["casualty_collisions"]) for r in annual
                if (r["group"], r["subset"]) == ("road_tractor", "observed")}
    assert f'{observed["2021"]:,} in 2021' in html
    subprocess.run(["node", str(ROOT / "scripts/verify_trucks_charts.cjs"), str(outputs[0])],
                   check=True)


def verify_rts():
    portfolio = RTS / "reports/portfolio"
    receipt = json.loads((portfolio / "verification.json").read_text())
    deliverables = ("index.html", "technical-report.html", "road-to-safety-policy-brief.pdf")
    assert set(receipt["deliverable_sha256"]) == {*deliverables, "road-to-safety-portfolio.zip"}
    for name, expected in receipt["deliverable_sha256"].items():
        assert sha256((portfolio / name).read_bytes()).hexdigest() == expected, name
    with ZipFile(portfolio / "road-to-safety-portfolio.zip") as bundle:
        assert sorted(bundle.namelist()) == sorted(deliverables)
        for name in deliverables:
            assert bundle.read(name) == (portfolio / name).read_bytes(), name
    html = (portfolio / "index.html").read_text(encoding="utf-8")
    evidence = json.loads(re.search(r'<script type="application/json" id="evidence">(.*?)</script>', html)[1])
    annual = read_csv(RTS / "data/reference/aggregate_national_annual_2024_vintage.csv")
    assert evidence["annual"] == [{key: int(value) for key, value in row.items()} for row in annual]
    geography = json.loads((RTS / "data/reference/geography/jurisdictions_2024.json").read_text())
    assert evidence["geography"] == geography
    operational = evidence["operational"]
    summary = read_csv(RTS / "reports/tables/corridor_pilot_summary.csv")
    counts = ("total_ksi_collisions", "snapped_within_50m_collisions", "ksi_on_same_year_segments",
              "cyclist_ksi_on_same_year_segments")
    assert [{key: row[key] for key in counts} for row in operational["corridor_summary"]] == [
        {key: int(row[key]) for key in counts} for row in summary
    ]
    drift = read_csv(RTS / "reports/tables/monitoring_annual_drift_summary.csv")
    checks = ("release", "alert_status", "calibration_status")
    assert [tuple(row[key] for key in checks) for row in operational["monitoring_drift"]] == [
        tuple(row[key] for key in checks) for row in drift
    ]


if __name__ == "__main__":
    verify_trucks()
    verify_rts()
    print("Public reports match their versioned evidence.")
