# Retrospective intake proxy and full typology comparison

Both models estimate fatal severity among **recorded casualty collisions**. The archive contains collision timing and completed report fields. It contains no emergency call or dispatch records. The experiment asks how much discrimination survives when the full model is restricted to variables that a future call-intake study might collect.

| Model | Information used |
| --- | --- |
| `M0_conditions_only` | Three collision timing fields and five condition or roadway fields |
| `M_intake` | Month, weekday and hour of collision plus reconstructed multi-vehicle, pedestrian, bicyclist, motorcyclist and heavy-freight indicators |
| `M1_plus_p_user` | M0 plus five person-type flags |
| `M_post` (`M2_full_typology`) | M1 plus 11 vehicle and interaction flags |

The models use L2 logistic regression at the observed class balance. The fixed comparison fits 1999–2016, tests thresholds on 2017–2019 (330,376 collisions) and evaluates on 2020–2021 (163,580, including 3,230 fatal). The recalibrated models use an intercept shift estimated on 2019. The separately reported rolling evaluation uses distinct training, calibration and evaluation years.

## Model discrimination

The table below summarizes performance across the validation and out-of-time test partitions (extracted from [`reports/tables/typology_model_comparison.csv`](../reports/tables/typology_model_comparison.csv)):

| Dataset split | Model | ROC-AUC | Average precision | Log loss | Brier score | O/E |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 2017–2019 validation | `M0_conditions_only` | 0.6945 | 3.38% | 0.07565 | 0.01499 | 0.981 |
| 2020–2021 test | `M0_conditions_only` | 0.6958 | 4.15% | 0.09276 | 0.01918 | 1.227 |
| 2017–2019 validation | `M_intake` | 0.7130 | 4.08% | 0.07488 | 0.01495 | 0.970 |
| 2020–2021 test | `M_intake` | 0.7066 | 4.88% | 0.09208 | 0.01913 | 1.207 |
| 2017–2019 validation | `M1_plus_p_user` | 0.7232 | 4.44% | 0.07418 | 0.01492 | 0.983 |
| 2020–2021 test | `M1_plus_p_user` | 0.7215 | 5.52% | 0.09093 | 0.01906 | 1.219 |
| 2017–2019 validation | `M2_full_typology` | 0.7692 | 6.16% | 0.07166 | 0.01478 | 0.990 |
| 2020–2021 test | `M2_full_typology` | 0.7628 | 7.47% | 0.08802 | 0.01886 | 1.210 |

## Threshold comparison

The three comparisons use hypothetical false-negative to false-positive cost ratios and the same 2020–2021 collision cohort.

Results are compared under two regimes:
1. **At `M_post` Cutoff**: Applying the exact decision cutoff derived for `M_post` directly to `M_intake`.
2. **Tuned Validation**: Allowing `M_intake` to optimize its own threshold on 2017–2019 validation data under the same cost ratio.

Data from [`reports/tables/triage_intake_vs_post_comparison.csv`](../reports/tables/triage_intake_vs_post_comparison.csv):

| Assumed cost scenario | Model Specification & Policy | Decision Cutoff ($\tau$) | Alert Rate (%) | Flagged Crashes | Precision (%) | Fatal Recall (%) | True Fatals Flagged | FP / TP Ratio | Relative Risk vs. Routine | Net Benefit per 10k Crashes |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Tier 1 (10:1)** | `M_post_recal` (optimal validation) | 0.08828 | 1.10% | 1,801 | **14.27%** | **7.96%** | 257 | 6.01 | **14.24x** | **+6.27** |
|  | `M_intake_recal` (at `M_post` cutoff) | 0.08828 | 0.53% | 872 | **10.55%** | **2.85%** | 92 | 8.48 | **8.87x** | +0.86 |
| | `M_intake_recal` (tuned validation) | 0.08777 | 0.55% | 892 | **10.43%** | **2.88%** | 93 | 8.59 | **9.90x** | +0.80 |
| **Tier 2 (25:1)** | `M_post_recal` (optimal validation) | 0.03624 | 9.38% | 15,337 | **7.26%** | **34.46%** | 1,113 | 12.78 | **7.24x** | **+33.26** |
|  | `M_intake_recal` (at `M_post` cutoff) | 0.03624 | 6.39% | 10,457 | **6.20%** | **20.06%** | 648 | 15.14 | **5.21x** | +15.63 |
| | `M_intake_recal` (tuned validation) | 0.03170 | 9.87% | 16,144 | **5.68%** | **28.39%** | 917 | 16.61 | **5.39x** | +18.82 |
| **Tier 3 (50:1)** | `M_post_recal` (optimal validation) | 0.01821 | 28.06% | 45,903 | **4.47%** | **63.50%** | 2,051 | 21.38 | **4.46x** | **+71.77** |
|  | `M_intake_recal` (at `M_post` cutoff) | 0.01821 | 27.60% | 45,153 | **4.04%** | **56.41%** | 1,822 | 23.78 | **3.39x** | +58.40 |
| | `M_intake_recal` (tuned validation) | 0.01528 | 35.01% | 57,274 | **3.68%** | **65.33%** | 2,110 | 26.14 | **3.50x** | +61.54 |

---

## Interpretation and follow-up evidence

The separately tuned 10:1 intake proxy flagged 892 recorded collisions and identified 93 of 3,230 fatal collisions. The full typology model flagged 1,801 and identified 257. The difference in totals does not establish that the two models flag nested sets. These results estimate the value of recorded information for a research model.

A call-intake validation would need an independent linked cohort with timestamps for when each variable became known, a measure of real-time missingness and coding accuracy, and outcomes for the intended decision. It would compare against existing practice and evaluate calibration, alert burden, precision and recall by setting and road-user group. The observed thresholds rely on assumed costs and remain research scenarios.

[Model comparison](../reports/tables/typology_model_comparison.csv) · [Threshold comparison and counts](../reports/tables/triage_intake_vs_post_comparison.csv) · [Model card](../models/typology_and_corridor_card.md)
