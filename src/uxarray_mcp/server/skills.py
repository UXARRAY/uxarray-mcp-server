"""Serve the bundled Agent Skills over MCP (``io.modelcontextprotocol/skills``).

The thirteen tools say what each call does; they do not say in which order to
make them, which refusals are answers rather than failures, or which choices
change the science (only ``conservative`` preserves an integral). That is the
knowledge a skill carries. Shipping it with the server keeps it versioned with
the tools it describes, so a host that loads it never reads instructions for a
tool surface this server no longer has.

Each skill is a directory under ``uxarray_mcp/skills`` holding a ``SKILL.md``
and optionally supporting files. They are exposed as ``skill://<name>/<path>``
resources read through the ordinary ``resources/read``, and described by the
extension's ``skills/list`` and ``skills/get`` with a complete manifest of
every file's ``sha256`` digest and size, which is what a host verifies before
acting on the content.

The files are package data and do not change while the process runs, so the
catalog is built once and digests are computed over the exact bytes served.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources as importlib_resources
from typing import Any

import yaml

EXTENSION_ID = "io.modelcontextprotocol/skills"
SKILL_SCHEME = "skill"
SKILL_MIME = "text/markdown"

#: Cache hints for ``skills/list`` and ``skills/get``. The spec makes both
#: required; the catalog is fixed for the life of the process, as the tool
#: list is.
SKILLS_TTL_MS = 300_000
SKILLS_CACHE_SCOPE = "public"

_FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)
_NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


class SkillNotFound(ValueError):
    """A URI does not name a skill file this server serves."""


@dataclass(frozen=True)
class SkillFile:
    uri: str
    data: bytes

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.data).hexdigest()

    @property
    def mime_type(self) -> str:
        return SKILL_MIME if self.uri.endswith(".md") else "text/plain"


@dataclass(frozen=True)
class Skill:
    name: str
    frontmatter: dict[str, Any]
    files: tuple[SkillFile, ...]

    @property
    def uri(self) -> str:
        return f"{SKILL_SCHEME}://{self.name}/SKILL.md"

    def entry(self) -> dict[str, Any]:
        """The ``Skill`` object returned by ``skills/list`` and ``skills/get``."""
        return {
            "uri": self.uri,
            "frontmatter": dict(self.frontmatter),
            "resources": [
                {"uri": f.uri, "digest": f.digest, "size": len(f.data)}
                for f in self.files
            ],
        }


def parse_frontmatter(text: str) -> dict[str, Any]:
    """Return a SKILL.md's YAML frontmatter, refusing one without name/description."""
    match = _FRONTMATTER.match(text)
    if match is None:
        raise ValueError("SKILL.md does not begin with YAML frontmatter.")
    meta = yaml.safe_load(match.group(1)) or {}
    if not isinstance(meta, dict):
        raise ValueError("SKILL.md frontmatter is not a mapping.")
    for key in ("name", "description"):
        if not isinstance(meta.get(key), str) or not meta[key].strip():
            raise ValueError(f"SKILL.md frontmatter has no {key!r}.")
    return meta


def _walk(directory: Any, prefix: str = "") -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
    for child in sorted(directory.iterdir(), key=lambda c: c.name):
        if child.name.startswith((".", "__")):
            continue
        rel = f"{prefix}{child.name}"
        if child.is_dir():
            out.extend(_walk(child, rel + "/"))
        else:
            out.append((rel, child.read_bytes()))
    return out


def _load_skill(directory: Any) -> Skill:
    files = dict(_walk(directory))
    if "SKILL.md" not in files:
        raise ValueError(f"skills/{directory.name} has no SKILL.md.")
    meta = parse_frontmatter(files["SKILL.md"].decode("utf-8"))
    name = meta["name"]
    # The spec ties the URI's last segment to the frontmatter name, and the
    # Agent Skills spec ties it to the directory; a mismatch would publish a
    # skill whose URI and identity disagree.
    if name != directory.name or not _NAME.match(name):
        raise ValueError(
            f"skills/{directory.name}: frontmatter name {name!r} must equal the "
            "directory name and be lowercase letters, digits and hyphens."
        )
    ordered = ["SKILL.md"] + sorted(k for k in files if k != "SKILL.md")
    return Skill(
        name=name,
        frontmatter=meta,
        files=tuple(
            SkillFile(uri=f"{SKILL_SCHEME}://{name}/{rel}", data=files[rel])
            for rel in ordered
        ),
    )


@lru_cache(maxsize=1)
def catalog() -> tuple[Skill, ...]:
    """Every bundled skill, in name order."""
    root = importlib_resources.files("uxarray_mcp") / "skills"
    if not root.is_dir():
        return ()
    return tuple(
        _load_skill(child)
        for child in sorted(root.iterdir(), key=lambda c: c.name)
        if child.is_dir() and not child.name.startswith((".", "__"))
    )


