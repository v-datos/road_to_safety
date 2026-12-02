# Road to Safety applied research results

The Toronto pilot uses the 2006–2023 collision window. The national severity and threshold studies use recorded NCDB casualty collisions through 2021. Historical and synthetic drift checks accompany a separate workflow for future annual files.

## Phase 1. Toronto corridor exposure screening

The saved Toronto collision source has 7,673 unique KSI (killed or seriously injured) collisions. Filtering by collision year leaves **6,909** for 2006–2023, including **956 fatal collisions**. The remaining 764 occurred in 2024–2026. All 6,908 in-window collisions with usable coordinates matched a current Centreline segment within 50 m. Median distance was 1.75 m. Distance and a matching street name supported 6,547 assignments. The spatial index considers every Centreline edge whose bounding box intersects the search area, followed by an exact distance check within 50 m. Full normalized names take priority over base-name matches. Directional suffixes are retained. If no name matches, the nearest eligible segment is used. Collisions at intersections and changes in street geometry can still affect assignment.

The [traffic study audit](../reports/tables/toronto_exposure_study_audit.csv) found 45,043 usable short counts across 1993–2026, with a median duration of 72 hours. A total of 1,882 counts took place after 2023 and 615 segments had counts exclusively after 2023. The corrected screen uses the **24,047 counts within 2006–2023**. Across the network snapshot of 50,083 segments, 11,809 segments (1,915 km) have an in-window count. These segments account for 4,221 in-window KSI collisions, including 569 fatal collisions.

For the pooled screen, multiply each segment's mean short-count daily volume by length and the 6,574 days in 2006–2023. This estimates **94.47 billion motor-vehicle km** and yields **4.468 KSI collisions per 100 million proxy km**. Short-count volumes were extended across unobserved seasons and years. The calculation assumes the snapshot network geometry represents the study period. It supports corridor screening and local review. The Federal Highway Administration describes the weekday and seasonal factors required for converting short counts into annual average daily traffic. [City of Toronto traffic counts](https://open.toronto.ca/dataset/traffic-volumes-midblock-vehicle-speed-volume-and-classification-counts/) · [FHWA Traffic Monitoring Guide](https://www.fhwa.dot.gov/policyinformation/tmguide/tmg_2022/traffic-data-methodologies.cfm#toc339).

The [road-class table](../reports/tables/corridor_pilot_by_road_class.csv) includes observed counts and model estimates. The negative binomial model uses the exposure proxy as an offset and estimates overdispersion at 0.7857. Its Empirical Bayes corridor rankings start with Spadina Ave (12.15 estimated KSI per 100 million proxy km), St Clair Ave W (10.99) and Bay St (9.24). Expressways account for three KSI collisions on 14 segments with in-window counts. The small coverage makes comparisons to arterials sensitive to which segments enter the screen. Québec's MTQ table describes separate highway traffic volumes. [Model coefficients](../reports/tables/corridor_pilot_model_coefficients.csv) · [Corridor ranks](../reports/tables/corridor_pilot_top_corridors.csv).

### Segment and year coverage

The [annual coverage table](../reports/tables/toronto_exposure_annual_coverage.csv) reconciles each year's matched and unmatched crashes. The accompanying segment-year Parquet contains 21,179 unique segment-year pairs with observed short counts. It includes pairs with zero recorded collisions. Uncounted pairs contribute neither collisions nor proxy travel to the matched scenario. A mean or median for each pair is multiplied by its actual calendar days and segment length. Counts that cross a calendar-year boundary are excluded from this comparison.

Only **626 of 6,908 snapped KSI collisions (9.1%)** and **63 of 830 cyclist KSI collisions (7.6%)** have a short count on the same segment in the same year. The coverage fell as low as 243 segments in one year. The same-year proxy still extrapolates the observed short count across the year.

