"""Phase 1: Corridor-Level Pilot Linkage (Spatial + Exposure-Proxy Screening) & Crash/VKT Modeling.

Links City of Toronto Killed or Seriously Injured (KSI) collisions (2006-2023) to Toronto
Centreline road segments and Short-Term Volume Count (SVC) AADT exposure studies to
estimate exposure-proxy screening rates (Crash / 100M VKT), Poisson/Negative Binomial
Safety Performance Functions (SPFs), and Empirical Bayes (EB) corridor risk rankings.
Also profiles Province of Quebec MTQ highway AADT sections as a provincial exposure comparator.

Exposure Denominator Qualification & FHWA Traffic Monitoring Guide Caveats:
    The exposure denominator (exposure_100m_vkt) represents an AADT-proxy screening estimate
    rather than true continuous longitudinal travel exposure. Under FHWA Traffic Monitoring
    Guide standards, short-duration (median 72-hour) traffic volume counts are extrapolated to
    annual averages without municipal seasonal or day-of-week adjustment factors. Sensitivity analyses compare exposure scenarios using different traffic count windows.

Run from the project root:
    MPLCONFIGDIR=/tmp/mpl .venv/bin/python -m road_to_safety.corridor_pilot
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import duckdb
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import gammaln
from scipy.stats import spearmanr

ROAD_CLASSES = {
    "Major Arterial",
    "Minor Arterial",
    "Collector",
    "Local",
    "Expressway",
    "Expressway Ramp",
    "Major Arterial Ramp",
    "Laneway",
    "Collector Ramp",
    "Minor Arterial Ramp",
    "Other Ramp",
    "Access Road",
    "Busway",
    "Pending",
    "Other",
}

MAIN_ROAD_CLASSES = [
    "Expressway",
    "Major Arterial",
    "Minor Arterial",
    "Collector",
    "Local",
]

LAT0_RAD = np.deg2rad(43.70)
M_PER_DEG_LAT = 111132.92 - 559.82 * np.cos(2.0 * LAT0_RAD) + 1.175 * np.cos(4.0 * LAT0_RAD)
M_PER_DEG_LON = 111412.84 * np.cos(LAT0_RAD) - 93.5 * np.cos(3.0 * LAT0_RAD)
STUDY_START, STUDY_END = 2006, 2023
STUDY_YEARS = range(STUDY_START, STUDY_END + 1)
STUDY_DAYS = (datetime(STUDY_END + 1, 1, 1) - datetime(STUDY_START, 1, 1)).days


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def to_xy_meters(lon: np.ndarray | float, lat: np.ndarray | float) -> tuple[np.ndarray, np.ndarray]:
    """Project WGS84 lon/lat to local tangent plane meters centered at Toronto."""
    x = (np.asarray(lon, dtype=float) - (-79.40)) * M_PER_DEG_LON
    y = (np.asarray(lat, dtype=float) - 43.70) * M_PER_DEG_LAT
    return x, y


def normalize_street_name(name: str) -> str:
    """Normalize street names for hybrid spatial + lexical road matching."""
    if pd.isna(name) or not name:
        return ""
    s = str(name).upper().strip()
    s = re.sub(r"[^A-Z0-9 ]+", " ", s)
    replacements = {
        " AVENUE": " AVE",
        " STREET": " ST",
        " ROAD": " RD",
        " DRIVE": " DR",
        " BOULEVARD": " BLVD",
        " PARKWAY": " PKWY",
        " CRESCENT": " CRES",
        " COURT": " CRT",
        " PLACE": " PL",
        " TERRACE": " TER",
        " TRAIL": " TRL",
        " HIGHWAY": " HWY",
        " EAST": " E",
        " WEST": " W",
        " NORTH": " N",
        " SOUTH": " S",
    }
    for old, new in replacements.items():
        if s.endswith(old):
            s = s[: -len(old)] + new
        s = s.replace(old + " ", new + " ")
    return re.sub(r"\s+", " ", s).strip()


def extract_segment_geometry(roads: pd.DataFrame):
    """Parse GeoJSON polylines and compute metric lengths and centroids."""
    seg_Polylines = []
    seg_lengths_m = np.zeros(len(roads), dtype=float)
    centroid_lon = np.zeros(len(roads), dtype=float)
    centroid_lat = np.zeros(len(roads), dtype=float)

    for idx, geom_str in enumerate(roads["geometry"]):
        g = json.loads(geom_str)
        lines = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"]
        total_len = 0.0
        seg_chunks = []
        all_lons, all_lats = [], []
        for line in lines:
            arr = np.asarray(line, dtype=float)
            all_lons.extend(arr[:, 0])
            all_lats.extend(arr[:, 1])
            xs, ys = to_xy_meters(arr[:, 0], arr[:, 1])
            dx = np.diff(xs)
            dy = np.diff(ys)
            d = np.hypot(dx, dy)
            total_len += float(d.sum())
            seg_chunks.append((xs, ys))
        seg_lengths_m[idx] = max(total_len, 1.0)
        seg_Polylines.append(seg_chunks)
        centroid_lon[idx] = float(np.mean(all_lons)) if all_lons else np.nan
        centroid_lat[idx] = float(np.mean(all_lats)) if all_lats else np.nan

    return seg_lengths_m, centroid_lon, centroid_lat, seg_Polylines


def segment_grid(polylines, cell_size):
    """Index line-edge bounding boxes without limiting the candidate count."""
    grid = defaultdict(set)
    for segment, chunks in enumerate(polylines):
        for xs, ys in chunks:
            xi, yi = np.floor(xs / cell_size).astype(int), np.floor(ys / cell_size).astype(int)
            for x1, x2, y1, y2 in zip(xi[:-1], xi[1:], yi[:-1], yi[1:]):
                for x in range(min(x1, x2), max(x1, x2) + 1):
                    for y in range(min(y1, y2), max(y1, y2) + 1):
                        grid[x, y].add(segment)
    return grid


def point_to_polyline_dist(px: float, py: float, chunks: list[tuple[np.ndarray, np.ndarray]]) -> float:
    """Compute exact perpendicular distance (meters) from point (px, py) to polyline chunks."""
    best = float("inf")
    for xs, ys in chunks:
        x1, y1 = xs[:-1], ys[:-1]
        x2, y2 = xs[1:], ys[1:]
        dx = x2 - x1
        dy = y2 - y1
        denom = dx * dx + dy * dy
        t = np.where(denom > 1e-12, ((px - x1) * dx + (py - y1) * dy) / np.where(denom > 1e-12, denom, 1.0), 0.0)
        t = np.clip(t, 0.0, 1.0)
        proj_x = x1 + t * dx
        proj_y = y1 + t * dy
        dist = float(np.min(np.hypot(px - proj_x, py - proj_y)))
        if dist < best:
            best = dist
    return best


def collapse_ksi_events(ksi_df: pd.DataFrame) -> pd.DataFrame:
    """Collapse person-level Toronto KSI records to unique collision events."""
    yes = lambda s: s.astype(str).str.upper().str.strip().isin({"YES", "TRUE", "1"})
    agg = ksi_df.groupby("collision_id", sort=False).agg(
        accdate=("accdate", "first"),
        stname1=("stname1", "first"),
        stname2=("stname2", "first"),
        road_class=("road_class", "first"),
        acclass=("acclass", "first"),
        accloc=("accloc", "first"),
        traffictl=("traffictl", "first"),
        light=("light", "first"),
        rdsfcond=("rdsfcond", "first"),
        longitude=("longitude", "first"),
        latitude=("latitude", "first"),
        neighbourhood=("neighbourhood", "first"),
        person_rows=("_id", "size"),
        has_pedestrian=("pedestrian", lambda s: bool(yes(s).any())),
        has_cyclist=("cyclist", lambda s: bool(yes(s).any())),
        has_motorcyclist=("motorcyclist", lambda s: bool(yes(s).any())),
        has_heavy_truck=("heavy_truck", lambda s: bool(yes(s).any())),
        has_aggressive=("aggressive", lambda s: bool(yes(s).any())),
        has_red_light=("red_light", lambda s: bool(yes(s).any())),
    ).reset_index()
    agg["year"] = pd.to_datetime(agg["accdate"], errors="coerce").dt.year.astype(int)
    agg["is_fatal"] = agg["acclass"].eq("Fatal Injury").astype(int)
    agg["has_vru"] = (agg["has_pedestrian"] | agg["has_cyclist"] | agg["has_motorcyclist"]).astype(int)
    return agg


def snap_collisions_to_segments(
    events: pd.DataFrame,
    roads: pd.DataFrame,
    polylines: list,
    max_dist_m: float = 50.0,
) -> pd.DataFrame:
    """Snap KSI events to nearest Centreline road segment using hybrid spatial + street name matching."""
    lon = pd.to_numeric(events["longitude"], errors="coerce").to_numpy()
    lat = pd.to_numeric(events["latitude"], errors="coerce").to_numpy()
    valid = np.isfinite(lon) & np.isfinite(lat)
    ex, ey = to_xy_meters(np.where(valid, lon, -79.40), np.where(valid, lat, 43.70))

    road_norm_full = roads["LINEAR_NAME_FULL"].map(normalize_street_name).to_numpy()
    road_norm_base = roads["LINEAR_NAME"].map(normalize_street_name).to_numpy()
    road_cls = roads["FEATURE_CODE_DESC"].to_numpy()
    road_ids = roads["CENTRELINE_ID"].to_numpy()

    st1_norm = events["stname1"].map(normalize_street_name).to_numpy()
    st2_norm = events["stname2"].map(normalize_street_name).to_numpy()
    ev_rclass = events["road_class"].to_numpy()

    cell_size = 100.0
    grid = segment_grid(polylines, cell_size)
    matched_cid = []
    matched_dist = []
    match_type = []

    for i in range(len(events)):
        if not valid[i]:
            matched_cid.append(None)
            matched_dist.append(np.nan)
            match_type.append("missing_coordinates")
            continue

        px, py = float(ex[i]), float(ey[i])
        left, bottom = np.floor((np.array([px, py]) - max_dist_m) / cell_size).astype(int)
        right, top = np.floor((np.array([px, py]) + max_dist_m) / cell_size).astype(int)
        candidates = set()
        for x in range(left, right + 1):
            for y in range(bottom, top + 1):
                candidates.update(grid.get((x, y), ()))

        street_names = {st1_norm[i], st2_norm[i]} - {""}
        # Remove civic numbers while preserving numeric street names such as "1 ST".
        street_names |= {re.sub(r"^\d+[A-Z]? (?=[A-Z]+ .+)", "", name) for name in street_names}
        matches = []
        for segment in candidates:
            distance = point_to_polyline_dist(px, py, polylines[segment])
            if distance > max_dist_m:
                continue
            street_tier = 2
            if road_norm_full[segment] in street_names:
                street_tier = 0
            elif road_norm_base[segment] in street_names:
                street_tier = 1
            class_agrees = street_tier < 2 and ev_rclass[i] == road_cls[segment]
            matches.append((street_tier, distance - 2.0 * class_agrees, distance, road_ids[segment]))

        if matches:
            street_tier, _, distance, centreline_id = min(matches)
            matched_cid.append(centreline_id)
            matched_dist.append(round(distance, 3))
            match_type.append("spatial_and_name" if street_tier < 2 else "spatial_only")
        else:
            matched_cid.append(None)
            matched_dist.append(np.nan)
            match_type.append("outside_50m_buffer")

    out = events.copy()
    out["matched_centreline_id"] = matched_cid
    out["snap_distance_m"] = matched_dist
    out["match_quality"] = match_type
    return out


def valid_traffic_counts(svc_df: pd.DataFrame) -> pd.DataFrame:
    df = svc_df.assign(
        duration_h=pd.to_numeric(svc_df["count_duration"], errors="coerce"),
        daily_vol=pd.to_numeric(svc_df["avg_daily_vol"], errors="coerce"),
        year=pd.to_datetime(svc_df["count_date_start"], errors="coerce").dt.year,
        end_year=pd.to_datetime(svc_df["count_date_end"], errors="coerce").dt.year,
    )
    valid = df[df["daily_vol"].gt(0) & df["duration_h"].ge(24) & df["year"].notna()].copy()
    if valid["count_id"].duplicated().any():
        raise ValueError("Duplicate traffic count IDs")
    return valid


def counts_in_collision_window(counts: pd.DataFrame) -> pd.DataFrame:
    return counts[counts["year"].between(STUDY_START, STUDY_END)
                  & counts["end_year"].between(STUDY_START, STUDY_END)]


def aggregate_exposure_studies(svc_df: pd.DataFrame) -> pd.DataFrame:
    """Aggregate Toronto short-term traffic volume studies to unique Centreline road segments."""
    df = valid_traffic_counts(svc_df)
    df["wkdy_vol"] = pd.to_numeric(df["avg_weekday_daily_vol"], errors="coerce")
    df["wknd_vol"] = pd.to_numeric(df["avg_weekend_daily_vol"], errors="coerce")
    df["speed"] = pd.to_numeric(df["avg_speed"], errors="coerce")
    df["speed_85"] = pd.to_numeric(df["avg_85th_percentile_speed"], errors="coerce")
    df["heavy_pct"] = pd.to_numeric(df["avg_heavy_pct"], errors="coerce")
    grouped = df.groupby("centreline_id", sort=False).agg(
        count_studies=("count_id", "size"),
        min_study_year=("year", "min"),
        max_study_year=("year", "max"),
        aadt=("daily_vol", "mean"),
        median_aadt=("daily_vol", "median"),
        weekday_vol=("wkdy_vol", "mean"),
        weekend_vol=("wknd_vol", "mean"),
        avg_speed_kmh=("speed", "mean"),
        avg_85th_speed_kmh=("speed_85", "mean"),
        avg_heavy_pct=("heavy_pct", "mean"),
    ).reset_index()
    return grouped


def audit_exposure_studies(svc_df: pd.DataFrame, tables_dir: Path | None = None) -> pd.DataFrame:
    """Audit short-duration traffic volume studies, segment temporal coverage, and duration.

    Evaluates study year span, post-2023 counts, segments observed only post-2023,
    single-year vs multi-year counts, and median duration under FHWA Traffic
    Monitoring Guide caveats.
    """
    valid = valid_traffic_counts(svc_df)

    study_year_min = int(valid["year"].min())
    study_year_max = int(valid["year"].max())
    total_valid_studies = int(len(valid))
    studies_post_2023 = int((valid["year"] > 2023).sum())
    in_window = counts_in_collision_window(valid)
    studies_window_2006_2023 = len(in_window)
    studies_pre_2006 = int((valid["year"] < 2006).sum())

    seg_stats = valid.groupby("centreline_id", sort=False)["year"].agg(
        min_year="min",
        max_year="max",
        n_years="nunique",
        n_studies="size",
    )
    total_monitored_segments = int(len(seg_stats))
    segs_only_post_2023 = int((seg_stats["min_year"] > 2023).sum())
    segs_single_year = int((seg_stats["n_years"] == 1).sum())
    segs_multi_year = int((seg_stats["n_years"] >= 2).sum())
    median_duration_h = float(valid["duration_h"].median())

    rows = [
        {"metric": "study_year_min", "value": study_year_min, "notes": "Earliest valid short-duration traffic count year"},
        {"metric": "study_year_max", "value": study_year_max, "notes": "Latest valid short-duration traffic count year"},
        {"metric": "study_year_span", "value": f"{study_year_min}-{study_year_max}", "notes": "Overall calendar year span of short-term volume count studies"},
        {"metric": "total_volume_studies", "value": total_valid_studies, "notes": "Total valid traffic volume studies (count_duration >= 24h and avg_daily_vol > 0)"},
        {"metric": "studies_post_2023", "value": studies_post_2023, "notes": "Studies conducted post-2023 (after 2006-2023 collision observation window)"},
        {"metric": "studies_window_2006_2023", "value": studies_window_2006_2023, "notes": "Studies conducted strictly within 2006-2023 collision period"},
        {"metric": "studies_pre_2006", "value": studies_pre_2006, "notes": "Studies conducted prior to 2006"},
        {"metric": "monitored_segments_total", "value": total_monitored_segments, "notes": "Unique Centreline road segments with >= 1 valid count study"},
        {"metric": "segments_with_studies_only_post_2023", "value": segs_only_post_2023, "notes": "Segments whose count studies occurred exclusively after 2023"},
        {"metric": "segments_with_single_year_count", "value": segs_single_year, "notes": f"Segments with traffic counts observed in only 1 calendar year ({segs_single_year / total_monitored_segments * 100:.1f}%)"},
        {"metric": "segments_with_multi_year_counts", "value": segs_multi_year, "notes": f"Segments with traffic counts observed in >= 2 distinct calendar years ({segs_multi_year / total_monitored_segments * 100:.1f}%)"},
        {"metric": "median_study_duration_hours", "value": median_duration_h, "notes": "Median duration of short-term count studies (typically 72h / 3 days)"},
        {"metric": "window_segments", "value": in_window["centreline_id"].nunique(), "notes": "Segments with a count beginning and ending in 2006–2023"},
        {"metric": "window_cross_year_studies", "value": int(in_window["year"].ne(in_window["end_year"]).sum()), "notes": "Excluded from the same-year sensitivity"},
        {"metric": "exposure_screening_proxy_caveat", "value": "AADT-proxy exposure screening estimate", "notes": "FHWA TMG caveat: short-duration 72h counts without seasonal adjustment factors; screening proxy only"},
    ]
    audit_df = pd.DataFrame(rows)
    if tables_dir is not None:
        tables_dir.mkdir(parents=True, exist_ok=True)
        audit_df.to_csv(tables_dir / "toronto_exposure_study_audit.csv", index=False)
    return audit_df


def analyze_exposure_ranking_sensitivity(
    roads_base: pd.DataFrame,
    svc_raw: pd.DataFrame,
    tables_dir: Path | None = None,
) -> tuple[pd.DataFrame, dict]:
    """Compare corridor rankings and EB priority ranks under 3 exposure specifications.

    Specifications evaluated:
        a) All dates: all valid short-duration studies extrapolated as a comparison
        b) Collision-window constrained: only traffic studies within 2006-2023
        c) Multi-year coverage: in-window segments with counts in >= 2 different start years

    Computes Spearman rank correlations between primary and constrained rankings.
    """
    valid_all = valid_traffic_counts(svc_raw)

    # Spec B: studies strictly within 2006-2023
    valid_window = counts_in_collision_window(valid_all)

    # Spec C: studies on segments with counts in >= 2 distinct calendar years
    seg_years = valid_window.groupby("centreline_id", sort=False)["year"].nunique()
    multi_year_cids = set(seg_years[seg_years >= 2].index)
    valid_multi = valid_window[valid_window["centreline_id"].isin(multi_year_cids)].copy()

    def _summarize_spec(valid_sub: pd.DataFrame):
        exp_seg = aggregate_exposure_studies(valid_sub).rename(columns={"centreline_id": "CENTRELINE_ID"})
        m = roads_base.merge(exp_seg, on="CENTRELINE_ID", how="left")
        m["has_aadt"] = m["aadt"].notna() & m["aadt"].gt(0)
        m["annual_vkt"] = np.where(m["has_aadt"], m["aadt"] * 365.25 * m["length_km"], np.nan)
        m["exposure_100m_vkt"] = m["aadt"] * m["length_km"] * STUDY_DAYS / 1e8

        modeled, _, _ = fit_poisson_and_nb2_spf(m)
        m = m.merge(modeled[["CENTRELINE_ID", "eb_expected_crashes"]], on="CENTRELINE_ID", how="left")
        exp_only = m[m["has_aadt"]].copy()

        corr = exp_only.groupby(["LINEAR_NAME_FULL", "FEATURE_CODE_DESC"], sort=False).agg(
            monitored_segments=("CENTRELINE_ID", "size"),
            monitored_length_km=("length_km", "sum"),
            mean_aadt=("aadt", "mean"),
            cumulative_100m_vkt=("exposure_100m_vkt", "sum"),
            ksi_crashes=("ksi_crashes", "sum"),
            fatal_crashes=("fatal_crashes", "sum"),
            vru_ksi_crashes=("vru_ksi_crashes", "sum"),
            eb_expected_ksi=("eb_expected_crashes", "sum"),
        ).reset_index()
        corr = corr[
            corr["monitored_length_km"].ge(2.0)
            & corr["cumulative_100m_vkt"].ge(0.50)
            & corr["LINEAR_NAME_FULL"].ne("")
        ].copy()
        corr["corridor_name"] = corr["LINEAR_NAME_FULL"] + " (" + corr["FEATURE_CODE_DESC"] + ")"
        corr["observed_ksi_per_100m_vkt"] = corr["ksi_crashes"] / corr["cumulative_100m_vkt"]
        corr["eb_ksi_per_100m_vkt"] = corr["eb_expected_ksi"] / corr["cumulative_100m_vkt"]

        corr = corr.sort_values(
            ["eb_ksi_per_100m_vkt", "observed_ksi_per_100m_vkt", "corridor_name"],
            ascending=[False, False, True],
        ).reset_index(drop=True)
        corr["rank_eb"] = np.arange(1, len(corr) + 1)

        corr_obs = corr.sort_values(
            ["observed_ksi_per_100m_vkt", "eb_ksi_per_100m_vkt", "corridor_name"],
            ascending=[False, False, True],
        ).reset_index(drop=True)
        corr_obs["rank_obs"] = np.arange(1, len(corr_obs) + 1)
        corr = corr.merge(corr_obs[["corridor_name", "rank_obs"]], on="corridor_name", how="left")
        return corr

    corr_a = _summarize_spec(valid_all)
    corr_b = _summarize_spec(valid_window)
    corr_c = _summarize_spec(valid_multi)

    # Compute Spearman rank correlations on common corridors
    ab = corr_a.merge(corr_b, on="corridor_name", suffixes=("_a", "_b"))
    rho_eb_ab, p_eb_ab = spearmanr(ab["rank_eb_a"], ab["rank_eb_b"])
    rho_obs_ab, p_obs_ab = spearmanr(ab["rank_obs_a"], ab["rank_obs_b"])

    ac = corr_a.merge(corr_c, on="corridor_name", suffixes=("_a", "_c"))
    rho_eb_ac, p_eb_ac = spearmanr(ac["rank_eb_a"], ac["rank_eb_c"])
    rho_obs_ac, p_obs_ac = spearmanr(ac["rank_obs_a"], ac["rank_obs_c"])

    sensitivity_df = corr_a[[
        "corridor_name", "LINEAR_NAME_FULL", "FEATURE_CODE_DESC",
        "monitored_segments", "monitored_length_km", "cumulative_100m_vkt",
        "ksi_crashes", "eb_ksi_per_100m_vkt", "observed_ksi_per_100m_vkt",
        "rank_eb", "rank_obs",
    ]].rename(columns={
        "monitored_segments": "primary_monitored_segments",
        "monitored_length_km": "primary_monitored_length_km",
        "cumulative_100m_vkt": "primary_cumulative_100m_vkt",
        "ksi_crashes": "primary_ksi_crashes",
        "eb_ksi_per_100m_vkt": "primary_eb_ksi_per_100m_vkt",
        "observed_ksi_per_100m_vkt": "primary_observed_ksi_per_100m_vkt",
        "rank_eb": "primary_eb_rank",
        "rank_obs": "primary_observed_rank",
    })

    sensitivity_df = sensitivity_df.merge(
        corr_b[[
            "corridor_name", "monitored_segments", "monitored_length_km", "cumulative_100m_vkt",
            "eb_ksi_per_100m_vkt", "observed_ksi_per_100m_vkt", "rank_eb", "rank_obs"
        ]].rename(columns={
            "monitored_segments": "window_constrained_monitored_segments",
            "monitored_length_km": "window_constrained_monitored_length_km",
            "cumulative_100m_vkt": "window_constrained_cumulative_100m_vkt",
            "eb_ksi_per_100m_vkt": "window_constrained_eb_ksi_per_100m_vkt",
            "observed_ksi_per_100m_vkt": "window_constrained_observed_ksi_per_100m_vkt",
            "rank_eb": "window_constrained_eb_rank",
            "rank_obs": "window_constrained_observed_rank",
        }),
        on="corridor_name",
        how="outer",
    )

    sensitivity_df = sensitivity_df.merge(
        corr_c[[
            "corridor_name", "monitored_segments", "monitored_length_km", "cumulative_100m_vkt",
            "eb_ksi_per_100m_vkt", "observed_ksi_per_100m_vkt", "rank_eb", "rank_obs"
        ]].rename(columns={
            "monitored_segments": "multi_year_monitored_segments",
            "monitored_length_km": "multi_year_monitored_length_km",
            "cumulative_100m_vkt": "multi_year_cumulative_100m_vkt",
            "eb_ksi_per_100m_vkt": "multi_year_eb_ksi_per_100m_vkt",
            "observed_ksi_per_100m_vkt": "multi_year_observed_ksi_per_100m_vkt",
            "rank_eb": "multi_year_eb_rank",
            "rank_obs": "multi_year_observed_rank",
        }),
        on="corridor_name",
        how="outer",
    )

    sensitivity_df = sensitivity_df.rename(columns=lambda c: c.replace("primary_", "all_dates_"))
    sensitivity_df["spearman_rho_eb_all_dates_vs_window_constrained"] = round(float(rho_eb_ab), 4)
    sensitivity_df["spearman_rho_obs_all_dates_vs_window_constrained"] = round(float(rho_obs_ab), 4)
    sensitivity_df["spearman_rho_eb_all_dates_vs_multi_year"] = round(float(rho_eb_ac), 4)
    sensitivity_df["spearman_rho_obs_all_dates_vs_multi_year"] = round(float(rho_obs_ac), 4)

    sensitivity_df = sensitivity_df.sort_values(
        ["all_dates_eb_rank", "corridor_name"], ascending=[True, True]
    ).reset_index(drop=True)

    if tables_dir is not None:
        tables_dir.mkdir(parents=True, exist_ok=True)
        sensitivity_df.to_csv(tables_dir / "corridor_ranking_sensitivity.csv", index=False)

    summary = {
        "all_dates_qualifying_corridors": int(len(corr_a)),
        "window_constrained_qualifying_corridors": int(len(corr_b)),
        "multi_year_qualifying_corridors": int(len(corr_c)),
        "common_corridors_all_dates_vs_window": int(len(ab)),
        "common_corridors_all_dates_vs_multi_year": int(len(ac)),
        "spearman_rho_eb_all_dates_vs_window_constrained": round(float(rho_eb_ab), 4),
        "spearman_rho_obs_all_dates_vs_window_constrained": round(float(rho_obs_ab), 4),
        "spearman_rho_eb_all_dates_vs_multi_year": round(float(rho_eb_ac), 4),
        "spearman_rho_obs_all_dates_vs_multi_year": round(float(rho_obs_ac), 4),
    }
    return sensitivity_df, summary


def build_segment_year_audit(roads: pd.DataFrame, snapped: pd.DataFrame, counts: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Use the same segment and year for collision counts and traffic proxies."""
    counts = counts_in_collision_window(counts)
    annual = counts[counts["year"].eq(counts["end_year"])].groupby(["centreline_id", "year"]).agg(
        count_studies=("count_id", "size"),
        daily_count_mean=("daily_vol", "mean"),
        daily_count_median=("daily_vol", "median"),
    ).reset_index().rename(columns={"centreline_id": "CENTRELINE_ID"})
    annual["year"] = annual["year"].astype(int)
    annual = annual.merge(roads[["CENTRELINE_ID", "length_km", "LINEAR_NAME_FULL", "FEATURE_CODE_DESC"]],
                          on="CENTRELINE_ID", how="inner", validate="many_to_one")
    matched = snapped[snapped["year"].isin(STUDY_YEARS) & snapped["matched_centreline_id"].notna()]
    events = matched.groupby(["matched_centreline_id", "year"]).agg(
        ksi_crashes=("collision_id", "size"),
        cyclist_ksi_crashes=("has_cyclist", "sum"),
    ).reset_index().rename(columns={"matched_centreline_id": "CENTRELINE_ID"})
    annual = annual.merge(events, on=["CENTRELINE_ID", "year"], how="left", validate="one_to_one")
    crash_cols = ["ksi_crashes", "cyclist_ksi_crashes"]
    annual[crash_cols] = annual[crash_cols].fillna(0).astype(int)
    days = annual["year"].map({year: (datetime(year + 1, 1, 1) - datetime(year, 1, 1)).days
                               for year in STUDY_YEARS})
    for statistic in ("mean", "median"):
        annual[f"proxy_100m_vkt_{statistic}"] = annual[f"daily_count_{statistic}"] * days * annual["length_km"] / 1e8
    coverage = annual.groupby("year").agg(
        segments_with_counts=("CENTRELINE_ID", "size"),
        km_with_counts=("length_km", "sum"),
        count_studies=("count_studies", "sum"),
        ksi_on_same_year_segments=("ksi_crashes", "sum"),
        cyclist_ksi_on_same_year_segments=("cyclist_ksi_crashes", "sum"),
        proxy_100m_vkt_mean=("proxy_100m_vkt_mean", "sum"),
        proxy_100m_vkt_median=("proxy_100m_vkt_median", "sum"),
    ).reindex(STUDY_YEARS, fill_value=0)
    coverage["snapshot_segments_without_counts"] = len(roads) - coverage["segments_with_counts"]
    total = events.groupby("year")[crash_cols].sum().reindex(STUDY_YEARS, fill_value=0)
    coverage["snapped_ksi"] = total["ksi_crashes"]
    coverage["snapped_cyclist_ksi"] = total["cyclist_ksi_crashes"]
    return annual.sort_values(["year", "CENTRELINE_ID"]), coverage.reset_index()


