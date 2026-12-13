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
    assert (
        "[ok ] config -- ~/.globus_compute/uxarray/config.yaml + "
        "user_config_template.yaml.j2"
    ) in result.stdout


def test_check_requires_config_yaml(ep):
    home, venv, ep_dir = ep
    assert _run(home, venv, "configure").returncode == 0
    (ep_dir / "config.yaml").unlink()
    result = _run(home, venv, "check")
    assert result.returncode != 0
    assert "no ~/.globus_compute/uxarray/config.yaml" in result.stdout
    assert "[ok ] config" not in result.stdout


@pytest.mark.parametrize("tag", ["{% endraw %}", "{%- endraw -%}", "{%endraw%}"])
def test_configure_refuses_a_literal_endraw(ep, tag):
    home, venv, ep_dir = ep
    result = _run(home, venv, "configure", WORKER_INIT_EXTRA=f'echo "{tag}"')
    assert result.returncode == 1
    assert "endraw" in result.stderr
    assert not (ep_dir / "config.yaml").exists()
    assert not (ep_dir / "user_config_template.yaml.j2").exists()


def _stub(bindir: Path, name: str, body: str) -> None:
    path = bindir / name
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(0o755)


def _no_tmux_path(bindir: Path) -> str:
    # Keep coreutils, drop any tmux the host has, put the stubs first.
    keep = [
        d
        for d in os.environ["PATH"].split(os.pathsep)
        if d and not (Path(d) / "tmux").exists()
    ]
    return os.pathsep.join([str(bindir), *keep])


@pytest.fixture
def stubs(ep, tmp_path):
    home, venv, ep_dir = ep
    bindir = tmp_path / "stubs"
    bindir.mkdir()
    calls = tmp_path / "calls.log"
    return home, venv, bindir, calls


def test_start_under_screen_does_not_launch_a_second_session(stubs):
    home, venv, bindir, calls = stubs
    # Real `screen -ls` exits 1 even when it lists sessions; under pipefail a
    # piped grep would miss the match and start a duplicate endpoint.
    _stub(
        bindir,
        "screen",
        f'echo "screen $*" >> "{calls}"\n'
        'if [[ "$1" == -ls ]]; then\n'
        '  printf "There is a screen on:\\n\\t123.uxarray-endpoint\\t(Detached)\\n"\n'
        "  exit 1\n"
        "fi\n",
    )
    result = _run(home, venv, "start", PATH=_no_tmux_path(bindir))
    assert result.returncode == 0, result.stderr
    assert "already exists" in result.stdout
    assert "-dmS" not in calls.read_text()


def test_start_under_screen_launches_when_absent(stubs):
    home, venv, bindir, calls = stubs
    _stub(
        bindir,
        "screen",
        f'echo "screen $*" >> "{calls}"\n'
        'if [[ "$1" == -ls ]]; then echo "No Sockets found"; exit 1; fi\n',
    )
    result = _run(home, venv, "start", PATH=_no_tmux_path(bindir))
    assert result.returncode == 0, result.stderr
    assert "screen -dmS uxarray-endpoint bash -lc" in calls.read_text()
    assert "_do_start; exec bash -l" in calls.read_text()


def test_start_without_tmux_or_screen_prints_nohup(stubs):
    home, venv, bindir, _ = stubs
    path = os.pathsep.join(
        d
        for d in _no_tmux_path(bindir).split(os.pathsep)
        if not (Path(d) / "screen").exists()
    )
    result = _run(home, venv, "start", PATH=path)
    assert result.returncode == 1
    assert "nohup bash -l" in result.stderr
    assert "_do_start" in result.stderr


def test_do_start_refuses_when_already_running(stubs):
    home, venv, bindir, calls = stubs
    _stub(
        bindir,
        "globus-compute-endpoint",
        f'echo "gce $*" >> "{calls}"\n'
        'if [[ "$1" == list ]]; then\n'
        '  printf "| uuid | Running | uxarray |\\n"\n'
        "fi\n",
    )
    result = _run(home, venv, "_do_start", PATH=_no_tmux_path(bindir))
    assert result.returncode == 1
    assert "already Running" in result.stderr
    assert "gce start" not in calls.read_text()
