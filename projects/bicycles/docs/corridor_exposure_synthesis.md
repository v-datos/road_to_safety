# Toronto corridor screening and national bicycle collision severity

The Toronto analysis uses 2006–2023 collisions and short traffic counts from the same period. Across the Centreline snapshot, **830** snapped KSI (killed or seriously injured) collisions involve cyclists. **453** occurred on segments with at least one short motor-vehicle count during the period. Counts are expanded to estimated motor-vehicle kilometres for screening. Per-kilometre counts describe spatial concentration over the whole study period, using monitored or network length as labelled.

| Road class | Cyclist KSI on segments with counts | Cyclist KSI per 100M proxy motor-vehicle km | Cyclist KSI per monitored km | Network cyclist KSI |
| --- | ---: | ---: | ---: | ---: |
| Major arterial | 283 | 0.458 | 0.609 | 441 |
| Minor arterial | 105 | 0.675 | 0.440 | 193 |
| Collector | 40 | 0.439 | 0.108 | 90 |
| Local | 25 | 0.457 | 0.033 | 95 |

Major and minor arterials account for 388 of 453 cyclist KSI collisions on segments with an in-window count (85.65%). Minor arterials have the highest pooled screening ratio per proxy motor-vehicle kilometre among these classes. Major arterials have the greatest concentration per monitored kilometre. [Road-class results](../reports/tables/toronto_cyclist_corridor_exposure_by_class.csv).

## Corridor ranks and coverage

With pooled in-window counts, Bloor St W has the highest monitored cyclist KSI count (26). Spadina Ave has the highest exposure proxy ratio (12 collisions and 6.276 per 100 million proxy km). College St has 17 collisions across 4.13 km of network and only 0.067 km with a short count, illustrating why the full network counts matter. [Corridor table](../reports/tables/toronto_top_cyclist_ksi_corridors.csv).

Requiring a matching traffic count on the same segment and in the same year covers only **62 of 830 cyclist KSI collisions (7.5%)**. The mean and median count scenarios both leave Bloor St W and Yonge St as the two corridors meeting the minimum length, exposure proxy and cyclist collision thresholds. Bloor St W ranks first under either aggregation. Spadina Ave falls outside the eligible matched cohort. [Matched rankings](../../road_to_safety/reports/tables/toronto_matched_year_corridor_sensitivity.csv) · [Annual coverage](../../road_to_safety/reports/tables/toronto_exposure_annual_coverage.csv).

The denominators estimate motor-vehicle travel using short counts. Cyclist travel volumes and observed annual motor-vehicle distance would be needed to estimate cyclist risk per trip or cyclist-kilometre. Street geometry and collisions near intersections introduce additional uncertainty. [Shared methodology](../../road_to_safety/docs/operational_action_plan_results.md#phase-1-toronto-corridor-exposure-screening).

## National Co-Involved Vehicle Lethality & Typology Discrimination Synthesis

Linking the national NCDB microdata (`data/derived/build.duckdb`, `68,687` unique bicycle collisions and `614` fatal bicycle collisions across `2010–2021`) with the national `M2_full_typology` severity model (`typology_odds_ratios.csv`, `typology_subgroup_performance.csv`) documents fatal shares among recorded bicycle collisions by co-involved vehicle group:

| Co-Involved Vehicle Group (`2010–2021`) | Unique Bicycle Collisions | Share of Bicycle Collisions (%) | Fatal Bicycle Collisions | Share of Fatal Bicycle Collisions (%) | Collision Fatality Rate (%) | Lethality Multiplier vs. Light-Duty |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Light-duty vehicle (`V_TYPE=01`)** | 61,698 | **89.82%** | 437 | 71.17% | **0.708%** | **1.00x (ref)** |
| **Cargo or other light truck/van (`V_TYPE=05,06`)** | 2,415 | 3.52% | 34 | 5.54% | **1.408%** | **1.99x** |
| **Bus (`V_TYPE=09,10,11`)** | 918 | 1.34% | 16 | 2.61% | **1.743%** | **2.46x** |
| **Heavy unit truck (`V_TYPE=07`)** | 1,102 | 1.60% | 84 | 13.68% | **7.623%** | **10.76x** |
| **Road tractor (`V_TYPE=08`)** | 307 | 0.45% | 41 | 6.68% | **13.355%** | **18.86x** |
| **Heavy freight combined (`V_TYPE=07,08`)** | 1,409 | **2.05%** | 125 | **20.36%** | **8.872%** | **12.53x** |

The 2020–2021 national bicyclist subgroup has ROC-AUC 0.6810 with conditions only and 0.7576 with recorded road-user and vehicle typologies. The 2017–2019 validation comparison moves from 0.6901 to 0.7852. These are estimates of severity conditional on a recorded casualty collision. Co-involvement shows that a vehicle type was recorded in the same event and leaves impact and fault undetermined. [Subgroup model table](../../road_to_safety/reports/tables/typology_subgroup_performance.csv).