| Exposure assumption | Eligible corridors, all KSI | Top observed KSI corridor | Eligible cyclist corridors | Top observed cyclist corridor |
| --- | ---: | --- | ---: | --- |
| Pool in-window counts and expand to the full period | 96 | Spadina Ave | 37 | Spadina Ave |
| Match segment and year, mean daily count | 53 | St Clair Ave W | 2 | Bloor St W |
| Match segment and year, median daily count | 52 | Bloor St W | 2 | Bloor St W |

Corridors qualify with at least 2 km of covered segments and 50 million proxy vehicle-km. Cyclist rates additionally require at least three cyclist KSI collisions in the scenario. For the two matching scenarios, only Bloor St W and Yonge St clear the cyclist threshold. The drop from 37 eligible cyclist corridors is driven by coverage and exposure. Rank changes are useful for identifying places where more traffic measurements would help. [Same-year ranking comparison](../reports/tables/toronto_matched_year_corridor_sensitivity.csv).

The [full-window sensitivity](../reports/tables/corridor_ranking_sensitivity.csv) compares the preferred in-window counts against all-date counts and a subset with counts from at least two in-window years. The Empirical Bayes rank correlation with the all-date comparator is 0.977 for shared in-window corridors and 0.948 for shared multi-year corridors. These scenarios share full-period extrapolation, so their similarity does not resolve the coverage differences above.

## Phase 2: Incorporate Road-User (`P_USER`) & Vehicle (`V_TYPE`) Typologies

### 2.1 Collision-Grain Extraction & Conservation
Previously, `P_USER` and `V_TYPE` were excluded from the primary severity model because they reside at the person/vehicle level in the raw NCDB files. [`typology_severity.py`](../src/road_to_safety/typology_severity.py) scans all 23 selected raw NCDB releases (1999–2021; `7,729,886` source rows), normalizes English and French (`y_2021-fr.csv`, `cp1252`) schemas, and aggregates binary involvement flags per collision key `(source_id, C_YEAR, C_CASE)` into `data/derived/typology_severity/collision_typologies.parquet` (local `../data/derived/typology_severity/collision_typologies.parquet`), conserving **`2,949,846` collisions and `47,793` fatal collisions (100.00% exact match)**.

### 2.2 Nested Model Comparison & Non-Overlapping Rolling Calibration
Rolling chronological folds (2014–2021) in [`reports/tables/typology_rolling_folds.csv`](../reports/tables/typology_rolling_folds.csv) enforce strictly non-overlapping training and calibration partitions: for evaluation year $t$, calibration uses $t - 1$ (or pre-pandemic 2019 for $t \ge 2020$) and training strictly uses prior years ($\le \text{cal\_year} - 1$), avoiding any training/calibration leakage. Intercept recalibration shifts are keyed by `(model_name, train_cutoff, cal_year)` so a correction cannot carry over to a different calibration year. A saved fold table is reused only when its checksum and the input, protocol and code fingerprints agree with the fit receipt. The 2020 and 2021 folds intentionally share the correction fitted on 2019.

From [`reports/tables/typology_model_summary.csv`](../reports/tables/typology_model_summary.csv):

| Split | Model Specification | ROC-AUC | PR-AUC (%) | Log-Loss | Brier Score | O/E Ratio |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| **Validation (2017–2019, `n=330,376`)** | `M0_conditions_only` (8 env/road vars) | 0.6945 | 3.38% | 0.07565 | 0.01499 | 0.980 |
| **Validation (2017–2019, `n=330,376`)** | `M_intake` (collision timing + 5 reconstructed indicators) | 0.7130 | 4.08% | 0.07488 | 0.01495 | 0.970 |
| **Validation (2017–2019, `n=330,376`)** | `M1_plus_p_user` (+ Road-User `P_USER`) | 0.7232 | 4.44% | 0.07418 | 0.01492 | 0.983 |
| **Validation (2017–2019, `n=330,376`)** | **`M2_full_typology` (`M_post`)** | **0.7692** | **6.16%** | **0.07166** | **0.01478** | **0.990** |
| **Test (2020–2021, `n=163,580`)** | `M0_conditions_only` (8 env/road vars) | 0.6958 | 4.15% | 0.09276 | 0.01918 | 1.227 |
| **Test (2020–2021, `n=163,580`)** | `M_intake` (collision timing + 5 reconstructed indicators) | 0.7066 | 4.88% | 0.09208 | 0.01913 | 1.207 |
| **Test (2020–2021, `n=163,580`)** | `M1_plus_p_user` (+ Road-User `P_USER`) | 0.7215 | 5.52% | 0.09093 | 0.01906 | 1.219 |
| **Test (2020–2021, `n=163,580`)** | **`M2_full_typology` (`M_post`)** | **0.7628** | **7.47%** | **0.08802** | **0.01886** | **1.210** |

