"""Drive the real server over the MCP wire, in process.

Every other test in this suite calls a tool function directly, or inspects a
registry object. That is a layer below where clients live. It cannot see a
response that fails to serialise, a schema the SDK rejects, a capability we
forgot to advertise, or a field that silently became empty -- all of which are
things a client experiences and no amount of unit testing notices.

``connect()`` runs ``make_mcp_server()`` -- the same builder the CLI serves --
against an in-memory stream pair and hands back an initialised
``ClientSession``. No subprocess, no stdio, no network: the transport is
``create_client_server_memory_streams`` from the SDK's own test support, so
the bytes still go through the SDK's framing, validation and error mapping
exactly as they would over a pipe.

Assert on **wire JSON** (:func:`wire`) rather than on Python attributes where
the shape is what matters. The SDK renames attributes between majors --
``serverInfo`` became ``server_info`` in mcp 2.x, and that rename is precisely
the kind of break this harness exists to catch -- but the JSON key a client
reads stays ``serverInfo`` either way. A test written against the attribute
name passes or fails for reasons that have nothing to do with our behaviour.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import anyio
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from uxarray_mcp.server.app import make_mcp_server


def wire(model: Any) -> Any:
    """Serialise a pydantic model exactly as it goes out on the wire.

    ``by_alias=True`` is the whole point: it produces ``serverInfo``,
    ``inputSchema``, ``structuredContent`` -- the camelCase keys the protocol
    specifies -- rather than the snake_case Python attribute names, which are
    an SDK implementation detail and have already changed once.
    """
    return model.model_dump(by_alias=True, mode="json", exclude_none=True)


@asynccontextmanager
async def connect(
    modern: bool = False,
) -> AsyncIterator[tuple[ClientSession, Any]]:
    """Run the real MCP server in-process; yield a connected client session.

    The server is driven through ``NativeMCPServer.handle_message`` over an
    in-memory stream pair, so every request and response goes through the
    SDK client's framing, validation and error mapping exactly as it would
    over stdio.

    ``modern=True`` negotiates through ``server/discover`` (2026-07-28)
    instead of ``initialize``. Extension capabilities such as skills exist
    only on that wire; the legacy handshake sieves them out.
    """
    from mcp.shared.message import SessionMessage
    from mcp.types import JSONRPCMessage
    from pydantic import TypeAdapter
    from toolregistry_server._vendor.mcp_server import (
        MODERN_PROTOCOL_VERSIONS,
        PROTOCOL_VERSION_META_KEY,
    )

    msg_adapter: TypeAdapter[Any] = TypeAdapter(JSONRPCMessage)
    server = make_mcp_server()
    default_protocol = MODERN_PROTOCOL_VERSIONS[0] if modern else None

    async with create_client_server_memory_streams() as (
        client_streams,
        server_streams,
    ):
        read_server, write_server = server_streams

        async with anyio.create_task_group() as tg:

            async def _serve() -> None:
                protocol_version: str | None = default_protocol
                async with read_server, write_server:
                    async for item in read_server:
                        if isinstance(item, Exception):
                            raise item
                        payload = item.message.model_dump(
                            by_alias=True, mode="json", exclude_none=True
                        )
                        params = payload.get("params")
                        if isinstance(params, dict):
                            meta = params.get("_meta")
                            if isinstance(meta, dict) and isinstance(
                                meta.get(PROTOCOL_VERSION_META_KEY), str
                            ):
                                protocol_version = meta[PROTOCOL_VERSION_META_KEY]
                        reply = await server.handle_message(
                            payload, protocol_version=protocol_version
                        )
                        if reply is not None:
                            if payload.get("method") == "initialize" and isinstance(
                                reply.get("result"), dict
                            ):
                                negotiated = reply["result"].get("protocolVersion")
                                if isinstance(negotiated, str):
                                    protocol_version = negotiated
                            await write_server.send(
                                SessionMessage(
                                    message=msg_adapter.validate_python(reply)
                                )
                            )

            tg.start_soon(_serve)
            async with ClientSession(*client_streams) as session:
                init = await (session.discover() if modern else session.initialize())
                yield session, init
            tg.cancel_scope.cancel()
            await server.aclose()
