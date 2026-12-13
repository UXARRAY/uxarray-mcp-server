"""plot writes its PNG where it renders: output_dir/output_path, endpoint defaults."""

from __future__ import annotations

import json
import os
import stat
from concurrent.futures import Future
from typing import Any

import pytest

from uxarray_mcp.core import plot_output
from uxarray_mcp.remote import executor
from uxarray_mcp.remote.config import load_config
from uxarray_mcp.server import tools as t

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
URL = "https://web.example.org/public/me"


def _meta(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    return json.loads(blocks[-1]["text"])


def _artifacts_on_disk(state_dir) -> list[str]:
    root = state_dir / "artifacts"
    return sorted(p.name for p in root.glob("*.png")) if root.exists() else []


# ------------------------------------------------------------------ local


def test_local_output_dir_writes_atomically(state_dir, tmp_path):
    out_dir = tmp_path / "web" / "plots"  # does not exist yet
    blocks = t.plot(
        kind="mesh",
        grid_path="healpix:1",
        width=200,
        height=100,
        output_dir=str(out_dir),
        output_name="mesh.png",
    )
    meta = _meta(blocks)
    target = out_dir / "mesh.png"
    assert target.read_bytes().startswith(PNG_MAGIC)
    assert [p.name for p in out_dir.iterdir()] == ["mesh.png"]  # no temp file left
    written = meta["_provenance"]["artifacts"][0]
    assert written["path"] == str(target) and written["venue"] == "local"
    assert written["url"] is None
    # The local copy is still kept, and the image still comes back.
    assert blocks[0]["type"] == "image" and meta["image_path"].endswith(".png")
    umask = os.umask(0)
    os.umask(umask)
    assert stat.S_IMODE(target.stat().st_mode) == 0o666 & ~umask


def test_default_name_and_output_path(state_dir, tmp_path):
    blocks = t.plot(kind="mesh", grid_path="healpix:1", output_dir=str(tmp_path))
    written = _meta(blocks)["_provenance"]["artifacts"][0]
    assert os.path.basename(written["path"]).startswith("plot_")
    # The worker-side name and the local artifact share one plot id.
    assert os.path.basename(written["path"]) == os.path.basename(
        _meta(blocks)["image_path"]
    )
    path = tmp_path / "sub" / "named"
    t.plot(kind="mesh", grid_path="healpix:1", output_path=str(path))
    assert (tmp_path / "sub" / "named.png").read_bytes().startswith(PNG_MAGIC)


def test_existing_file_is_refused_unless_overwrite(state_dir, tmp_path):
    target = tmp_path / "x.png"
    target.write_bytes(b"keep me")
    before = _artifacts_on_disk(state_dir)
    blocks = t.plot(kind="mesh", grid_path="healpix:1", output_path=str(target))
    payload = _meta(blocks)
    assert payload["outcome"] == "input_required"
    assert payload["refusal"]["failed_checks"][0]["id"] == "plot_output_writable"
    assert "overwrite=True" in payload["refusal"]["failed_checks"][0]["detail"]
    assert target.read_bytes() == b"keep me"
    assert _artifacts_on_disk(state_dir) == before  # nothing stored locally either

    t.plot(kind="mesh", grid_path="healpix:1", output_path=str(target), overwrite=True)
    assert target.read_bytes().startswith(PNG_MAGIC)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_unwritable_directory_is_refused(state_dir, tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        blocks = t.plot(kind="mesh", grid_path="healpix:1", output_dir=str(locked))
    finally:
        locked.chmod(0o700)
    payload = _meta(blocks)
    assert payload["outcome"] == "input_required"
    assert "not writable" in payload["refusal"]["failed_checks"][0]["detail"]
    assert payload["refusal"]["repairs"]
    assert list(locked.iterdir()) == []
    assert _artifacts_on_disk(state_dir) == []


def test_output_name_must_be_bare(state_dir, tmp_path):
    blocks = t.plot(
        kind="mesh",
        grid_path="healpix:1",
        output_dir=str(tmp_path),
        output_name="../escape.png",
    )
    assert _meta(blocks)["outcome"] == "input_required"
    assert not (tmp_path.parent / "escape.png").exists()


def test_return_image_false_omits_the_image_block(state_dir, tmp_path):
    blocks = t.plot(
        kind="mesh",
        grid_path="healpix:1",
        output_dir=str(tmp_path),
        return_image=False,
    )
    assert [b["type"] for b in blocks] == ["text"]
    meta = _meta(blocks)
    assert meta["image_delivery"] == "omitted" and meta["image_size_bytes"] > 0


def test_write_png_applies_mode_and_url(tmp_path):
    root = tmp_path / "pub"
    out = {"dir": str(root), "name": "a b.png", "mode": "0640"}
    out.update(url_base=URL + "/", url_root=str(root))
    path = plot_output.resolve_target(out)
    info = plot_output.write_png(b"png", path, out)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o640
    assert info["url"] == f"{URL}/a%20b.png" and info["mode"] == "0640"


def test_parse_file_mode_accepts_yaml_int_and_string():
    assert plot_output.parse_file_mode("0644") == 0o644
    assert plot_output.parse_file_mode(0o644) == 0o644
    assert plot_output.parse_file_mode(None) is None
    with pytest.raises(ValueError):
        plot_output.parse_file_mode("rw-r--r--")


# ----------------------------------------------------------------- remote


class _InProcessExecutor:
    """Runs the shipped shim in this process, the way a worker would."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def submit(self, fn: Any, op: str, kwargs: dict[str, Any]) -> Future[Any]:
        self.calls.append((op, kwargs))
        fut: Future[Any] = Future()
        try:
            fut.set_result(fn(op, kwargs))
        except Exception as exc:  # pragma: no cover - surfaced through _classify
            fut.set_exception(exc)
        return fut


@pytest.fixture
def remote_ep(monkeypatch, tmp_path, state_dir):
    """An endpoint with plot output settings, its worker run in-process."""
    pub = tmp_path / "public_html" / "me"

    def configure(**extra: Any) -> tuple[_InProcessExecutor, Any]:
        profile = {
            "endpoint_id": "0" * 36,
            "plot_output_dir": str(pub),
            "plot_output_url": URL,
            **extra,
        }
        cfg = tmp_path / "config.yaml"
        import yaml

        cfg.write_text(
            yaml.safe_dump(
                {
                    "hpc": {
                        "execution_mode": "auto",
                        "default_endpoint": "ep",
                        "endpoints": {"ep": profile},
                    }
                }
            )
        )
        monkeypatch.setenv("UXARRAY_MCP_CONFIG", str(cfg))
        stub = _InProcessExecutor()
        monkeypatch.setattr(executor, "_executor_for", lambda _cfg: stub)
        return stub, pub

    return configure


def test_endpoint_config_is_parsed_with_defaults(remote_ep):
    remote_ep(plot_file_mode=0o644)  # unquoted 0644 in YAML is an int
    profile = load_config().endpoints["ep"]
    assert profile.plot_output_dir and profile.plot_output_url == URL
    assert profile.plot_file_mode == "0644" and profile.keep_local_copy is True


def test_remote_plot_writes_to_endpoint_plot_output_dir(remote_ep, state_dir):
    stub, pub = remote_ep(plot_file_mode="0644")
    blocks = t.plot(
        kind="mesh", grid_path="healpix:1", use_remote=True, output_name="m.png"
    )
    meta = _meta(blocks)
    op, kwargs = stub.calls[0]
    assert op == "plot_mesh" and kwargs["output"]["dir"] == str(pub)
    assert (pub / "m.png").read_bytes().startswith(PNG_MAGIC)
    assert stat.S_IMODE((pub / "m.png").stat().st_mode) == 0o644
    remote_art, local_art = meta["_provenance"]["artifacts"]
    assert remote_art["venue"] == "hpc:ep" and remote_art["url"] == f"{URL}/m.png"
    assert remote_art["path"] == str(pub / "m.png")
    assert local_art["venue"] == "local" and local_art["uri"].startswith("file://")
    assert meta["_provenance"]["venue"] == "hpc:ep"
    assert blocks[0]["type"] == "image"


def test_keep_local_copy_false_skips_the_local_store(remote_ep, state_dir):
    _, pub = remote_ep(keep_local_copy=False)
    blocks = t.plot(kind="mesh", grid_path="healpix:1", use_remote=True)
    meta = _meta(blocks)
    assert _artifacts_on_disk(state_dir) == []
    assert "image_path" not in meta and "keep_local_copy: false" in meta["note"]
    [art] = meta["_provenance"]["artifacts"]
    assert "uri" not in art and art["venue"] == "hpc:ep"
    assert art["url"].startswith(URL + "/plot_") and os.path.exists(art["path"])
    # The image still reaches the client inline.
    assert blocks[0]["type"] == "image"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_remote_unwritable_dir_is_refused_not_relocated(remote_ep, state_dir):
    stub, pub = remote_ep()
    pub.parent.mkdir(parents=True)
    pub.parent.chmod(0o500)
    try:
        blocks = t.plot(kind="mesh", grid_path="healpix:1", use_remote=True)
    finally:
        pub.parent.chmod(0o700)
    payload = _meta(blocks)
    assert payload["outcome"] == "input_required"
    assert "the endpoint" in payload["refusal"]["repairs"][0]
    assert _artifacts_on_disk(state_dir) == []


def test_per_call_output_dir_overrides_endpoint_default(remote_ep, tmp_path):
    stub, pub = remote_ep()
    other = tmp_path / "elsewhere"
    blocks = t.plot(
        kind="mesh", grid_path="healpix:1", use_remote=True, output_dir=str(other)
    )
    art = _meta(blocks)["_provenance"]["artifacts"][0]
    assert art["path"].startswith(str(other)) and art["url"] is None
    assert not pub.exists()


def test_local_call_ignores_endpoint_plot_output_dir(remote_ep, state_dir):
    stub, pub = remote_ep()
    blocks = t.plot(kind="mesh", grid_path="healpix:1")
    assert stub.calls == [] and not pub.exists()
    assert len(_meta(blocks)["_provenance"]["artifacts"]) == 1


def test_validate_probes_plot_output_dir(remote_ep, monkeypatch):
    from uxarray_mcp.remote import health

    remote_ep()
    monkeypatch.setattr(health, "worker_probe", lambda *a, **k: {"status": "active"})
    monkeypatch.setattr(health, "all_manager_statuses", lambda *a, **k: [])
    out = t.endpoint(action="validate", endpoint="ep")
    assert out["plot_output_dir"]["writable"] is True and out["passed"] is True


# ------------------------------------------------- review regressions


def test_name_taken_during_render_is_not_clobbered(tmp_path):
    target = str(tmp_path / "race.png")
    spec = {"dir": str(tmp_path), "name": "race.png", "overwrite": False}
    assert plot_output.resolve_target(spec) == target
    with open(target, "wb") as fh:  # another call wins the name mid-render
        fh.write(b"first")
    with pytest.raises(plot_output.PlotOutputError, match="created while"):
        plot_output.write_png(PNG_MAGIC, target, spec)
    with open(target, "rb") as fh:
        assert fh.read() == b"first"
    assert [p.name for p in tmp_path.iterdir()] == ["race.png"]  # no temp left


def test_no_clobber_refuses_without_hard_links(tmp_path, monkeypatch):
    def no_links(*_a: Any, **_k: Any) -> None:
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(os, "link", no_links)
    target = str(tmp_path / "p.png")
    with pytest.raises(plot_output.PlotOutputError, match="hard links"):
        plot_output.write_png(PNG_MAGIC, target, {"overwrite": False})
    assert list(tmp_path.iterdir()) == []  # no placeholder, no temp left
    info = plot_output.write_png(PNG_MAGIC, target, {"overwrite": True})
    assert info["path"] == target


def test_default_mode_does_not_touch_the_process_umask(tmp_path, monkeypatch):
    def forbidden(*_a: Any) -> int:
        raise AssertionError("os.umask must not be called")

    before = os.umask(0o022)
    try:
        monkeypatch.setattr(os, "umask", forbidden)
        info = plot_output.write_png(PNG_MAGIC, str(tmp_path / "m.png"), {})
    finally:
        monkeypatch.undo()
        os.umask(before)
    assert info["mode"] == "0644"
    assert stat.S_IMODE((tmp_path / "m.png").stat().st_mode) == 0o644


def test_output_dir_equal_to_the_artifact_store_is_written_once(state_dir, monkeypatch):
    store = state_dir / "artifacts"
    store.mkdir(parents=True)
    writes: list[str] = []
    real = t._store_png
    monkeypatch.setattr(
        t, "_store_png", lambda *a, **k: writes.append("store") or real(*a, **k)
    )
    blocks = t.plot(kind="mesh", grid_path="healpix:1", output_dir=str(store))
    meta = _meta(blocks)
    [art] = meta["_provenance"]["artifacts"]
    assert writes == []
    assert art["uri"].startswith("file://") and os.path.exists(art["path"])
    assert meta["image_path"] == art["path"]
    assert _artifacts_on_disk(state_dir) == [os.path.basename(art["path"])]


def test_plot_is_annotated_as_writing():
    from uxarray_mcp.server.registry import build_registry

    meta = build_registry().get_tool("plot").metadata
    assert meta.read_only_hint is False
    assert meta.idempotent_hint is False
    # overwrite=True can replace an existing file.
    assert meta.destructive_hint is True


def test_redeemed_plot_with_output_error_is_refused(monkeypatch):
    monkeypatch.setattr(
        executor, "redeem", lambda *_a, **_k: {"output_error": "/x is not writable"}
    )
    out = t.get_operation("op_123")
    assert out["outcome"] == "input_required"
    assert "/x is not writable" in json.dumps(out)


def test_validate_probe_uses_the_probe_timeout(remote_ep, monkeypatch):
    from uxarray_mcp.remote import health

    remote_ep()
    monkeypatch.setattr(health, "worker_probe", lambda *a, **k: {"status": "active"})
    monkeypatch.setattr(health, "all_manager_statuses", lambda *a, **k: [])
    seen: dict[str, Any] = {}
    real = executor.submit

    def spy(op: str, kwargs: dict[str, Any], **kw: Any) -> dict[str, Any]:
        seen[op] = kw.get("timeout_seconds")
        return real(op, kwargs, **kw)

    monkeypatch.setattr(executor, "submit", spy)
    t.endpoint(action="validate", endpoint="ep", probe_timeout_seconds=7)
    assert seen["probe_plot_dir"] == 7


def test_validate_does_not_pass_on_an_unfinished_probe(remote_ep, monkeypatch):
    from uxarray_mcp.remote import health

    remote_ep()
    monkeypatch.setattr(health, "worker_probe", lambda *a, **k: {"status": "active"})
    monkeypatch.setattr(health, "all_manager_statuses", lambda *a, **k: [])
    monkeypatch.setattr(
        executor,
        "submit",
        lambda *a, **k: {"status": "running", "operation_id": "op_9"},
    )
    out = t.endpoint(action="validate", endpoint="ep", probe_timeout_seconds=1)
    assert out["plot_output_dir"]["writable"] is None
    assert out["passed"] is False


class _SlowFuture(Future):
    """Times out the caller once, then yields the finished worker result."""

    def __init__(self, done: Future[Any]) -> None:
        super().__init__()
        self._done, self._first = done, True

    def result(self, timeout: float | None = None) -> Any:
        if self._first:
            self._first = False
            raise TimeoutError
        return self._done.result(timeout)


class _SlowExecutor(_InProcessExecutor):
    def submit(self, fn: Any, op: str, kwargs: dict[str, Any]) -> Future[Any]:
        return _SlowFuture(super().submit(fn, op, kwargs))


def _timed_out_plot(remote_ep, monkeypatch, **plot_kwargs: Any):
    _, pub = remote_ep()
    monkeypatch.setattr(executor, "_executor_for", lambda _cfg: _SlowExecutor())
    first = _meta(
        t.plot(kind="mesh", grid_path="healpix:1", use_remote=True, **plot_kwargs)
    )
    assert first["status"] == "running"
    return first["operation_id"], pub


def test_redeemed_plot_is_delivered_like_a_finished_one(
    remote_ep, monkeypatch, state_dir
):
    op_id, pub = _timed_out_plot(
        remote_ep, monkeypatch, output_name="late.png", return_image=False
    )
    blocks = t.get_operation(op_id)
    assert isinstance(blocks, list)
    meta = _meta(blocks)
    assert "png" not in meta and meta["image_delivery"] == "omitted"
    remote_art, local_art = meta["_provenance"]["artifacts"]
    assert remote_art["venue"] == "hpc:ep" and remote_art["path"] == str(
        pub / "late.png"
    )
    assert local_art["venue"] == "local"
    assert _artifacts_on_disk(state_dir) == [os.path.basename(local_art["path"])]


def test_redeemed_plot_still_refuses_an_existing_destination(remote_ep, monkeypatch):
    op_id, pub = _timed_out_plot(remote_ep, monkeypatch, output_name="taken.png")
    assert isinstance(t.get_operation(op_id), list)  # first one is written
    op2, _ = _timed_out_plot(remote_ep, monkeypatch, output_name="taken.png")
    refused = t.get_operation(op2)
    assert refused["outcome"] == "input_required"
    assert op2 not in t._plot_deliveries


def test_keep_local_copy_false_creates_no_local_store(remote_ep, state_dir):
    remote_ep(keep_local_copy=False)
    t.plot(kind="mesh", grid_path="healpix:1", use_remote=True)
    assert not (state_dir / "artifacts").exists()


def test_temp_file_is_private_while_written_when_a_mode_is_set(tmp_path, monkeypatch):
    seen: list[int] = []
    real_fdopen = os.fdopen

    def spy(fd: int, *a: Any, **kw: Any) -> Any:
        seen.append(stat.S_IMODE(os.fstat(fd).st_mode))
        return real_fdopen(fd, *a, **kw)

    monkeypatch.setattr(plot_output.os, "fdopen", spy)
    before = os.umask(0o022)
    try:
        info = plot_output.write_png(
            PNG_MAGIC, str(tmp_path / "p.png"), {"mode": "0640"}
        )
    finally:
        os.umask(before)
    assert seen == [0o600]
    assert info["mode"] == "0640"
    assert stat.S_IMODE((tmp_path / "p.png").stat().st_mode) == 0o640


def test_get_operation_is_annotated_as_writing():
    from uxarray_mcp.server.registry import build_registry

    registry = build_registry()
    meta = registry.get_tool("get_operation").metadata
    assert meta.read_only_hint is False
    assert meta.destructive_hint is False
    others = ("export", "session", "endpoint", "inspect_dataset", "compute")
    assert not any(registry.get_tool(n).metadata.destructive_hint for n in others)