### 2.3 Adjusted Fatality Associations & Subgroup Performance
Controlling for all 8 environmental, temporal, and roadway configuration predictors ([`reports/tables/typology_odds_ratios.csv`](../reports/tables/typology_odds_ratios.csv)):
- **Road tractor / semi-trailer (`V_TYPE=08`)**: Adjusted **$\text{OR} = 6.43\text{x}$** (`6.80%` unadjusted fatality rate across `80,540` collisions; `5,475` fatal collisions).
- **Off-road / farm / construction / streetcar (`V_TYPE=16,18-23`)**: Adjusted **$\text{OR} = 4.90\text{x}$** (`5.62%` fatality rate across `30,380` collisions).
- **Unit heavy truck $> 4,536\text{ kg}$ (`V_TYPE=07`)**: Adjusted **$\text{OR} = 3.23\text{x}$** (`3.57%` fatality rate across `96,460` collisions).
- **Pedestrian involved (`P_USER=3` / `V_TYPE=NN`)**: Adjusted **$\text{OR} = 2.57\text{x}$** (`2.81%` fatality rate across `282,626` collisions; `7,947` fatal collisions).
- **Heavy Freight $\times$ Vulnerable Road User interaction (`heavy_freight_x_vru`)**: Multiplicative interaction **$\text{OR} = 2.57\text{x}$** (`12.46%` unadjusted fatality rate — `1,526` fatals in `12,252` collisions).
- **Motorcyclist involved (`P_USER=5` / `V_TYPE=14`)**: Combined person + vehicle effect yields $> 3.2\text{x}$ odds (`3.19%` fatality rate across `140,835` collisions).

Crucially, `M0_conditions_only` severely underpredicts high-lethality road-user and vehicle subgroups on the 2020–2021 test set ([`reports/tables/typology_subgroup_performance.csv`](../reports/tables/typology_subgroup_performance.csv)):
- **Pedestrian collisions (`3.57%` observed fatal in 2020–2021)**: `M0` predicts `1.27%` (severe underprediction because most pedestrian crashes occur on dry urban intersections during daylight); `M2` recovers prediction to `2.74%` and boosts pedestrian PR-AUC from `9.84%` to `13.47%`.
- **Road Tractor collisions (`7.44%` observed fatal)**: `M0` predicts `2.07%`; `M2` recovers prediction to `7.09%` and boosts PR-AUC from `8.97%` to `17.17%`.
- **Heavy Freight $\times$ VRU collisions (`15.48%` observed fatal)**: `M0` predicts `1.56%` (a 10-fold underprediction!); `M2` predicts `12.82%` and cuts subgroup log-loss from `0.6556` to `0.4121`.

Visualizations: [`reports/figures/typology_model_comparison.png`](../reports/figures/typology_model_comparison.png) and [`reports/figures/typology_odds_and_subgroups.png`](../reports/figures/typology_odds_and_subgroups.png).

---

## Phase 3. Retrospective severity thresholds

The fixed models train on 1999–2016. Thresholds minimize weighted classification error on 2017–2019 and are evaluated on 2020–2021 (163,580 collisions and 3,230 fatal collisions). The 10:1, 25:1 and 50:1 ratios are assumed costs of false negatives relative to false positives.

