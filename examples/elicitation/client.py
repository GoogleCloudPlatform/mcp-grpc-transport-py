"""MCP gRPC client example that answers a question from a tool (multi round-trip request)."""

import asyncio

import mcp.types as mcp_types

from mcp_grpc_transport import grpc_client_session


async def main(address: str = "localhost:50055", name: str = "Ada") -> None:
    print(f"Connecting to MCP gRPC Elicitation Server at {address}...")
    async with grpc_client_session(address) as session:
        # 1. First call. `allow_input_required` lets the session return the questions of the tool.
        result = await session.call_tool("greet", {}, allow_input_required=True)

        if isinstance(result, mcp_types.InputRequiredResult):
            # 2. Answer each question. A real client shows the message and the form to the user.
            answers = {}
            for key, question in (result.input_requests or {}).items():
                print(f"Server asks: {question.params.message}")
                answers[key] = mcp_types.ElicitResult(action="accept", content={"name": name})

            # 3. Call the tool again with the answers and the state of the server.
            result = await session.call_tool(
                "greet", {}, input_responses=answers, request_state=result.request_state
            )

        print(f"Result: {result.content[0].text}")


if __name__ == "__main__":
    asyncio.run(main())
