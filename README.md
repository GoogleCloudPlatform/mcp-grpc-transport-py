# MCP gRPC Transport (Python)

A pluggable gRPC-based transport implementation for the [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) Python SDK V2.

This library replaces the default JSON-RPC-over-streams transport with a high-performance, stateless gRPC implementation.

> [!WARNING]
> This package is currently in **active development** and exposes an **experimental API**. The APIs and Protobuf schema are subject to change and breaking modifications may occur as the Model Context Protocol V2 specification and Python SDK mature.

## Dependencies

This package requires the following core dependencies:
*   **`mcp` (Model Context Protocol Python SDK):** Pinned to version `2.3.0`.
*   **`grpcio`:** Required for asynchronous gRPC client and server communications (`grpcio>=1.83.1`).
*   **`mcp-grpc-transport-proto`:** Generated Protobuf message and service contracts.

## Features

*   **SDK Integration:** Connects to the SDK `ClientSession`, `MCPServer`, and `Server` through the SDK dispatcher interface. The SDK validates all requests and results.
*   **Dual Server Support:** Works with both the high-level `MCPServer` (via decorators like `@mcp.tool()`) and the low-level `Server` API.
*   **Managed & Unmanaged Lifecycles:** Allows embedding the gRPC server inside your existing gRPC application (unmanaged mode) or running it standalone (managed mode).
*   **MCP 2026-07-28:** Tools, resources, resource templates, prompts, completion, and multi round-trip requests (elicitation, sampling, roots).
*   **gRPC Features:** TLS credentials, call metadata, deadlines, cancellation, interceptors, and optional health checking and reflection.

## Limits

The Protobuf service has no RPC for discovery, pagination, or notifications from the server. [docs/binding.md](docs/binding.md#9-limits-of-proto-020) lists all limits and the behaviour of this package for each limit.

---

## Quick Start

Define your server with the SDK `MCPServer` and serve it with `McpGrpcServer`. Connect with `grpc_client_session`, which gives an SDK `ClientSession`.

```python
from mcp_grpc_transport import grpc_client_session

async with grpc_client_session("localhost:50051") as session:
    tools = await session.list_tools()
    result = await session.call_tool("calculate_sum", {"a": 10, "b": 20})
```

*   **Server Setup:** See [examples/simple_tool/server.py](examples/simple_tool/server.py) for a complete standalone server example.
*   **Client Setup:** See [examples/simple_tool/client.py](examples/simple_tool/client.py) for a complete client example.

> **No MCP initialize handshake.** The session uses MCP protocol version `2026-07-28`. Each request carries the protocol version and the client capabilities. Do **not** call `await session.initialize()` or `await session.discover()`. Notifications (`session.send_notification`) are not supported.

Refer to the [Examples](#examples) section below on how to run them.

---

## Examples

We provide runnable examples demonstrating different MCP capabilities:

*   **Simple Tool Example ([examples/simple_tool/](examples/simple_tool)):** Demonstrates how to register a basic calculator tool using the high-level `MCPServer` decorators and call it from a client session.
*   **Simple Resource Example ([examples/simple_resource/](examples/simple_resource)):** Demonstrates registering static and templated text resources on the server and listing/reading them from the client.
*   **Prompts and Completion Example ([examples/prompts_and_completion/](examples/prompts_and_completion)):** Registers a prompt and a completion handler. The client lists the prompts, completes an argument, and gets the prompt.
*   **Metadata Authentication Example ([examples/auth_metadata/](examples/auth_metadata)):** Checks a token from gRPC metadata in a server interceptor. A tool reads the metadata of its call.
*   **Elicitation Example ([examples/elicitation/](examples/elicitation)):** A tool asks the user for input. The client answers and calls the tool again (multi round-trip request).

To run any example:
1. Start the server:
   ```bash
   uv run python examples/<example_name>/server.py
   ```
2. In a separate terminal, run the client:
   ```bash
   uv run python examples/<example_name>/client.py
   ```

---

## Documentation

*   For the wire rules and the limits of the transport, see [docs/binding.md](docs/binding.md).
*   For details on the client-side design, see [docs/client.md](docs/client.md).
*   For details on the server-side design, see [docs/server.md](docs/server.md).
*   For developer guidelines, see [AGENTS.md](AGENTS.md).

## Development

This repository uses `uv` for managing python environments, formatting, and running tests.

Tests use `absl.testing.absltest` (for sync) and `unittest.IsolatedAsyncioTestCase` (for async). No pytest.

### Run Tests
```bash
uv run python -m unittest discover -s tests -v
```

### Run Tests with Coverage Report
```bash
uv run coverage run --source=src/mcp_grpc_transport -m unittest discover -s tests
uv run coverage report -m
```
