# Bicycle tests

Run from `projects/bicycles/`:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

`test_grains.py` exercises duplicate source rows, multiple bicycles in one event, retention of other road users, source/year-scoped identities, unresolved/dummy identities and conflicting role/outcome alternatives. It uses synthetic fixtures.

`test_online.py` rejects incomplete periods and non-additive categories, then checks the versioned public aggregate series against the correct person/vehicle annual contexts. It deliberately preserves their observed 2020 difference.

`test_corridor_and_notebooks.py` exercises the actual corridor query with a small Parquet fixture, including tie handling, length eligibility and missing exposure. It also verifies that a mismatched Parquet or CSV, a missing source, or a manifest without checksums leaves the previous report untouched. Full checks rebuild reports in a temporary directory from the local bicycle build and verified Road to Safety pilot data, check both tables for deterministic results, and verify national co-involvement counts. Notebook structure checks also run in fixture mode. `test_build.py` verifies that a missing source or failed export preserves every file in the previous build.

From the repository root, `make verify` runs fixtures and `make verify-full` requires the local `data/derived/build.duckdb` and the refreshed Road to Safety corridor and typology outputs. See [the build guide](../README.md) and [Road to Safety reproduction instructions](../../road_to_safety/docs/operational_action_plan_results.md#reproduce-and-verify).

The real-data build and analysis also run direct coverage, uniqueness, event replication and road-user additivity checks. See `docs/validation.md` for what those checks establish and leave unresolved.