| Cutoff scenario | Flagged share | Precision | Recall of fatal collisions |
| --- | ---: | ---: | ---: |
| Conditions model, 80% validation recall | 55.94% | 2.89% | 81.73% |
| Full typology, 10:1 | 1.10% | 14.27% | 7.96% |
| Full typology, 25:1 | 9.38% | 7.26% | 34.46% |
| Full typology, 50:1 | 28.06% | 4.47% | 63.50% |

The full results include counts, assumed net benefit and the separate mutually exclusive bands. [Threshold table](../reports/tables/triage_tiered_operating_points.csv) · [Exclusive bands](../reports/tables/triage_mutually_exclusive_bands.csv).

The [subgroup curves](../reports/tables/triage_context_specific_curves.csv) use two potentially overlapping definitions. The first requires a non-intersection collision and at least one of no traffic control, a grade or curve, or heavy freight involvement. The second requires an intersection or a recorded vulnerable road user. The archive does not identify rurality, urbanity, or actual speed for these groups.

The [intake proxy comparison](intake_vs_post_severity_evaluation.md) uses recorded collision timing and reconstructed multi-vehicle, pedestrian, bicyclist, motorcyclist and heavy-freight indicators. At the separately tuned 10:1 threshold, it flags 892 recorded collisions and identifies 93 fatal collisions (10.43% precision and 2.88% recall). The full typology model flags 1,801 and identifies 257 (14.27% precision and 7.96% recall). These are separate scenario totals. They do not measure which additional cases a second stage would catch. Any proposed call-intake study needs time-stamped information available when the call arrives, linked outcomes, and independent validation of alert burden and calibration before operational evaluation.

## Phase 4. Annual release validation and drift

The catalog monitor verifies the 24 pinned local artifacts against their checksums. Its offline result describes the saved catalog snapshot. The live catalog check on November 23, 2026 returned 51 resources and no identified post-2021 annual file. [Open Government NCDB catalog](https://open.canada.ca/data/en/dataset/1eb9eba7-71d1-4b30-9fb1-30cbdab7e63a).

The historical evaluation compares 2017–2021 against feature distributions from 2017–2018. The uncalibrated M2 observed-to-expected ratio reached 1.217 in 2020 and 1.202 in 2021, triggering the RED research threshold in both years. Synthetic 2022 and 2023 fixtures show the response to rebound and coding shifts. [Drift table](../reports/tables/monitoring_annual_drift_summary.csv) · [Catalog status](../reports/tables/monitoring_catalog_status.csv).

The annual CSV workflow accepts the English and French NCDB schema. It preserves the original bytes by SHA-256, checks required fields, code domains, single-year coverage and agreement within collision, identified vehicle and identified person keys, and aggregates person and vehicle rows before scoring. Failed releases receive a receipt and return an error code. The monitor checks increases and decreases in unknown-code shares. It preserves feature-drift alerts for one-class batches while marking calibration as unavailable. Valid annual files can be scored with the fixed-split M0 and M2 coefficients, including the 2019 calibration shifts, against the checksum-verified historical reference. The export was checked against all 493,956 scored historical validation and test collisions. A synthetic annual file tests the release workflow end to end. The research monitor has yet to evaluate a newly published post-2021 file.

## Reproduce and verify

Run the four modules with the pinned project environment and the saved source snapshots, starting from the project directory.

```bash
.venv/bin/python -m road_to_safety.corridor_pilot
.venv/bin/python -m road_to_safety.typology_severity
.venv/bin/python -m road_to_safety.operational_triage
.venv/bin/python -m road_to_safety.monitor_prospective
.venv/bin/python scripts/ingest_new_release.py --help
```

The corridor pilot writes `data/derived/corridor_pilot/manifest.json` after generating both Parquet datasets and all eight corridor CSVs. The manifest records a SHA-256 for each file using paths relative to the Road to Safety project. The pilot takes an exclusive lock during generation, and Bicycles takes a shared lock while verifying and reading its Toronto inputs. If an interrupted build leaves mixed files, rerun the pilot to restore a complete set.

See the [project README](../README.md) for the release commands and [verification guide](../tests/README.md) for fixture and full-data checks.