def compare_matched_year_corridors(segments: pd.DataFrame, annual: pd.DataFrame) -> pd.DataFrame:
    """Compare observed crash rankings under the pooled, same-year mean and median proxies."""
    groups = ["LINEAR_NAME_FULL", "FEATURE_CODE_DESC"]
    scenarios = [
        ("pooled_in_window_counts", segments, "exposure_100m_vkt"),
        ("matched_year_mean", annual, "proxy_100m_vkt_mean"),
        ("matched_year_median", annual, "proxy_100m_vkt_median"),
    ]
    rows = []
    for scenario, data, exposure in scenarios:
        data = data[data[exposure].gt(0) & data["LINEAR_NAME_FULL"].ne("")]
        length = data.drop_duplicates("CENTRELINE_ID").groupby(groups)["length_km"].sum()
        summary = data.groupby(groups).agg(
            segments=("CENTRELINE_ID", "nunique"),
            proxy_100m_vkt=(exposure, "sum"),
            ksi_crashes=("ksi_crashes", "sum"),
            cyclist_ksi_crashes=("cyclist_ksi_crashes", "sum"),
        ).join(length).reset_index()
        summary = summary[summary["length_km"].ge(2.0) & summary["proxy_100m_vkt"].ge(0.5)].copy()
        summary["scenario"] = scenario
        for cohort in ("ksi", "cyclist_ksi"):
            count, rate = f"{cohort}_crashes", f"{cohort}_per_100m_proxy_vkt"
            summary[rate] = summary[count] / summary["proxy_100m_vkt"]
            eligible = summary if cohort == "ksi" else summary[summary[count].ge(3)]
            ranked = eligible.sort_values([rate, count, *groups], ascending=[False, False, True, True])
            summary[f"{cohort}_rank"] = pd.Series(range(1, len(ranked) + 1), index=ranked.index, dtype="Int64")
        rows.append(summary.sort_values("ksi_rank"))
    return pd.concat(rows, ignore_index=True)


