"""MCP gRPC client example that sends a token and a tenant as gRPC metadata."""

import asyncio

from mcp.shared.exceptions import MCPError

from mcp_grpc_transport import grpc_client_session

TOKEN = "example-token"


async def main(address: str = "localhost:50054") -> None:
    print(f"Connecting to MCP gRPC Auth Server at {address}...")

    # 1. Without the token, the server interceptor refuses the call.
    async with grpc_client_session(address) as session:
        try:
            await session.call_tool("show_tenant", {})
        except MCPError as error:
            print(f"Without token: {error.message}")

    # 2. The `metadata` entries go with every call of the session.
    metadata = (("authorization", f"Bearer {TOKEN}"), ("x-tenant", "acme"))
    async with grpc_client_session(address, metadata=metadata) as session:
        result = await session.call_tool("show_tenant", {})
        print(f"With token: {result.content[0].text}")


if __name__ == "__main__":
    asyncio.run(main())
