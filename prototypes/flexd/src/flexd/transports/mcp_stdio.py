"""`flexd-mcp`: for clients that start their servers as a program. It passes everything on
to a running flexd, FLEXD_URL (http://localhost:8321) with FLEXD_API_TOKEN if there is
one, and knows nothing itself."""

import asyncio
import os

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server


def passing_on(flexd: Client) -> Server:
    async def tools(_, params):
        return await flexd.list_tools()

    async def call(_, params):
        return await flexd.call_tool(params.name, params.arguments or {})

    async def resources(_, params):
        return await flexd.list_resources()

    async def read(_, params):
        return await flexd.read_resource(params.uri)

    return Server(
        "flexd",
        instructions=flexd.instructions,
        on_list_tools=tools,
        on_call_tool=call,
        on_list_resources=resources,
        on_read_resource=read,
    )


async def run() -> None:
    url = os.environ.get("FLEXD_URL", "http://localhost:8321").rstrip("/") + "/mcp"
    token = os.environ.get("FLEXD_API_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=60.0) as http,
        Client(streamable_http_client(url, http_client=http)) as flexd,
        stdio_server() as (incoming, outgoing),
    ):
        server = passing_on(flexd)
        await server.run(incoming, outgoing, server.create_initialization_options())


def cli() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    cli()
