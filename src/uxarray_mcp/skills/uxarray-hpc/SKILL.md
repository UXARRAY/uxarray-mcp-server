---
name: uxarray-hpc
description: Run UXarray MCP tools on data that lives on an HPC cluster through a Globus Compute endpoint, and diagnose endpoint failures. Use when a path is on a cluster (/lcrc/, /glade/, /gpfs/), a result says status running or error with an error_code, or the user asks whether their endpoint or YAC remapping works.
---

# Cluster data with UXarray MCP

The same tools run on a cluster without copying data. A path that starts with
a registered `--path-prefix` (for example `/lcrc/` or `/glade/`) is routed to
that endpoint automatically; `use_remote=True` with `endpoint=<name>` forces
it. Remote results report `_provenance.venue: "hpc:<name>"`.

## Check before a long analysis

1. `endpoint(action="status")` gives the manager state of every configured
   endpoint and a worker probe with node, Python, uxarray and server versions.
   A cold scheduler-backed endpoint can take a minute to answer.
2. `endpoint(action="validate", path="<a file on the cluster>")` reads that
   file's header on the worker and reports `passed`.
3. `endpoint(action="check_yac")` before any conservative remap. It reports
   `conservative_remap_available`.

## Long calls

A remote call that outlives its timeout returns
`{"status": "running", "operation_id": "op_..."}`. Collect it with
`get_operation(operation_id=..., wait_seconds=60)` rather than re-submitting.

## Error codes and what to do

| `error_code` | Meaning | Action |
|---|---|---|
| `ENDPOINT_OFFLINE` | Endpoint manager not running | User starts or restarts the endpoint on the cluster |
| `NO_WORKER` | Manager registered, scheduler allocation ended | Retry in a minute; restart if it persists |
| `WORKER_LOST` | Worker died mid-task (memory or MPI) | Smaller request, or a bigger allocation |
| `FILE_NOT_FOUND_ON_WORKER` | Path does not exist on the cluster | Check the path with `endpoint(action="probe_path")` |
| `WORKER_MISSING_PACKAGE` | Worker cannot import `uxarray_mcp` or `uxarray` | `pip install --no-deps --upgrade uxarray-mcp` in the worker env, then restart |
| `HPC_EXTRA_MISSING` | The server's own machine lacks `globus-compute-sdk`; nothing reached the worker | User runs `pip install "uxarray-mcp[hpc]"` where the server runs |
| `REMOTE_FAILED` | The tool itself failed on the worker | Read the message; it is the same error a local run would give |

Version drift between the local server and the worker shows in the status
probe. Ask the user to update the worker environment when they differ.

Endpoints are registered from the shell, not through a tool:
`uxarray-mcp endpoints add <name> <uuid> --path-prefix /glade/`, then
`uxarray-mcp doctor --endpoint <name>`. An endpoint is shell access as the
user, so never suggest sharing one.
