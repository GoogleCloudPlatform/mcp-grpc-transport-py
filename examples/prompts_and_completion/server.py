"""MCP gRPC server example with a prompt and argument completion."""

import asyncio

from mcp.server.mcpserver import MCPServer
import mcp.types as mcp_types

from mcp_grpc_transport import McpGrpcServer

LANGUAGES = ["go", "java", "python"]

mcp = MCPServer("prompt-server")


# 1. Register a prompt. The function arguments are the prompt arguments.
@mcp.prompt()
def review_code(language: str) -> str:
    """Ask for a review of code in one language."""
    return f"Review this {language} code."


# 2. Register a completion handler. It suggests values for the prompt argument.
@mcp.completion()
async def complete_language(ref, argument, context) -> mcp_types.Completion:
    return mcp_types.Completion(values=[name for name in LANGUAGES if name.startswith(argument.value)])


async def main(address: str = "localhost:50053") -> None:
    async with McpGrpcServer(mcp, address=address) as app:
        print(f"MCP gRPC Prompt Server running at {address}")
        print("Press Ctrl+C to stop.")
        await app.wait_for_termination()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopping server...")
