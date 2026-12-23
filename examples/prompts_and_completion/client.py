"""MCP gRPC client example that lists prompts, completes an argument, and gets a prompt."""

import asyncio

import mcp.types as mcp_types

from mcp_grpc_transport import grpc_client_session


async def main(address: str = "localhost:50053") -> None:
    print(f"Connecting to MCP gRPC Prompt Server at {address}...")
    async with grpc_client_session(address) as session:
        prompts = await session.list_prompts()
        print("\nAvailable Prompts:")
        for prompt in prompts.prompts:
            print(f"- {prompt.name}: {prompt.description}")

        # Ask the server for values of the `language` argument that start with "p".
        reference = mcp_types.PromptReference(type="ref/prompt", name="review_code")
        completion = await session.complete(reference, {"name": "language", "value": "p"})
        language = completion.completion.values[0]
        print(f"\nCompletion for 'p': {language}")

        prompt = await session.get_prompt("review_code", {"language": language})
        print(f"Prompt text: {prompt.messages[0].content.text}")


if __name__ == "__main__":
    asyncio.run(main())
