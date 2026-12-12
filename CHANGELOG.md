# Changelog

## 0.1.0 (not released)

This release makes the transport complete for MCP protocol version `2026-07-28` on proto `0.2.0`.
[docs/binding.md](docs/binding.md) defines the wire rules and the limits.

### Changed behaviour

*   The server rejects a request that has no protocol version and client capabilities in `_meta`. Connect with `grpc_client_session()`, or call `adopt_modern_protocol()` on your `ClientSession`.
*   An exception in a server handler that is not an `MCPError` reaches the client as `Internal server error`. The original text stays in the server log.
*   An MCP error from the server keeps its message. The client adds the `Error during <RPC>` prefix only to transport failures.
*   Integral numbers in tool arguments, schemas, and `_meta` arrive as `int`. Before, they arrived as `float`.
*   A list request returns the complete list. The server follows `nextCursor` itself.
*   `McpGrpcServer` starts one time. After `stop()`, create a new instance.
*   The SDK pin is `mcp==2.3.0`.

### Added

*   `grpc_client_session()` and `adopt_modern_protocol()` for the `2026-07-28` protocol without a handshake.
*   The methods `prompts/list`, `prompts/get`, and `completion/complete`.
*   `annotations`, `icons`, and `_meta` on tools, resources, resource templates, prompts, and content.
*   The result envelope: `_meta`, `resultType`, `ttlMs`, and `cacheScope`.
*   Multi round-trip requests: `requestState`, `inputRequests`, and `inputResponses` for elicitation, sampling, and roots.
*   Error `data` in the trailing metadata key `mcp-error-data-bin`.
*   gRPC status mapping for the `2026-07-28` error codes.
*   `GrpcTransportContext`: handlers read the gRPC metadata, the peer, and the authentication context of the call.
*   Client options: `metadata`, `wait_for_ready`, and `compression`. The client sends the MCP routing headers and the trace context as gRPC metadata.
*   Server options: `interceptors`, `enable_health`, and `enable_reflection`. The extras `health` and `reflection` install the packages for the last two.
*   Examples for prompts with completion, metadata authentication, and elicitation.
*   `py.typed`, `ruff`, and `pyright`.

### Fixed

*   `session.send_notification()` raised `TypeError`. It now raises `NoBackChannelError`.
*   `stop()` in unmanaged mode closed the server lifespan while handlers still ran.
*   `stop()` failed with a cancel scope error when it ran in a different task than `start()`.
*   A failed `start()` left the gRPC server running.
*   The `cancel_requested` event of a request was never set.
