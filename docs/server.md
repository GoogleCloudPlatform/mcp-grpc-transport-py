# Server Architecture

For the wire rules, see [binding.md](binding.md).

The `mcp-grpc-transport` server-side architecture provides a stateless, unary gRPC-based implementation of the Model Context Protocol (MCP) server transport, integrating seamlessly with the Python SDK V2.

```mermaid
graph TD
    Client[Client Session / gRPC Stub] <== gRPC ==> Servicer[McpServicer]
    Servicer -- 1. Receive RPC Request --> Dispatcher[GRPCServerDispatcher]
    Dispatcher -- 2. on_request --> Runner[serve_one (SDK Core)]
    Runner -- 3. Dispatch to Server --> MCPServer[MCPServer / Server]
    MCPServer -- 4. Execute Handler --> Callback[User Callback / @mcp.tool]
```

## Key Components

### 1. `McpGrpcServer` (Orchestrator)
The top-level orchestrator that manages the lifecycle of the gRPC server and the SDK request handler.

*   **Managed Mode:** Creates and manages its own internal `grpc.aio.Server` instance, binding to the provided `address`.
*   **Unmanaged Mode:** Accepts an externally created `grpc.aio.Server` (via `server=` argument) and only manages the SDK runner loop. Useful for embedding MCP into an existing gRPC application.
*   **Context Manager Interface:** Implements `__aenter__` and `__aexit__`, which call `start()` and `stop()`.
*   **Lifecycle:** `start()` holds the server lifespan open in its own task. If a part of the start fails, `start()` stops the parts that already started. `stop()` refuses new requests, waits up to the grace period for the requests in progress, and then closes the lifespan. An instance starts one time.
*   **Interceptors:** In managed mode, the `interceptors` argument adds `grpc.aio.ServerInterceptor` objects to the gRPC server.

### 2. `McpServicer` (`mcp_pb2_grpc.McpServicer`)
The low-level gRPC servicer implementation. It maps incoming Protobuf RPC calls (e.g. `ListTools`, `CallTool`) into the transport dispatcher's `_on_request` or `_on_notify` callbacks.

*   **Dictionary / Protobuf Bridge:** Converts each Protobuf request to an SDK params dictionary and each SDK result dictionary to a Protobuf response. The method table in `methods.py` selects the converters from `convert.py`. The servicer builds no Pydantic models, because the SDK validates params and results.
*   **Handler Lifecycle:** To prevent calling stale handlers when the runner is stopped (e.g. during runner teardown on a server that remains running), `McpServicer` exposes `set_handlers()` to register/clear callbacks. When callbacks are cleared, incoming calls are aborted with `StatusCode.UNAVAILABLE` ("Server not ready").

### 3. `GRPCServerDispatcher` (`Dispatcher[TransportContext]`)
Implements the V2 SDK's `Dispatcher` protocol. It registers the SDK's `on_request` and `on_notify` callbacks onto the `McpServicer`.

*   **Stateless gRPC Loop:** Since gRPC handles concurrent request dispatching natively, the dispatcher's `run()` method does not run an active read loop. It simply parks on a close event waiting to be shut down.
*   **No Backchannel:** The dispatcher enforces a strict unary contract by returning `False` for `can_send_request` and raising `NoBackChannelError` on any attempt by the server to send outbound requests or active notifications to the client.

## Request Execution Flow

1.  **RPC Arrival:** A client makes a gRPC call (e.g. `ListTools`).
2.  **Servicer Handling:** `McpServicer._handle_rpc` converts the request message to a params dictionary with the binding from `methods.py`.
3.  **Dispatcher Call:** The servicer calls `_on_request()` on the dispatcher's registered callback.
4.  **Envelope Validation:** The SDK function `classify_inbound_request` checks the protocol version and the client capabilities in `_meta`. A request without them gets `INVALID_PARAMS`. An unsupported protocol version gets `UNSUPPORTED_PROTOCOL_VERSION` with the supported versions.
5.  **SDK Dispatch:** The SDK function `serve_one` validates the params and runs the handler registered on the `MCPServer`/`Server` class.
6.  **SDK Validation:** The SDK validates the handler result and returns it as a wire dictionary.
7.  **Protobuf Serialization:** The servicer converts the result dictionary to the Protobuf response message and returns it.
