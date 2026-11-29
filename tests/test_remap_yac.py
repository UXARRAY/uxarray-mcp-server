"""Every YAC method through the real remap tool (run with -m yac).

Needs YAC's Python bindings importable (scripts/build_yac_local.sh). The
methods ncc, rbf and bernstein_bezier need YAC >= 3.21 via uxarray >= 2026.11.
"""

from __future__ import annotations

import importlib.util
import warnings

import numpy as np
import pytest
import uxarray as ux
import xarray as xr

from uxarray_mcp.core.remap import yac_smoke
from uxarray_mcp.core.remap_backend import YAC_METHODS
from uxarray_mcp.server import tools

pytestmark = [
    pytest.mark.yac,
    pytest.mark.skipif(
        importlib.util.find_spec("yac") is None, reason="YAC is not importable"
    ),
]


@pytest.fixture(scope="module")
def smooth_field(tmp_path_factory):
    lat = ux.Grid.from_healpix(zoom=3).face_lat.values
    path = tmp_path_factory.mktemp("yac") / "t.nc"
    values = 280.0 + 20.0 * np.cos(np.deg2rad(lat))
    xr.Dataset({"t": (("n_face",), values, {"units": "K"})}).to_netcdf(path)
    return str(path)


def test_conservative_smoke_preserves_a_constant_field():
    out = yac_smoke()
    assert out["conservative_ok"], out
    assert out["max_abs_error"] < 1e-9


@pytest.mark.parametrize("method", YAC_METHODS)
def test_every_yac_method_remaps_through_the_tool(method, smooth_field, state_dir):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        out = tools.remap(
            variable_name="t",
            grid_path="healpix:3",
            data_path=smooth_field,
            target_grid_path="healpix:2",
            method=method,
        )
    assert out["method"] == f"yac:{method}"
    assert out["outcome"] == "complete", out
    handle = tools.session(action="result", result_handle=out["result_handle"])
    assert handle["status"] in ("complete", "warning")
    if method == "conservative":
        assert out["warning_codes"] == []
    else:
        assert "REMAP_METHOD_NOT_CONSERVATIVE" in out["warning_codes"]
