"""Skills over MCP (io.modelcontextprotocol/skills): catalog and wire."""

from __future__ import annotations

import hashlib
import re
from typing import Any

import mcp.types as types
import pytest
from pydantic import TypeAdapter

from tests.mcp_harness import connect, wire
from uxarray_mcp.server import skills
from uxarray_mcp.server.registry import TOOL_NAMES

_ANY = TypeAdapter(dict[str, Any])

#: The extension methods and server/discover exist only on mcp 2.x; on 1.x the
#: skill files are still served as resources (last test).
needs_mcp2 = pytest.mark.skipif(
    not hasattr(types, "DiscoverResult"), reason="Skills extension needs mcp 2.x"
)


class _GetParams(types.RequestParams):
    uri: str


async def _call(session, method: str, params: Any) -> dict[str, Any]:
    request = types.Request[type(params), str](method=method, params=params)
    return await session.send_request(request, _ANY)


def test_every_bundled_skill_is_well_formed():
    catalog = skills.catalog()
    assert {s.name for s in catalog} == {"uxarray-analysis", "uxarray-hpc"}
    for skill in catalog:
        entry = skill.entry()
        assert entry["uri"] == f"skill://{skill.name}/SKILL.md"
        assert entry["frontmatter"]["name"] == skill.name
        # Agent Skills limits: description <= 1024 chars.
        assert 0 < len(entry["frontmatter"]["description"]) <= 1024
        assert entry["resources"][0]["uri"] == entry["uri"]
        for res in entry["resources"]:
            assert re.fullmatch(r"sha256:[0-9a-f]{64}", res["digest"])


def test_skills_name_only_tools_the_server_has():
    called = set()
    for skill in skills.catalog():
        text = skill.files[0].data.decode()
        called |= set(re.findall(r"`([a-z_]+)\(", text))
    assert called and called <= set(TOOL_NAMES)


def test_frontmatter_without_description_is_refused():
    with pytest.raises(ValueError, match="description"):
        skills.parse_frontmatter("---\nname: x\n---\nbody\n")


@needs_mcp2
async def test_extension_is_advertised_with_resources():
    async with connect(modern=True) as (_, discovered):
        caps = wire(discovered)["capabilities"]
        assert skills.EXTENSION_ID in caps["extensions"]
        assert "resources" in caps


@needs_mcp2
async def test_list_get_and_read_agree_on_digests():
    async with connect(modern=True) as (session, _):
        listed = await _call(session, "skills/list", types.PaginatedRequestParams())
        assert listed["resultType"] == "complete"
        assert listed["ttlMs"] > 0 and listed["cacheScope"]
        assert len(listed["skills"]) == len(skills.catalog())
        for entry in listed["skills"]:
            got = await _call(session, "skills/get", _GetParams(uri=entry["uri"]))
            assert got["skill"] == entry
            for res in entry["resources"]:
                read = wire(await session.read_resource(res["uri"]))
                data = read["contents"][0]["text"].encode()
                assert len(data) == res["size"]
                assert "sha256:" + hashlib.sha256(data).hexdigest() == res["digest"]


@needs_mcp2
async def test_unknown_skill_is_invalid_params():
    from mcp.shared.exceptions import MCPError

    async with connect(modern=True) as (session, _):
        with pytest.raises(MCPError) as err:
            await _call(session, "skills/get", _GetParams(uri="skill://nope/SKILL.md"))
        assert err.value.error.code == types.INVALID_PARAMS


async def test_skill_files_are_listed_and_readable_on_the_legacy_wire():
    async with connect() as (session, _):
        uris = [r["uri"] for r in wire(await session.list_resources())["resources"]]
        assert "skill://uxarray-analysis/SKILL.md" in uris
        read = wire(await session.read_resource("skill://uxarray-hpc/SKILL.md"))
        assert read["contents"][0]["mimeType"] == "text/markdown"
        assert read["contents"][0]["text"].startswith("---\nname: uxarray-hpc\n")