def get_skill(uri: str) -> Skill:
    for skill in catalog():
        if skill.uri == uri:
            return skill
    raise SkillNotFound(
        f"{uri!r} is not a skill this server serves. Skills: "
        + ", ".join(s.uri for s in catalog())
    )


def read_skill_file(uri: str) -> dict[str, Any]:
    """One skill file as a text resource-contents dictionary."""
    for skill in catalog():
        for f in skill.files:
            if f.uri == uri:
                return {
                    "uri": uri,
                    "mimeType": f.mime_type,
                    "text": f.data.decode("utf-8"),
                }
    raise SkillNotFound(f"{uri!r} is not a file of any skill this server serves.")


def skill_resources() -> list[dict[str, Any]]:
    """``resources/list`` entries for each skill's SKILL.md."""
    return [
        {
            "uri": s.uri,
            "name": s.name,
            "description": s.frontmatter["description"],
            "mimeType": SKILL_MIME,
            "size": len(s.files[0].data),
        }
        for s in catalog()
    ]


def is_skill_uri(uri: str) -> bool:
    return uri.startswith(f"{SKILL_SCHEME}://")


def list_skills_result() -> dict[str, Any]:
    return {
        "resultType": "complete",
        "skills": [s.entry() for s in catalog()],
        "ttlMs": SKILLS_TTL_MS,
        "cacheScope": SKILLS_CACHE_SCOPE,
    }


def get_skill_result(uri: str) -> dict[str, Any]:
    return {
        "resultType": "complete",
        "skill": get_skill(uri).entry(),
        "ttlMs": SKILLS_TTL_MS,
        "cacheScope": SKILLS_CACHE_SCOPE,
    }


def attach_skills(server: Any) -> Any:
    """Advertise the extension and register ``skills/list`` and ``skills/get``.

    Supports both ``toolregistry-server`` >= 0.11's native MCP server
    (``register_handler``) and the official ``mcp`` 2.x SDK server
    (``add_request_handler`` + ``extensions``). On ``mcp`` 1.x the skill files
    are still served through ``resources/read`` (see
    :mod:`~uxarray_mcp.server.resources`); only the extension methods are
    missing. Must run after the resource handlers are attached, because the
    spec requires the ``resources`` capability alongside the extension.
    """
    if not catalog():
        return server

    if hasattr(server, "register_handler"):
        from toolregistry_server.adapters.mcp.native_server import (
            INVALID_PARAMS,
            MCPError,
        )

        async def _native_list_skills(ctx: Any, params: Any) -> dict[str, Any]:
            return list_skills_result()

        async def _native_get_skill(ctx: Any, params: Any) -> dict[str, Any]:
            uri = params.get("uri") if isinstance(params, dict) else None
            if not isinstance(uri, str) or not uri:
                raise MCPError(INVALID_PARAMS, "skills/get requires a string uri")
            try:
                return get_skill_result(uri)
            except SkillNotFound as exc:
                raise MCPError(INVALID_PARAMS, str(exc)) from None

        server.register_handler("skills/list", _native_list_skills)
        server.register_handler("skills/get", _native_get_skill)

        # Native MCPServer derives capabilities from handlers, but extensions
        # are advertised on modern discovery results only.
        if hasattr(server, "_capabilities"):
            orig_capabilities = server._capabilities

            def _capabilities_with_skills(*, modern: bool) -> dict[str, Any]:
                caps = orig_capabilities(modern=modern)
                if modern:
                    extensions = dict(caps.get("extensions") or {})
                    extensions[EXTENSION_ID] = {}
                    caps["extensions"] = extensions
                return caps

            server._capabilities = _capabilities_with_skills
        return server

    if not (hasattr(server, "add_request_handler") and hasattr(server, "extensions")):
        return server

    import mcp.types as types
    from mcp.shared.exceptions import MCPError

    class GetSkillParams(types.RequestParams):
        uri: str

    async def on_list_skills(ctx: Any, params: Any) -> dict[str, Any]:
        # The whole catalog is a handful of small files, so it fits on one
        # page and the cursor is accepted but never needed.
        return list_skills_result()

    async def on_get_skill(ctx: Any, params: Any) -> dict[str, Any]:
        try:
            return get_skill_result(params.uri)
        except SkillNotFound as exc:
            raise MCPError(code=types.INVALID_PARAMS, message=str(exc)) from None

    server.add_request_handler(
        "skills/list", types.PaginatedRequestParams, on_list_skills
    )
    server.add_request_handler("skills/get", GetSkillParams, on_get_skill)
    server.extensions[EXTENSION_ID] = {}
    return server
