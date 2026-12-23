"""MCP gRPC server example with a tool that asks the user for input.

The gRPC transport has no channel from the server to the client. A tool that
needs input returns an `InputRequiredResult` with its questions. The client
then calls the tool again with the answers (a multi round-trip request).
"""

import asyncio

from mcp.server.mcpserver import Context, MCPServer
import mcp.types as mcp_types

from mcp_grpc_transport import McpGrpcServer

mcp = MCPServer("elicitation-server")

NAME_QUESTION = mcp_types.ElicitRequest(
    params=mcp_types.ElicitRequestFormParams(
        message="Who should I greet?",
        requested_schema={
            "type": "object",
            "properties": {"name": {"type": "string", "title": "Name"}},
            "required": ["name"],
        },
    )
)


# The return type names `InputRequiredResult`, so the tool can return its questions.
@mcp.tool()
async def greet(ctx: Context) -> str | mcp_types.InputRequiredResult:
    """Greet a person. The tool asks for the name."""
    answers = ctx.input_responses
    if not answers:
        # First call: ask the question. The key "who" identifies the answer in the retry.
        return mcp_types.InputRequiredResult(input_requests={"who": NAME_QUESTION})

    answer = answers["who"]
    if answer.action != "accept":
        return "No name given."
    return f"Hello, {answer.content['name']}!"


async def main(address: str = "localhost:50055") -> None:
    async with McpGrpcServer(mcp, address=address) as app:
        print(f"MCP gRPC Elicitation Server running at {address}")
        print("Press Ctrl+C to stop.")
        await app.wait_for_termination()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopping server...")