def fit_poisson_and_nb2_spf(seg_df: pd.DataFrame):
    """Fit Poisson GLM (with log-VKT offset) and Negative Binomial (NB2) SPF + Empirical Bayes."""
    df = seg_df[seg_df["exposure_100m_vkt"].gt(0) & seg_df["aadt"].gt(0)].copy().reset_index(drop=True)
    y = df["ksi_crashes"].to_numpy(dtype=float)
    exposure = df["exposure_100m_vkt"].to_numpy(dtype=float)
    log_exp = np.log(exposure)

    log_aadt_c = np.log(df["aadt"].to_numpy(dtype=float)) - np.mean(np.log(df["aadt"].to_numpy(dtype=float)))
    log_len_c = np.log(df["length_km"].to_numpy(dtype=float)) - np.mean(np.log(df["length_km"].to_numpy(dtype=float)))

    # Road class indicators (reference = Local / Other)
    is_major = df["FEATURE_CODE_DESC"].eq("Major Arterial").to_numpy(dtype=float)
    is_minor = df["FEATURE_CODE_DESC"].eq("Minor Arterial").to_numpy(dtype=float)
    is_collector = df["FEATURE_CODE_DESC"].eq("Collector").to_numpy(dtype=float)
    is_expressway = df["FEATURE_CODE_DESC"].isin(["Expressway", "Expressway Ramp"]).to_numpy(dtype=float)

    X = np.column_stack([
        np.ones(len(df)),
        log_aadt_c,
        log_len_c,
        is_major,
        is_minor,
        is_collector,
        is_expressway,
    ])
    feature_names = [
        "intercept_log_rate_per_100m_vkt",
        "log_aadt_centered",
        "log_length_km_centered",
        "class_major_arterial",
        "class_minor_arterial",
        "class_collector",
        "class_expressway",
    ]

    # 1. Poisson GLM with exact log_exp offset
    def poisson_nll(beta):
        eta = np.clip(log_exp + X @ beta, -20.0, 20.0)
        mu = np.exp(eta)
        return float(np.sum(mu - y * eta + gammaln(y + 1.0)))

    def poisson_grad(beta):
        eta = np.clip(log_exp + X @ beta, -20.0, 20.0)
        mu = np.exp(eta)
        return X.T @ (mu - y)

    init_beta = np.zeros(X.shape[1])
    init_beta[0] = np.log(max(y.sum() / exposure.sum(), 1e-4))
    res_pois = minimize(poisson_nll, init_beta, jac=poisson_grad, method="BFGS")
    beta_pois = res_pois.x
    mu_pois = np.exp(np.clip(log_exp + X @ beta_pois, -20.0, 20.0))

    # Standard errors from Fisher Information Matrix (X^T W X)^{-1}
    W_pois = mu_pois
    cov_pois = np.linalg.pinv(X.T @ (W_pois[:, None] * X))
    se_pois = np.sqrt(np.maximum(np.diag(cov_pois), 1e-12))

    # 2. Negative Binomial (NB2) MLE: Var(Y) = mu + alpha * mu^2
    def nb2_nll(params):
        beta = params[:-1]
        log_alpha = np.clip(params[-1], -8.0, 6.0)
        alpha = np.exp(log_alpha)
        r = 1.0 / alpha
        eta = np.clip(log_exp + X @ beta, -20.0, 20.0)
        mu = np.exp(eta)
        ll = (
            gammaln(y + r)
            - gammaln(r)
            - gammaln(y + 1.0)
            + r * np.log(r / (r + mu))
            + y * np.log(mu / (r + mu))
        )
        return float(-np.sum(ll))

    init_nb = np.append(beta_pois, np.log(1.0))
    res_nb = minimize(nb2_nll, init_nb, method="L-BFGS-B")
    beta_nb = res_nb.x[:-1]
    alpha_nb = float(np.exp(np.clip(res_nb.x[-1], -8.0, 6.0)))
    mu_nb = np.exp(np.clip(log_exp + X @ beta_nb, -20.0, 20.0))

    # NB2 Fisher Information standard errors: w_i = mu_i / (1 + alpha * mu_i)
    W_nb = mu_nb / (1.0 + alpha_nb * mu_nb)
    cov_nb = np.linalg.pinv(X.T @ (W_nb[:, None] * X))
    se_nb = np.sqrt(np.maximum(np.diag(cov_nb), 1e-12))

    # 3. Empirical Bayes (EB) shrinkage estimate
    # Weight on SPF prediction: w_i = 1 / (1 + alpha * mu_i)
    eb_weight = 1.0 / (1.0 + alpha_nb * mu_nb)
    eb_expected_crashes = eb_weight * mu_nb + (1.0 - eb_weight) * y
    eb_rate_per_100m_vkt = eb_expected_crashes / exposure
    psi_excess_crashes = eb_expected_crashes - mu_nb

    df["spf_predicted_crashes_poisson"] = mu_pois
    df["spf_predicted_crashes_nb2"] = mu_nb
    df["eb_weight"] = eb_weight
    df["eb_expected_crashes"] = eb_expected_crashes
    df["observed_rate_per_100m_vkt"] = y / exposure
    df["eb_rate_per_100m_vkt"] = eb_rate_per_100m_vkt
    df["psi_excess_crashes"] = psi_excess_crashes

    coef_rows = []
    for i, name in enumerate(feature_names):
        coef_rows.append({
            "feature": name,
            "poisson_beta": float(beta_pois[i]),
            "poisson_se": float(se_pois[i]),
            "poisson_rate_ratio": float(np.exp(beta_pois[i])),
            "nb2_beta": float(beta_nb[i]),
            "nb2_se": float(se_nb[i]),
            "nb2_rate_ratio": float(np.exp(beta_nb[i])),
        })
    coef_df = pd.DataFrame(coef_rows)

    diagnostics = {
        "n_exposure_segments": int(len(df)),
        "total_observed_ksi_on_exposure_segments": int(y.sum()),
        "total_exposure_100m_vkt": float(exposure.sum()),
        "pooled_ksi_rate_per_100m_vkt": float(y.sum() / exposure.sum()),
        "poisson_log_likelihood": float(-res_pois.fun),
        "nb2_log_likelihood": float(-res_nb.fun),
        "nb2_overdispersion_alpha": alpha_nb,
        "lr_test_stat_nb2_vs_poisson": float(2.0 * (-res_nb.fun - (-res_pois.fun))),
    }
    return df, coef_df, diagnostics


