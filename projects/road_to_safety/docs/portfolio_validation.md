# Portfolio verification

Completed November 5, 2026.

The independent comparison validation passed for 132 model fits, including 120 tree fits, frozen selection, thresholds, probability metrics, restored predictions and calibration bins. It also verified the complete permutation grid. The 61 existing regression tests passed.

The two new notebooks executed all three code cells each without errors. The geographic joins match all 13 jurisdictions and the Canada benchmark. The six populated policy pages were rendered and visually inspected. Browser review confirmed the final technical results and public selectors. Keyboard access and a 390px responsive map were checked.

The [delivery receipt](../reports/portfolio/verification.json) records final artifact hashes. Research evidence remains in the versioned experiment receipt and [model card](../models/tree_comparison_v1_card.md).

The map uses generalized 2021 cartographic geometry with polygon parts below 25 square kilometres omitted for display. Outcome prediction remains conditional on recorded casualty collisions. The later evaluation reuses previously inspected years.

The November 23, 2026 refresh corrected the Toronto cohort and exposure assumptions and updated the threshold and drift labels. The local suite passed 129 full checks. The six-page brief and desktop and mobile report views were rechecked. The refreshed receipt binds the new files and confirms the ZIP contains the exact versions of the three deliverables.

`make verify-reports` compares the public story’s national series and geography with the checked-in sources and validates the four published deliverable hashes and ZIP contents. `make report-rts` rebuilds from the local experiment outputs. A rebuild can change file hashes. Review the rebuilt artifacts before refreshing the publication receipt.

The corridor and monitor refresh rebuilt the portfolio and updated the delivery hashes. The policy PDF still has six pages, and its revised Toronto coverage paragraph was visually checked. The public story is checked against the Toronto coverage and monitoring status tables. The report uses the saved catalog snapshot for the refreshed monitor run.
