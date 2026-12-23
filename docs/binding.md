# gRPC Binding for MCP

This document defines how the Model Context Protocol (MCP) travels over the `Mcp` gRPC service of `mcp-grpc-transport-proto` version `0.2.0`.
It applies to MCP protocol version `2026-07-28`.

Implementations in other languages must follow the same rules to work with this package.

## 1. Connection

*   The service name is `model_context_protocol.Mcp`.
*   Each MCP request is one unary Remote Procedure Call (RPC).
*   The transport has no `initialize` handshake and no session. Each RPC is independent.
*   The transport has no channel from the server to the client. The server cannot send requests or notifications.
*   Use gRPC channel credentials and server credentials for Transport Layer Security (TLS).

## 2. Methods

| MCP method | RPC |
| :--- | :--- |
| `tools/list` | `ListTools` |
| `tools/call` | `CallTool` |
| `resources/list` | `ListResources` |
| `resources/templates/list` | `ListResourceTemplates` |
| `resources/read` | `ReadResource` |
| `prompts/list` | `ListPrompts` |
| `prompts/get` | `GetPrompt` |
| `completion/complete` | `Complete` |

The client gives `METHOD_NOT_FOUND` for each other method. It does not send an RPC for it.

## 3. Request envelope

Each request message has a `common` field of type `RequestFields`.

| MCP params key | Proto field | Notes |
| :--- | :--- | :--- |
| `_meta` | `common.metadata` | A `Struct`. |
| `requestState` | `common.request_state` | Opaque text from a previous `input_required` result. |
| `inputResponses` | `common.input_responses` | See section 6. |

### 3.1 Protocol version and client identity

Each request carries these keys in `_meta`:

*   `io.modelcontextprotocol/protocolVersion` (mandatory)
*   `io.modelcontextprotocol/clientCapabilities` (mandatory)
*   `io.modelcontextprotocol/clientInfo` (recommended)

The server rejects a request without the mandatory keys with `INVALID_PARAMS` (`-32602`).
The server rejects an unsupported protocol version with `UNSUPPORTED_PROTOCOL_VERSION` (`-32022`). The error `data` lists the supported versions.

### 3.2 gRPC metadata

The message body is the source of truth. The client also sends these values as gRPC metadata, for proxies and interceptors:

| Metadata key | Value |
| :--- | :--- |
| `mcp-protocol-version` | The protocol version of the request. |
| `mcp-method` | The MCP method. |
| `mcp-name` | The name of the tool or prompt, or the URI of the resource. |
| `traceparent`, `tracestate`, `baggage` | The W3C trace context from `_meta`, when present. |

The server does not compare the metadata with the body.
If `_meta` has no trace context key, the server copies that key from the gRPC metadata into `_meta`.

## 4. Result envelope

Each response message has a `common` field of type `ResponseFields`.

| MCP result key | Proto field | Notes |
| :--- | :--- | :--- |
| `_meta` | `common.metadata` | A `Struct`. It carries the `io.modelcontextprotocol/serverInfo` stamp. |
| `resultType` | `common.result_type` | `complete` or `input_required`. |
| `requestState` | `common.request_state` | |
| `inputRequests` | `common.input_requests` | See section 6. |
| `ttlMs` | `ttl` | A `Duration`. Only on the four list responses and on `ReadResourceResponse`. |
| `cacheScope` | `cache_scope` | `public` or `private`. Same responses as `ttl`. |

Rules:

*   A result with `resultType` `input_required` has envelope fields only. The method-specific fields stay empty.
*   A response without a `ttl` reads as `ttlMs` `0` and `cacheScope` `private`. This means: do not cache.
*   The field `common.instructions` is not used.

## 5. Errors

The server ends a failed RPC with a gRPC status and trailing metadata.

| Trailing metadata key | Value |
| :--- | :--- |
| `mcp-error-code` | The MCP error code as decimal text. |
| `mcp-error-data-bin` | The MCP error `data` as JSON. Absent when the error has no `data`. |

*   The gRPC status message is the MCP error message.
*   The server does not send error `data` larger than 4096 bytes. gRPC limits the size of metadata.
*   The MCP client reads the code from `mcp-error-code`. The gRPC status is for gRPC tools.

