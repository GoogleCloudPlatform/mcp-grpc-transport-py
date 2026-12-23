"""Simple MCP gRPC Client example showcasing Resource usage."""

import asyncio

from mcp_grpc_transport import grpc_client_session


async def main(address: str = "localhost:50052") -> None:
    print(f"Connecting to MCP gRPC Resource Server at {address}...")
    # The session uses the newest MCP protocol version. It needs no initialize handshake.
    async with grpc_client_session(address) as session:
        print("Connected.")

        # 1. List available resources
        print("\nListing resources...")
        resources = await session.list_resources()
        for resource in resources.resources:
            print(f"- {resource.uri}: {resource.name} ({resource.mime_type})")

        # 2. Read the static resource
        print("\nReading static resource 'mcp://resource/simple'...")
        contents = await session.read_resource("mcp://resource/simple")
        for content in contents.contents:
            print(f"Content: {content.text}")

        # 3. Read the templated user profile resource
        user = "alice"
        uri = f"mcp://hostname/user/{user}/profile"
        print(f"\nReading templated resource '{uri}'...")
        contents = await session.read_resource(uri)
        for content in contents.contents:
            print(f"Content: {content.text}")


if __name__ == "__main__":
    asyncio.run(main())
