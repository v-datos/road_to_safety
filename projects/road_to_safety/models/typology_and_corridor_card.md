# Model Card: Corridor Exposure SPF & Road-User/Vehicle Typology Severity Suite

**Version:** Research models with corrected study window and verified frozen export

**Modules:** [`corridor_pilot.py`](../src/road_to_safety/corridor_pilot.py), [`typology_severity.py`](../src/road_to_safety/typology_severity.py), [`operational_triage.py`](../src/road_to_safety/operational_triage.py), [`monitor_prospective.py`](../src/road_to_safety/monitor_prospective.py)

---

## 1. Model Family Overview

This card documents the research models developed to complete the *Road to Safety* Recommended Action Plan:

1. **Corridor-Level Safety Performance Functions (`SPF-Poisson` & `SPF-NB2` + Empirical Bayes)**:
   - **Target**: Segment-level Killed or Seriously Injured (KSI) collision count $y_i$ over the 18-year observation window (2006–2023) in the City of Toronto, with motor-vehicle exposure proxy offset $\log(E_i)$ in units of $10^8\text{ VKT}$.
   - **Population**: `11,809` with in-window traffic counts road segments (`1,914.63 km`; `4,221` KSI collisions; `569` fatal collisions) out of `50,083` total Centreline road segments (`6,474.72 km`).
   - **Formulation**:
     $$\log \mu_i = \log(E_i) + \beta_0 + \beta_1 \log(\text{AADT}_i / \overline{\text{AADT}}) + \beta_2 \log(L_i / \bar{L}) + \sum_{c} \gamma_c \mathbb{I}(\text{Class}_i = c)$$
     with Negative Binomial variance $\text{Var}(Y_i) = \mu_i + \alpha \mu_i^2$ ($\hat{\alpha} = 0.7857$) and Empirical Bayes shrinkage $\hat{\lambda}_i^{\text{EB}} = w_i \hat{\mu}_i + (1 - w_i) y_i$, $w_i = 1 / (1 + \hat{\alpha} \hat{\mu}_i)$.

2. **Typology-Enhanced National Collision Severity Model (`M2_full_typology` / `M_post`)**:
   - **Target**: Binary collision fatality indicator `is_fatal` (`1` = fatal collision `C_SEV=1`; `0` = non-fatal injury collision `C_SEV=2`).
   - **Population**: `2,949,846` canonical collisions (`47,793` fatal) from 23 Transport Canada NCDB annual releases (`1999–2021`).
   - **Predictors**:
     - `8` dictionary-validated environmental, temporal, and roadway condition predictors (`C_MNTH`, `C_WDAY`, `C_HOUR`, `C_RCFG`, `C_WTHR`, `C_RSUR`, `C_RALN`, `C_TRAF`).
     - `5` road-user involvement flags from `P_USER` (`has_pedestrian`, `has_bicyclist`, `has_motorcyclist`, `has_passenger`, `has_unknown_user`).
     - `11` vehicle typology and interaction flags from `V_TYPE` and `V_ID` (`has_light_duty`, `has_light_truck_van`, `has_heavy_truck`, `has_road_tractor`, `has_bus`, `has_motorcycle_moped`, `has_bicycle_vehicle`, `has_special_offroad`, `has_unknown_vehicle`, `multi_vehicle`, `heavy_freight_x_vru`).
   - **Estimator**: L2-regularized logistic regression (`C=1.0`, `lbfgs`, natural prevalence) with optional prior-year log-odds intercept recalibration (`M2_full_typology_recal`). Rolling chronological evaluation strictly enforces non-overlapping training and calibration sets (`train_cutoff = cal_year - 1`) with multi-key cache validity `(model_name, train_cutoff, cal_year)` preventing stale delta reuse across differing calibration years.

3. **Retrospective intake proxy (`M_intake`)**:
   - Uses recorded collision month, weekday and hour and five indicators reconstructed from the NCDB (`multi_vehicle`, `has_pedestrian`, `has_bicyclist`, `has_motorcyclist` and `has_heavy_freight`).
   - The experiment measures the discrimination retained by this narrower set. Call-time availability, missingness and actual dispatch outcomes require independent data.

---

## 2. Quantitative Evaluation Summary

### 2.1 Severity Model Benchmark (`Validation 2017–2019` vs. `Test 2020–2021`)

| Split | Model | ROC-AUC | PR-AUC (%) | Log-Loss | Brier Score | ECE |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| **Validation (2017–2019)** | `M0_conditions_only` | 0.6945 | 3.38% | 0.07565 | 0.01499 | 0.00031 |
| **Validation (2017–2019)** | `M_intake` | 0.7130 | 4.08% | 0.07488 | 0.01495 | 0.00049 |
| **Validation (2017–2019)** | `M1_plus_p_user` | 0.7232 | 4.44% | 0.07418 | 0.01492 | 0.00027 |
| **Validation (2017–2019)** | **`M2_full_typology` (`M_post`)** | **0.7692** | **6.16%** | **0.07166** | **0.01478** | **0.00039** |
| **Test (2020–2021)** | `M0_conditions_only` | 0.6958 | 4.15% | 0.09276 | 0.01918 | 0.00370 |
| **Test (2020–2021)** | `M_intake` | 0.7066 | 4.88% | 0.09208 | 0.01913 | 0.00364 |
| **Test (2020–2021)** | `M1_plus_p_user` | 0.7215 | 5.52% | 0.09093 | 0.01906 | 0.00355 |
| **Test (2020–2021)** | **`M2_full_typology` (`M_post`)** | **0.7628** | **7.47%** | **0.08802** | **0.01886** | **0.00353** |

