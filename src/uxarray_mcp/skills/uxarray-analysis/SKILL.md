---
name: uxarray-analysis
description: Analyse unstructured-mesh climate and weather data (MPAS, E3SM, ICON, UGRID, SCRIP, Exodus, HEALPix) with the UXarray MCP tools. Use when asked to inspect a mesh or dataset, compute areas, zonal or temporal statistics, vorticity or divergence, compare model runs, remap, subset a region, plot, or export results.
---

# Unstructured-mesh analysis with UXarray MCP

Every tool returns JSON with `status`, `warning_codes`, `preconditions` and
`_provenance`. Read those before reading the numbers.

## Order of work

1. **Find files.** `list_datasets(directory=...)` reads headers only, so it is
   cheap even on very large directories. It reports `role` (grid, data,
   grid+data), `n_face`, `size_class` and face-centred variables.
2. **Inspect once.** `inspect_dataset(grid_path=..., data_path=...)` gives
   topology, `mesh_coverage` (global or regional), variables with units, and a
   NaN/fill `validation` block. `first_look=True` adds face areas, a zonal mean
   and two plots in the same call. Check `size_class` and `plot_hint` before
   asking for more plots.
3. **Register if you will reuse it.** `session(action="create")` and then
   `session(action="register", grid_path=..., data_path=...)` return a
   `session_id` and `dataset_handle` to pass instead of repeating paths.
4. **Compute.** `compute(statistic=...)` covers `area`, `zonal_mean`,
   `zonal_anomaly`, `azimuthal_mean`, `temporal_mean`, `anomaly`,
   `ensemble_mean` and `ensemble_spread`. `vector_calc(operation=...)` covers
   `gradient`, `curl` and `divergence`. `compare` gives area-weighted bias,
   rmse and pattern correlation between two files on one mesh.
5. **Narrow or move.** `subset(shape=...)` and `remap(...)` return a
   `result_handle`. Pass it to `plot`, `export` or another tool rather than
   re-reading the file.
6. **Show and save.** `plot(kind="mesh" | "field" | "profile" | "temporal_mean")`
   and `export(format="netcdf" | "csv")`.

For a numbered plan with the exact calls, call `guide(topic=...)` with one of
`first_look`, `vorticity`, `cyclone_structure`, `eddy_activity`,
`model_evaluation`, `climatology_anomaly` or `hpc_diagnose`.

## Refusals are answers

When a physical precondition fails, the tool returns
`outcome: "input_required"` with `refusal.failed_checks` and `repairs`
instead of a number. Common causes: an area without `sphere_radius`
(use 6371000 for Earth), curl or divergence on variables without velocity
units, a subset that selects nothing, or a remap target outside the source.

Apply the repair it names. Pass
`acknowledge="i-understand-this-result-may-not-be-physical"` only when the
user accepts an unverified result. The output then carries
`status: "unverified"` and `physically_interpretable: false`, and you should
say so when reporting it.

## Choices that change the science

- Longitudes are -180..180. An empty bbox subset usually means a 0..360 box.
- `subset(shape="bbox")` keeps faces whose whole footprint fits, which is
  stricter than centre-in-box.
- Only `remap(method="conservative")` (YAC) preserves the integral. Every
  other method carries `REMAP_METHOD_NOT_CONSERVATIVE`; do not use it for
  fluxes or budgets.
- `vector_calc` needs face-centred input. Move node-centred fields first with
  `remap(destination="face", statistic="mean")`.
- Meshes above 200 000 faces are rasterized when plotted; that is expected.

## Reporting

State the venue (`_provenance.venue`), any `warning_codes`, and the units.
Distinguish an offset (bias) from a structural mismatch (low pattern
correlation) when comparing runs.
