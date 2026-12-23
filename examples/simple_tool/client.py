"""Simple MCP gRPC Client example."""

import asyncio

from mcp_grpc_transport import grpc_client_session


async def main(address: str = "localhost:50051") -> None:

    print(f"Connecting to MCP gRPC Server at {address}...")
    # The session uses the newest MCP protocol version. It needs no initialize handshake.
    async with grpc_client_session(address) as session:
        print("Connected.")

        # List tools
        tools = await session.list_tools()
        print("\nAvailable Tools:")
        for tool in tools.tools:
            print(f"- {tool.name}: {tool.description}")

        # Call tool
        print("\nCalling calculate_sum with a=10, b=20...")
        result = await session.call_tool("calculate_sum", {"a": 10, "b": 20})
        print(f"Result: {result.content[0].text}")


if __name__ == "__main__":
    asyncio.run(main())