### 2.2 Retrospective Threshold Scenarios (`Test 2020–2021`, `M2_full_typology_recal`)

| Tier | Cost Ratio ($C_{\text{FN}}:C_{\text{FP}}$) | Probability Cutoff ($\tau$) | Alert Volume (%) | Precision (%) | Recall (%) | FP / TP | Relative Risk vs. Routine |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Tier 1** | 10:1 | 0.08828 | 1.10% | **14.27%** | 7.96% | 6.01 | **14.24x** |
| **Tier 2** | 25:1 | 0.03624 | 9.38% | **7.26%** | 34.46% | 12.78 | **6.31x** (Band 2) |
| **Tier 3** | 50:1 | 0.01822 | 28.06% | **4.47%** | 63.50% | 21.38 | **3.06x** (Band 3) |
| *Legacy Flat 80% Recall (`M0`)* | — | 0.01161 | 55.94% | 2.89% | 81.73% | 33.66 | — |

### 2.3 Intake Proxy (`M_intake`) vs. Post-Investigation (`M_post`) Triage Comparison (`Test 2020–2021`)

From [`reports/tables/triage_intake_vs_post_comparison.csv`](../reports/tables/triage_intake_vs_post_comparison.csv):

| Triage Tier | Model Specification & Policy | Cutoff ($\tau$) | Alert Volume (%) | Precision (%) | Recall (%) | FP / TP | Relative Risk vs. Routine |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Tier 1 (10:1)** | `M_post_recal` (optimal validation) | 0.08828 | 1.10% (1,801) | **14.27%** | **7.96%** (257) | 6.01 | **14.24x** |
| | `M_intake_recal` (evaluated at `M_post` cutoff) | 0.08828 | 0.53% (872) | **10.55%** | **2.85%** (92) | 8.48 | **8.87x** |
| | `M_intake_recal` (separately tuned validation) | 0.08777 | 0.55% (892) | **10.43%** | **2.88%** (93) | 8.59 | **9.90x** |
| **Tier 2 (25:1)** | `M_post_recal` (optimal validation) | 0.03624 | 9.38% (15,337) | **7.26%** | **34.46%** (1,113) | 12.78 | **7.24x** |
| | `M_intake_recal` (evaluated at `M_post` cutoff) | 0.03624 | 6.39% (10,457) | **6.20%** | **20.06%** (648) | 15.14 | **5.21x** |
| | `M_intake_recal` (separately tuned validation) | 0.03170 | 9.87% (16,144) | **5.68%** | **28.39%** (917) | 16.61 | **5.39x** |
| **Tier 3 (50:1)** | `M_post_recal` (optimal validation) | 0.01821 | 28.06% (45,903) | **4.47%** | **63.50%** (2,051) | 21.38 | **4.46x** |
| | `M_intake_recal` (evaluated at `M_post` cutoff) | 0.01821 | 27.60% (45,153) | **4.04%** | **56.41%** (1,822) | 23.78 | **3.39x** |
| | `M_intake_recal` (separately tuned validation) | 0.01528 | 35.01% (57,274) | **3.68%** | **65.33%** (2,110) | 26.14 | **3.50x** |

The 10:1 intake proxy identifies 93 of 3,230 fatal collisions (2.88% recall) at 10.43% precision. The full-feature scenario identifies 257 (7.96% recall) at 14.27% precision. The results compare recorded-information sets and hypothetical error costs.

## Intended use and limitations

- The Toronto corridor model supports local screening. It expands short traffic counts from 2006–2023 using segment length and a road network snapshot. The same-year audit covers just 626 of the 6,908 snapped collisions and changes the shortlist. [Coverage and sensitivity](../docs/operational_action_plan_results.md#segment-and-year-coverage).
- National severity estimates apply to recorded fatal and injury collisions. Predictor availability and calibration at the intended decision time require independent assessment. The cost ratios and recorded-code subgroup curves describe hypothetical scenarios. [Intake proxy study](../docs/intake_vs_post_severity_evaluation.md).
- Historical M2 underpredicted fatal collisions in 2020–2021. The annual CSV workflow scores with the exported 1999–2016 M0 and M2 coefficients and optional 2019 intercept adjustments. Checksum mismatches and schema failures are explicit. The 2017–2018 reference defines the drift comparisons. [Annual release workflow](../README.md#annual-release-workflow).