| MCP error code | gRPC status |
| :--- | :--- |
| `-32700` Parse error | `INVALID_ARGUMENT` |
| `-32600` Invalid request | `INVALID_ARGUMENT` |
| `-32602` Invalid params | `INVALID_ARGUMENT` |
| `-32601` Method not found | `UNIMPLEMENTED` |
| `-32603` Internal error | `INTERNAL` |
| `-32020` Header mismatch | `INVALID_ARGUMENT` |
| `-32021` Missing required client capability | `FAILED_PRECONDITION` |
| `-32022` Unsupported protocol version | `UNIMPLEMENTED` |
| `-32001` Request timeout | `DEADLINE_EXCEEDED` |
| `-32000` Connection closed | `UNAVAILABLE` |
| Other codes | `INTERNAL` |

An exception in a server handler that is not an MCP error becomes `-32603` with the message `Internal server error`. The original text stays in the server log.

A failed RPC without `mcp-error-code` is a transport failure. The client maps its gRPC status to an MCP code:

| gRPC status | MCP error code |
| :--- | :--- |
| `INVALID_ARGUMENT` | `-32602` |
| `UNIMPLEMENTED` | `-32601` |
| `NOT_FOUND` | `-32600` |
| `DEADLINE_EXCEEDED` | `-32001` |
| Other statuses | `-32603` |

## 6. Multi round-trip requests

A server that needs input from the client returns `resultType` `input_required` with `inputRequests`. The client sends the request again with `inputResponses`.

| Input request method | `InputRequest` field | `InputResponse` field |
| :--- | :--- | :--- |
| `elicitation/create` | `elicit_request` | `elicit_result` |
| `sampling/createMessage` | `sampling_create_message` | `sampling_create_message_result` |
| `roots/list` | `list_roots_request` | `root_list_result` |

Rules for elicitation forms:

*   A `NumberSchema` with `integer_range` is an `integer` field. With `double_range`, it is a `number` field. The sender always sets one of the two, also when the field has no limits.
*   An `EnumSchema` with `multi_select` is a multiple-choice field. In all other cases it is a single-choice field.
*   An `EnumSchema` with `enum_names` has titled options.

## 7. Cancellation and timeouts

*   To cancel a request, the client cancels the RPC. The client does not send `notifications/cancelled`.
*   The request timeout of the client is the gRPC deadline of the RPC.
*   gRPC stops the server handler when the client cancels the RPC or when the deadline expires.
*   An expired deadline gives `REQUEST_TIMEOUT` (`-32001`) on the client.

## 8. Data mapping rules

*   **Binary content.** `ImageContent.data`, `AudioContent.data`, and `ResourceContents.blob` hold the base64 text of the MCP JSON form, encoded as UTF-8 bytes. They do not hold the decoded bytes.
*   **Numbers in `Struct`.** A `Struct` holds each number as a 64-bit float. The reader returns an integer for each integral value up to 2^53.
*   **Tool hints.** The four hint fields of `ToolAnnotations` have no presence. The sender writes the MCP default for an absent hint: `false` for `readOnlyHint` and `idempotentHint`, `true` for `destructiveHint` and `openWorldHint`. The reader reports all four hints.
*   **32-bit floats.** `Annotations.priority`, the model priorities, and the sampling temperature are 32-bit floats. The reader returns the shortest decimal value that gives the same float.
*   **Text and blob.** A `ResourceContents` message with a non-empty `blob` is a blob resource. In all other cases it is a text resource.
*   **Booleans without presence.** `Prompt.Argument.required` and `BooleanSchema.default` read as absent when they are `false`.

## 9. Limits of proto 0.2.0

These MCP features have no representation in the proto. This package cannot provide them.

| MCP feature | Behaviour of this package |
| :--- | :--- |
| `server/discover` | The client configures the protocol version and the server capabilities. See `adopt_modern_protocol()`. |
| Pagination (`cursor`, `nextCursor`) | The server follows `nextCursor` itself and returns the complete list. The client rejects a request with a `cursor`. |
| `notifications/progress`, `notifications/message` | The server drops them and logs the first drop of each method as a warning. |
| `subscriptions/listen` and change notifications | The client gives `METHOD_NOT_FOUND`. |
| Error `data` larger than 4096 bytes | The client receives the error without `data`. |
| Integers above 2^53 in arguments, schemas, and `_meta` | The value loses precision. Send such a value as text. |
| Extension methods and extension result types (for example, tasks) | The client gives `METHOD_NOT_FOUND`. A result with an extension `resultType` gives an internal error. |
| The `task` key of `tools/call` | The key is not sent. |
| Sampling with tools; a sampling message with more than one content block | The sender raises an error. |
| Order of the fields of an elicitation form | The fields arrive in alphabetical order of their names. |
| `_meta` inside an input request or an input response | The value is not sent. |
| The legacy `enumNames` form of an elicitation field | It reads back as titled options (`oneOf`). |
