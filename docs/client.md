# Client Architecture

For the wire rules, see [binding.md](binding.md).

The `mcp-grpc-transport` client-side architecture uses a direct, stream-free implementation of the Model Context Protocol (MCP) client dispatcher, integrating directly into the SDK's V2 `ClientSession`.

```mermaid
graph TD
    Session[ClientSession (SDK Core)] -- 1. Call Session Method --> Dispatcher[GRPCClientDispatcher]
    Dispatcher -- 2. Map Params to Proto --> Protobuf[Protobuf Messages]
    Dispatcher -- 3. Invoke gRPC Call --> Stub[McpStub (gRPC Stub)]
    Stub <== gRPC Unary RPC ==> Server[gRPC Server]
```

## Key Components

### 1. `GRPCClientDispatcher` (`Dispatcher[TransportContext]`)
Implements the V2 SDK's `Dispatcher` protocol. It maps MCP client session commands directly to unary gRPC stubs.

*   **Stream-free design:** Unlike the default `JSONRPCDispatcher` which requires reading from and writing to async memory streams (with JSON serialization/framing), `GRPCClientDispatcher` bypasses the stream layer completely.
*   **Idempotency & Teardown:** Integrates a robust `close()` method that shuts down the managed gRPC channel. Uses a `_closed` flag to guarantee idempotency and avoid warnings during cancellation of the driving task group.
*   **Managed vs External Channels:** 
    *   **Managed Channel:** If only `address` is provided, the dispatcher creates and manages its own `grpc.aio.Channel` and closes it on shutdown.
    *   **External Channel:** If a pre-constructed `channel` is passed, the dispatcher leaves the channel's lifecycle management to the caller.

### 2. `convert.py` (Translation Layer)
Performs pure model mapping:
*   Translates SDK wire dictionaries (camelCase keys, e.g. `inputSchema`) into generated Protobuf messages, and back.
*   The method table in `methods.py` selects the converters and the RPC for each MCP method.
*   Decodes/encodes binary assets (e.g. converting image/audio bytes back and forth from base64 strings used on the JSON wire format).

## Architectural Design Choices

### 1. No Initialize Handshake and No Discovery
The gRPC service has no RPC for `initialize` and no RPC for `server/discover`. The client does not negotiate with the server. `session.initialize()` and `session.discover()` raise `METHOD_NOT_FOUND`.

`grpc_client_session()` opens the `ClientSession` and calls `adopt_modern_protocol()`. That function gives the session a configured `DiscoverResult` for MCP protocol version `2026-07-28`. After that, each request carries these values in `_meta`:

*   The protocol version.
*   The client information.
*   The client capabilities.

The server capabilities in `session.server_capabilities` come from the `server_capabilities` argument. They do not come from the server. The default is the set of capabilities that the gRPC service can carry: tools, resources, prompts, and completions.

On the server, each RPC is one request with its own `Connection`. The server serves it with the SDK function `serve_one`.

### 2. No Backchannel Support
Unary gRPC is strictly unidirectional. `GRPCClientDispatcher` does not support:
*   Inbound requests from the server.
*   Outbound notifications from the client to the server.

Any call to `session.send_notification(...)` raises `NoBackChannelError` immediately. This includes `notifications/initialized` — there is no handshake, so there is nothing to acknowledge.
