"""scripts/endpoint.sh writes the globus-compute-endpoint 4.x config layout."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "endpoint.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _run(home: Path, venv: Path, verb: str, **env: str) -> subprocess.CompletedProcess:
    base = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "VENV": str(venv),
    }
    return subprocess.run(
        ["bash", str(SCRIPT), verb],
        env=base | env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def ep(tmp_path):
    home = tmp_path / "home"
    ep_dir = home / ".globus_compute" / "uxarray"
    ep_dir.mkdir(parents=True)
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "activate").touch()
    return home, venv, ep_dir


def test_configure_keeps_engine_out_of_config_yaml(ep):
    jinja2 = pytest.importorskip("jinja2")
    from jinja2.sandbox import SandboxedEnvironment

    home, venv, ep_dir = ep
    extra = 'export FOO="{{ not_a_var }}"\necho "{% if x %}" # {# c #}'
    result = _run(
        home,
        venv,
        "configure",
        SCHEDULER="slurm",
        ACCOUNT="proj",
        QUEUE="debug",
        AMQP_PORT="443",
        WORKER_INIT_EXTRA=extra,
    )
    assert result.returncode == 0, result.stderr

    core = yaml.safe_load((ep_dir / "config.yaml").read_text())
    assert core == {"display_name": "uxarray", "amqp_port": 443}

    template = (ep_dir / "user_config_template.yaml.j2").read_text()
    # Rendered the way the endpoint renders it: sandboxed, undefined is an error.
    env = SandboxedEnvironment(undefined=jinja2.StrictUndefined)
    user = yaml.safe_load(env.from_string(template).render())
    assert user["idle_heartbeats_soft"] == 10
    assert user["engine"]["type"] == "GlobusComputeEngine"
    provider = user["engine"]["provider"]
    assert provider["type"] == "SlurmProvider"
    assert provider["account"] == "proj"
    lines = provider["worker_init"].splitlines()
    assert lines[0] == "unset PYTHONPATH"
    assert "unset PMI_FD PMI_RANK PMI_SIZE" in lines
    assert provider["worker_init"].rstrip("\n").endswith(extra)


def test_check_flags_old_layout(ep):
    home, venv, ep_dir = ep
    (ep_dir / "config.yaml").write_text(
        "display_name: uxarray\nengine:\n  type: GlobusComputeEngine\n"
    )
    result = _run(home, venv, "check")
    assert result.returncode != 0
    assert "engine block (old layout)" in result.stdout


def test_check_accepts_new_layout(ep):
    home, venv, ep_dir = ep
    assert _run(home, venv, "configure").returncode == 0
    result = _run(home, venv, "check")
    assert "[ok ] config -- ~/.globus_compute/uxarray/user_config_template.yaml.j2" in (
        result.stdout
    )