def profile_quebec_mtq_comparator(mtq_path: Path) -> dict:
    """Summarize Quebec MTQ highway section AADT as a provincial comparator."""
    data = json.loads(mtq_path.read_text())
    props = pd.DataFrame([f["properties"] for f in data["features"]])
    val1 = pd.to_numeric(props["val_djma_annee_1"], errors="coerce")
    valid = val1.dropna()
    return {
        "sections": int(len(props)),
        "latest_year_mode": int(pd.to_numeric(props["djma_annee_1"], errors="coerce").mode().iloc[0]),
        "mean_aadt": float(valid.mean()),
        "median_aadt": float(valid.median()),
        "p90_aadt": float(valid.quantile(0.90)),
        "max_aadt": float(valid.max()),
    }


def render_figures(class_df: pd.DataFrame, top_corridors: pd.DataFrame, modeled_df: pd.DataFrame, figures_dir: Path):
    """Render publication-quality figures for Phase 1 Corridor Exposure & SPF/EB analysis."""
    figures_dir.mkdir(parents=True, exist_ok=True)

    # Figure 1: KSI & Fatal Crash Rates per 100M VKT by Road Class + Top Corridors
    fig, axes = plt.subplots(1, 2, figsize=(13.5, 5.5), dpi=160)
    plot_cls = class_df[class_df["road_class"].isin(MAIN_ROAD_CLASSES)].copy()
    plot_cls = plot_cls.sort_values("ksi_per_100m_vkt", ascending=True)

    ax = axes[0]
    y_pos = np.arange(len(plot_cls))
    ax.barh(y_pos - 0.18, plot_cls["ksi_per_100m_vkt"], height=0.35, color="#146f64", label="KSI collisions")
    ax.barh(y_pos + 0.18, plot_cls["fatal_per_100m_vkt"], height=0.35, color="#b14a2e", label="Fatal collisions")
    ax.set_yticks(y_pos)
    ax.set_yticklabels(plot_cls["road_class"])
    ax.set_xlabel("Collisions per 100 million motor-vehicle km (proxy)")
    ax.set_title("A. Screening estimates by road class (2006–2023)")
    ax.grid(axis="x", linestyle="--", alpha=0.4)
    ax.legend(loc="lower right", frameon=True)

    ax2 = axes[1]
    top12 = top_corridors.head(12).iloc[::-1]
    y2 = np.arange(len(top12))
    ax2.barh(y2 - 0.18, top12["observed_ksi_per_100m_vkt"], height=0.35, color="#879e96", label="Observed KSI count")
    ax2.barh(y2 + 0.18, top12["eb_ksi_per_100m_vkt"], height=0.35, color="#153a38", label="Empirical Bayes estimate")
    ax2.set_yticks(y2)
    ax2.set_yticklabels(top12["corridor_name"], fontsize=8.5)
    ax2.set_xlabel("KSI collisions per 100 million motor-vehicle km (proxy)")
    ax2.set_title("B. Corridor screening ranks (Empirical Bayes)")
    ax2.grid(axis="x", linestyle="--", alpha=0.4)
    ax2.legend(loc="lower right", frameon=True)

    fig.tight_layout()
    fig.savefig(figures_dir / "corridor_pilot_rates_by_class.png", bbox_inches="tight")
    plt.close(fig)

    # Figure 2: Safety Performance Function (AADT vs Crash Rate & EB Shrinkage)
    fig, axes = plt.subplots(1, 2, figsize=(13.0, 5.2), dpi=160)
    ax = axes[0]
    for rclass, color in [
        ("Major Arterial", "#146f64"),
        ("Minor Arterial", "#d97f2b"),
        ("Collector", "#4a6fe3"),
        ("Expressway", "#8e2d56"),
    ]:
        sub = modeled_df[modeled_df["FEATURE_CODE_DESC"] == rclass]
        if len(sub) > 0:
            bins = pd.qcut(sub["aadt"], q=min(8, max(2, len(sub) // 100)), duplicates="drop")
            grp = sub.groupby(bins, observed=False).agg(
                mean_aadt=("aadt", "mean"),
                obs_crashes=("ksi_crashes", "sum"),
                pred_crashes=("spf_predicted_crashes_nb2", "sum"),
                total_km=("length_km", "sum"),
            )
            ax.plot(grp["mean_aadt"], grp["pred_crashes"] / grp["total_km"], "-o", color=color, label=f"{rclass} (NB2 SPF)")
            ax.scatter(grp["mean_aadt"], grp["obs_crashes"] / grp["total_km"], color=color, alpha=0.55, marker="x")
    ax.set_xscale("log")
    ax.set_xlabel("Mean short-count volume (vehicles/day, log scale)")
    ax.set_ylabel("KSI Crashes per km (2006–2023)")
    ax.set_title("A. Negative Binomial Safety Performance Function (SPF)")
    ax.grid(True, linestyle="--", alpha=0.4)
    ax.legend(fontsize=8.5)

    ax2 = axes[1]
    sample = modeled_df[modeled_df["exposure_100m_vkt"] >= 0.02].copy()
    ax2.scatter(
        sample["observed_rate_per_100m_vkt"],
        sample["eb_rate_per_100m_vkt"],
        c=sample["eb_weight"],
        cmap="viridis",
        s=14,
        alpha=0.55,
    )
    max_v = float(np.percentile(sample["observed_rate_per_100m_vkt"], 99))
    ax2.plot([0, max_v], [0, max_v], "r--", lw=1.2, label="1:1 Unsmoothed Line")
    ax2.set_xlim(0, max_v)
    ax2.set_ylim(0, max_v)
    ax2.set_xlabel("Observed KSI collisions per 100M VKT (proxy)")
    ax2.set_ylabel("EB-smoothed KSI collisions per 100M VKT (proxy)")
    ax2.set_title("B. Empirical Bayes Shrinkage of Noisy Segment Rates")
    ax2.grid(True, linestyle="--", alpha=0.4)
    ax2.legend(loc="upper left")

    fig.tight_layout()
    fig.savefig(figures_dir / "corridor_pilot_spf_eb.png", bbox_inches="tight")
    plt.close(fig)


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def run(root: Path | None = None) -> dict:
    root = (root or PROJECT_ROOT).resolve()
    out_dir = root / "data/derived/corridor_pilot"
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "build.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _build_corridor_pilot(root, out_dir)


def _build_corridor_pilot(root: Path, out_dir: Path) -> dict:
    raw_geo = root / "data/raw/data_gap_2026_11_04/geography"
    raw_exp = root / "data/raw/data_gap_2026_11_04/exposure"
    tables_dir = root / "reports/tables"
    figures_dir = root / "reports/figures"
    tables_dir.mkdir(parents=True, exist_ok=True)

    ksi_path = raw_geo / "toronto_ksi_4326.csv"
    tcl_path = raw_geo / "toronto_centreline_4326.csv"
    svc_path = raw_exp / "toronto_svc_summary.csv"
    mtq_path = raw_exp / "mtq_traffic.geojson"

    ksi_raw = pd.read_csv(ksi_path, dtype=str, keep_default_na=False)
    tcl_raw = pd.read_csv(tcl_path, dtype=str, keep_default_na=False)
    svc_raw = pd.read_csv(svc_path, dtype=str, keep_default_na=False)

    roads = tcl_raw[tcl_raw["FEATURE_CODE_DESC"].isin(ROAD_CLASSES)].copy().reset_index(drop=True)
    seg_lengths_m, centroid_lon, centroid_lat, polylines = extract_segment_geometry(roads)
    roads["length_m"] = seg_lengths_m
    roads["length_km"] = seg_lengths_m / 1000.0
    roads["centroid_lon"] = centroid_lon
    roads["centroid_lat"] = centroid_lat

    source_events = collapse_ksi_events(ksi_raw)
    events = source_events[source_events["year"].isin(STUDY_YEARS)].copy()
    snapped = snap_collisions_to_segments(events, roads, polylines, max_dist_m=50.0)

    # Aggregate snapped collisions per segment
    matched_events = snapped[snapped["matched_centreline_id"].notna()].copy()
    seg_crashes = matched_events.groupby("matched_centreline_id", sort=False).agg(
        ksi_crashes=("collision_id", "size"),
        fatal_crashes=("is_fatal", "sum"),
        vru_ksi_crashes=("has_vru", "sum"),
        pedestrian_ksi_crashes=("has_pedestrian", "sum"),
        cyclist_ksi_crashes=("has_cyclist", "sum"),
        motorcyclist_ksi_crashes=("has_motorcyclist", "sum"),
        heavy_truck_ksi_crashes=("has_heavy_truck", "sum"),
        median_snap_dist_m=("snap_distance_m", "median"),
    ).reset_index().rename(columns={"matched_centreline_id": "CENTRELINE_ID"})

    counts = valid_traffic_counts(svc_raw)
    exp_segments = aggregate_exposure_studies(counts_in_collision_window(counts)).rename(
        columns={"centreline_id": "CENTRELINE_ID"}
    )

    # Prepare base roads with snapped crashes
    roads_base = roads[[
        "CENTRELINE_ID", "LINEAR_NAME_FULL", "FEATURE_CODE_DESC",
        "ONEWAY_DIR_CODE_DESC", "length_m", "length_km", "centroid_lon", "centroid_lat"
    ]].merge(seg_crashes, on="CENTRELINE_ID", how="left")

    count_cols = [
        "ksi_crashes", "fatal_crashes", "vru_ksi_crashes",
        "pedestrian_ksi_crashes", "cyclist_ksi_crashes",
        "motorcyclist_ksi_crashes", "heavy_truck_ksi_crashes",
    ]
    for col in count_cols:
        roads_base[col] = roads_base[col].fillna(0).astype(int)

    # Merge road inventory + crash counts + AADT exposure
    merged = roads_base.merge(exp_segments, on="CENTRELINE_ID", how="left")

    merged["has_aadt"] = merged["aadt"].notna() & merged["aadt"].gt(0)
    merged["annual_vkt"] = np.where(merged["has_aadt"], merged["aadt"] * 365.25 * merged["length_km"], np.nan)
    merged["exposure_100m_vkt"] = merged["aadt"] * merged["length_km"] * STUDY_DAYS / 1e8

    modeled_df, coef_df, spf_diag = fit_poisson_and_nb2_spf(merged)

    # 1. Audit traffic study duration and temporal representation (FHWA caveats)
    audit_df = audit_exposure_studies(svc_raw, tables_dir=tables_dir)

    # 2. Exposure ranking sensitivity analysis (primary vs window-constrained vs multi-year)
    _, sensitivity_summary = analyze_exposure_ranking_sensitivity(
        roads_base, svc_raw, tables_dir=tables_dir
    )
    segment_year, coverage = build_segment_year_audit(roads_base, snapped, counts)
    coverage.to_csv(tables_dir / "toronto_exposure_annual_coverage.csv", index=False)
    compare_matched_year_corridors(merged, segment_year).to_csv(
        tables_dir / "toronto_matched_year_corridor_sensitivity.csv", index=False
    )

    # Join EB predictions back to full segment table
    eb_cols = [
        "CENTRELINE_ID", "spf_predicted_crashes_poisson", "spf_predicted_crashes_nb2",
        "eb_weight", "eb_expected_crashes", "observed_rate_per_100m_vkt",
        "eb_rate_per_100m_vkt", "psi_excess_crashes"
    ]
    full_table = merged.merge(modeled_df[eb_cols], on="CENTRELINE_ID", how="left")
    parquet_out = out_dir / "segment_exposure_crashes.parquet"
    segment_year_out = out_dir / "segment_year_exposure_proxy.parquet"
    con = duckdb.connect()
    con.register("full_table_view", full_table)
    con.register("segment_year_view", segment_year)
    con.execute("COPY segment_year_view TO ? (FORMAT PARQUET, COMPRESSION ZSTD)",
                [str(segment_year_out)])
    con.execute(
        f"COPY full_table_view TO '{parquet_out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
    )
    con.close()

    # Summary by Road Class on exposure-measured segments
    exp_only = full_table[full_table["has_aadt"]].copy()
    class_rows = []
    for rclass, grp in exp_only.groupby("FEATURE_CODE_DESC", sort=False):
        vkt_100m = float(grp["exposure_100m_vkt"].sum())
        ksi_n = int(grp["ksi_crashes"].sum())
        fat_n = int(grp["fatal_crashes"].sum())
        vru_n = int(grp["vru_ksi_crashes"].sum())
        eb_n = float(grp["eb_expected_crashes"].sum())
        class_rows.append({
            "road_class": rclass,
            "monitored_segments": int(len(grp)),
            "monitored_length_km": round(float(grp["length_km"].sum()), 3),
            "mean_aadt": round(float(grp["aadt"].mean()), 1),
            "cumulative_100m_vkt_18y": round(vkt_100m, 4),
            "ksi_crashes": ksi_n,
            "fatal_crashes": fat_n,
            "vru_ksi_crashes": vru_n,
            "ksi_per_100m_vkt": round(ksi_n / vkt_100m, 3) if vkt_100m > 0 else np.nan,
            "fatal_per_100m_vkt": round(fat_n / vkt_100m, 3) if vkt_100m > 0 else np.nan,
            "vru_ksi_per_100m_vkt": round(vru_n / vkt_100m, 3) if vkt_100m > 0 else np.nan,
            "eb_expected_ksi_per_100m_vkt": round(eb_n / vkt_100m, 3) if vkt_100m > 0 else np.nan,
        })
    class_df = pd.DataFrame(class_rows).sort_values(["cumulative_100m_vkt_18y", "road_class"], ascending=[False, True])
    class_df.to_csv(tables_dir / "corridor_pilot_by_road_class.csv", index=False)

    # Corridor-level aggregation (Major/Minor Arterials & Expressways with >= 2 km monitored length and >= 0.5 100M VKT)
    corridors = exp_only.groupby(["LINEAR_NAME_FULL", "FEATURE_CODE_DESC"], sort=False).agg(
        monitored_segments=("CENTRELINE_ID", "size"),
        monitored_length_km=("length_km", "sum"),
        mean_aadt=("aadt", "mean"),
        cumulative_100m_vkt=("exposure_100m_vkt", "sum"),
        ksi_crashes=("ksi_crashes", "sum"),
        fatal_crashes=("fatal_crashes", "sum"),
        vru_ksi_crashes=("vru_ksi_crashes", "sum"),
        spf_expected_ksi=("spf_predicted_crashes_nb2", "sum"),
        eb_expected_ksi=("eb_expected_crashes", "sum"),
        psi_excess_ksi=("psi_excess_crashes", "sum"),
    ).reset_index()
    corridors = corridors[
        corridors["monitored_length_km"].ge(2.0)
        & corridors["cumulative_100m_vkt"].ge(0.50)
        & corridors["LINEAR_NAME_FULL"].ne("")
    ].copy()
    corridors["corridor_name"] = corridors["LINEAR_NAME_FULL"] + " (" + corridors["FEATURE_CODE_DESC"] + ")"
    corridors["observed_ksi_per_100m_vkt"] = corridors["ksi_crashes"] / corridors["cumulative_100m_vkt"]
    corridors["eb_ksi_per_100m_vkt"] = corridors["eb_expected_ksi"] / corridors["cumulative_100m_vkt"]
    corridors["fatal_per_100m_vkt"] = corridors["fatal_crashes"] / corridors["cumulative_100m_vkt"]
    corridors = corridors.sort_values(
        ["eb_ksi_per_100m_vkt", "observed_ksi_per_100m_vkt", "corridor_name"],
        ascending=[False, False, True],
    ).reset_index(drop=True)
    corridors.head(30).to_csv(tables_dir / "corridor_pilot_top_corridors.csv", index=False)

    coef_df.to_csv(tables_dir / "corridor_pilot_model_coefficients.csv", index=False)

    mtq_summary = profile_quebec_mtq_comparator(mtq_path)

    summary_row = {
        "jurisdiction": "City of Toronto (with Quebec MTQ Highway Comparator)",
        "study_period": "2006-2023 (18 years)",
        "total_ksi_collisions": int(len(events)),
        "source_ksi_collisions": len(source_events),
        "collisions_outside_study_window": len(source_events) - len(events),
        "fatal_ksi_collisions": int(events["is_fatal"].sum()),
        "valid_coord_collisions": int(snapped["match_quality"].ne("missing_coordinates").sum()),
        "snapped_within_50m_collisions": int(snapped["matched_centreline_id"].notna().sum()),
        "snapped_Within_50m_pct": round(float(snapped["matched_centreline_id"].notna().mean() * 100.0), 2),
        "spatial_and_name_verified_collisions": int(snapped["match_quality"].eq("spatial_and_name").sum()),
        "median_snap_distance_m": round(float(snapped["snap_distance_m"].median()), 2),
        "total_road_segments": int(len(roads)),
        "total_road_network_km": round(float(roads["length_km"].sum()), 2),
        "exposure_monitored_segments": int(exp_only["CENTRELINE_ID"].nunique()),
        "exposure_monitored_km": round(float(exp_only["length_km"].sum()), 2),
        "ksi_on_exposure_segments": int(exp_only["ksi_crashes"].sum()),
        "fatal_on_exposure_segments": int(exp_only["fatal_crashes"].sum()),
        "cumulative_100m_vkt_monitored": round(float(exp_only["exposure_100m_vkt"].sum()), 3),
        "pooled_ksi_per_100m_vkt": round(spf_diag["pooled_ksi_rate_per_100m_vkt"], 3),
        "pooled_fatal_per_100m_vkt": round(
            float(exp_only["fatal_crashes"].sum() / exp_only["exposure_100m_vkt"].sum()), 3
        ),
        "nb2_overdispersion_alpha": round(spf_diag["nb2_overdispersion_alpha"], 4),
        "quebec_mtq_sections": mtq_summary["sections"],
        "quebec_mtq_median_aadt": mtq_summary["median_aadt"],
        "exposure_screening_proxy_caveat": "AADT-proxy exposure screening estimate (FHWA TMG 72h short-duration counts)",
        "ksi_on_same_year_segments": int(coverage["ksi_on_same_year_segments"].sum()),
        "cyclist_ksi_on_same_year_segments": int(coverage["cyclist_ksi_on_same_year_segments"].sum()),
    }
    pd.DataFrame([summary_row]).to_csv(tables_dir / "corridor_pilot_summary.csv", index=False)

    render_figures(class_df, corridors, modeled_df, figures_dir)

    tables = (
        "corridor_pilot_summary.csv", "corridor_pilot_by_road_class.csv",
        "corridor_pilot_top_corridors.csv", "corridor_pilot_model_coefficients.csv",
        "toronto_exposure_study_audit.csv", "corridor_ranking_sensitivity.csv",
        "toronto_exposure_annual_coverage.csv", "toronto_matched_year_corridor_sensitivity.csv",
    )
    artifacts = (parquet_out, segment_year_out, *(tables_dir / name for name in tables))
    manifest = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "phase": "Phase 1: Corridor-Level Pilot Linkage (Spatial + Exposure-Proxy Screening)",
        "inputs": {
            "toronto_ksi_4326.csv": sha256(ksi_path),
            "toronto_centreline_4326.csv": sha256(tcl_path),
            "toronto_svc_summary.csv": sha256(svc_path),
            "mtq_traffic.geojson": sha256(mtq_path),
        },
        "artifact_sha256": {path.relative_to(root).as_posix(): sha256(path) for path in artifacts},
        "summary": summary_row,
        "spf_diagnostics": spf_diag,
        "exposure_audit": audit_df.to_dict(orient="records"),
        "exposure_ranking_sensitivity": sensitivity_summary,
        "quebec_mtq_comparator": mtq_summary,
    }
    with TemporaryDirectory(dir=out_dir) as temporary:
        staged_manifest = Path(temporary) / "manifest.json"
        staged_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staged_manifest.replace(out_dir / "manifest.json")
    print(json.dumps(summary_row, indent=2))
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT)
    args = parser.parse_args()
    run(args.root)
