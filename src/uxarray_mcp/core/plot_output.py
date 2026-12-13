"""Write a rendered PNG where the caller asked, on the machine that rendered it.

On a Globus Compute worker this runs on the cluster, so a plot can land in a
web-served directory without passing through the laptop. The destination is
checked before rendering (no wasted render on an unwritable directory) and
written through a sibling temporary file and ``os.replace``, so a reader never
sees a half-written image. Nothing falls back to another location: a
destination that cannot be written raises :class:`PlotOutputError`.
"""

from __future__ import annotations

import os
import secrets
import stat
from typing import Any
from urllib.parse import quote


class PlotOutputError(Exception):
    """The requested plot destination cannot be written; the message says how to fix it."""


def _expand(path: str) -> str:
    return os.path.abspath(os.path.expandvars(os.path.expanduser(path)))


def resolve_target(output: dict[str, Any]) -> str:
    """Absolute destination for ``output``, after checking it can be written.

    ``output`` carries either ``path`` or ``dir`` + ``name``, plus
    ``overwrite``. Raises :class:`PlotOutputError` when the file exists and
    ``overwrite`` is false, or the directory cannot be created or written.
    """
    if output.get("path"):
        path = _expand(str(output["path"]))
    else:
        directory, name = output.get("dir"), output.get("name")
        if not directory or not name:
            raise PlotOutputError(
                "No plot destination: pass output_path, or output_dir (or a "
                "configured plot_output_dir) with an optional output_name."
            )
        name = str(name)
        if os.path.basename(name) != name or name in (".", ".."):
            raise PlotOutputError(
                f"output_name {name!r} must be a bare file name; put directories "
                "in output_dir or use output_path."
            )
        path = os.path.join(_expand(str(directory)), name)
    if not path.lower().endswith(".png"):
        path += ".png"
    if os.path.isdir(path):
        raise PlotOutputError(f"{path} is a directory; give a file name.")
    if os.path.exists(path) and not output.get("overwrite"):
        raise PlotOutputError(
            f"{path} already exists. Pass overwrite=True to replace it, or choose "
            "another output_name."
        )
    parent = os.path.dirname(path)
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError as exc:
        raise PlotOutputError(
            f"Cannot create plot directory {parent} on {_host()}: "
            f"{exc.strerror or exc}. Create it with write permission, or pass "
            "an output_dir you can write."
        ) from None
    if not os.access(parent, os.W_OK | os.X_OK):
        raise PlotOutputError(
            f"Plot directory {parent} is not writable on {_host()}. Fix its "
            "permissions, or pass an output_dir you can write."
        )
    return path


def parse_file_mode(value: Any) -> int | None:
    """``"0644"`` (octal string) or an int (YAML reads unquoted ``0644`` as 420)."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid file mode {value!r}.")
    try:
        mode = int(value, 8) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        raise ValueError(
            f"Invalid file mode {value!r}; use an octal string like '0644'."
        ) from None
    if not 0 <= mode <= 0o7777:
        raise ValueError(f"File mode {value!r} is out of range.")
    return mode


def _create_temp(parent: str, name: str, private: bool) -> tuple[int, str]:
    """Open a fresh hidden file in ``parent``.

    With ``private`` the file is 0600 until the caller applies its mode, so
    the bytes are never readable by others while they are written. Otherwise
    it is 0666 minus the umask, what ``open()`` would give; reading the umask
    means setting it, which races with other threads.
    """
    perms = 0o600 if private else 0o666
    for _ in range(100):
        tmp = os.path.join(parent, f".{name}.{secrets.token_hex(6)}.tmp")
        try:
            return os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, perms), tmp
        except FileExistsError:
            continue
    raise FileExistsError(f"no free temporary name in {parent}")


def _host() -> str:
    import socket

    return socket.gethostname()


def _url_for(path: str, output: dict[str, Any]) -> str | None:
    base, root = output.get("url_base"), output.get("url_root")
    if not base or not root:
        return None
    rel = os.path.relpath(path, _expand(str(root)))
    if rel == os.curdir or rel.startswith(os.pardir):
        return None
    return str(base).rstrip("/") + "/" + quote(rel.replace(os.sep, "/"))


def write_png(png: bytes, path: str, output: dict[str, Any]) -> dict[str, Any]:
    """Atomically write ``png`` to ``path`` and describe what was written."""
    mode = parse_file_mode(output.get("mode"))
    parent, name = os.path.split(path)
    try:
        fd, tmp = _create_temp(parent, name, private=mode is not None)
    except OSError as exc:
        raise PlotOutputError(
            f"Cannot write in {parent} on {_host()}: {exc.strerror or exc}. Fix "
            "its permissions, or pass an output_dir you can write."
        ) from None
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(png)
        if mode is None:
            mode = stat.S_IMODE(os.stat(tmp).st_mode)
        else:
            os.chmod(tmp, mode)
        if output.get("overwrite"):
            os.replace(tmp, path)
        else:
            _commit_no_clobber(tmp, path)
    except FileExistsError:
        raise PlotOutputError(
            f"{path} was created while the plot rendered. Pass overwrite=True "
            "to replace it, or choose another output_name."
        ) from None
    except OSError as exc:
        raise PlotOutputError(
            f"Writing {path} on {_host()} failed: {exc.strerror or exc}."
        ) from None
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return {
        "path": path,
        "url": _url_for(path, output),
        "size": len(png),
        "mode": f"{mode:04o}",
        "host": _host(),
    }


def _commit_no_clobber(tmp: str, path: str) -> None:
    """Move ``tmp`` to ``path`` atomically, failing if ``path`` already exists.

    The existence check in :func:`resolve_target` runs before rendering, so a
    second call aiming at the same name could otherwise replace the first
    one's PNG. ``os.link`` refuses an existing target atomically. Without hard
    links there is no atomic no-clobber move, so refuse rather than publish a
    placeholder that could be left behind.
    """
    try:
        os.link(tmp, path)
    except FileExistsError:
        raise
    except OSError as exc:
        raise PlotOutputError(
            f"{os.path.dirname(path)} on {_host()} does not support hard links "
            f"({exc.strerror or exc}), so {os.path.basename(path)} cannot be "
            "created without risking a clobber. Pass overwrite=True."
        ) from None
    os.unlink(tmp)


def probe_directory(directory: str) -> dict[str, Any]:
    """Could a plot be written in ``directory`` here? Creates nothing."""
    path = _expand(directory)
    existing = path
    while not os.path.exists(existing):
        existing = os.path.dirname(existing)
    out: dict[str, Any] = {
        "directory": path,
        "host": _host(),
        "exists": path == existing,
    }
    if not os.path.isdir(existing):
        out.update(writable=False, message=f"{existing} is not a directory.")
    elif not os.access(existing, os.W_OK | os.X_OK):
        out.update(
            writable=False,
            message=f"{existing} is not writable on {out['host']}; plots there "
            "will be refused. Fix its permissions or change plot_output_dir.",
        )
    else:
        out["writable"] = True
    return out
