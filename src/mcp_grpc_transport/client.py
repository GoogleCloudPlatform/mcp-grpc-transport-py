"""Client-side gRPC transport for MCP."""

from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
import logging
from typing import Any

import anyio
import anyio.abc
import grpc
from mcp.client.session import ClientSession
from mcp.shared.dispatcher import CallOptions, Dispatcher, OnNotify, OnRequest
from mcp.shared.exceptions import MCPError, NoBackChannelError
from mcp.shared.transport_context import TransportContext
import mcp.types as mcp_types
from mcp_grpc_transport_proto import mcp_pb2_grpc
from mcp_types.version import LATEST_MODERN_VERSION

from mcp_grpc_transport import convert, errors, methods

logger = logging.getLogger(__name__)


# Explanations for MCP methods that the `Mcp` gRPC service cannot carry.
_USE_SESSION_HELPER = "Use grpc_client_session() or adopt_modern_protocol() to select the protocol version."
_UNSUPPORTED_METHOD_HINTS: dict[str, str] = {
    "initialize": f"The gRPC transport has no initialize handshake. {_USE_SESSION_HELPER}",
    "server/discover": f"The Mcp gRPC service has no RPC for discovery. {_USE_SESSION_HELPER}",
    "subscriptions/listen": "The Mcp gRPC service has no RPC that sends notifications from the server.",
}


class GRPCClientDispatcher(Dispatcher[TransportContext]):
    """Client-side gRPC dispatcher for MCP."""

    def __init__(
        self,
        address: str | None = None,
        channel: grpc.aio.Channel | None = None,
        *,
        credentials: grpc.ChannelCredentials | None = None,
        options: list[tuple[str, int | str]] | None = None,
        default_timeout: float | None = None,
        metadata: Sequence[tuple[str, str | bytes]] | None = None,
        wait_for_ready: bool | None = None,
        compression: grpc.Compression | None = None,
    ):
        """Initialize the client dispatcher.

        Provide either `address` (managed mode — the dispatcher constructs and
        owns the channel) or `channel` (external mode — the caller owns the
        channel and is responsible for closing it).

        Args:
            address: Target endpoint (e.g. "localhost:50051"). Required when
                `channel` is not given.
            channel: Pre-constructed `grpc.aio.Channel`. When set, lifecycle
                is the caller's responsibility.
            credentials: Channel credentials for secure connections. Ignored
                when `channel` is provided.
            options: Channel options forwarded to `grpc.aio.{insecure,secure}_channel`.
            default_timeout: Fallback per-call timeout (seconds) used when a
                request does not supply one via `CallOptions`.
            metadata: gRPC metadata for every call, for example an
                `authorization` entry. Keys must be lowercase.
            wait_for_ready: When true, a call waits for the channel to
                connect and does not fail immediately.
            compression: Compression for every call.
        """
        self.address = address
        self.external_channel = channel is not None
        self.default_timeout = default_timeout
        self.metadata: tuple[tuple[str, str | bytes], ...] = tuple(metadata or ())
        self.wait_for_ready = wait_for_ready
        self.compression = compression

        if channel is not None:
            self.channel = channel
        elif address is None:
            raise ValueError("either `address` or `channel` is required")
        elif credentials is not None:
            self.channel = grpc.aio.secure_channel(address, credentials, options=options)
        else:
            self.channel = grpc.aio.insecure_channel(address, options=options)

        self.stub = mcp_pb2_grpc.McpStub(self.channel)
        self._close_event = anyio.Event()
        self._closed = False

    async def run(
        self,
        on_request: OnRequest,
        on_notify: OnNotify,
        on_notify_intercept: Callable[[str, Mapping[str, Any] | None], bool] | None = None,
        *,
        task_status: anyio.abc.TaskStatus[None] = anyio.TASK_STATUS_IGNORED,
    ) -> None:
        """Drive the client dispatcher.

        Since this is a client-side unary transport, it has no receive loop.
        It calls `task_status.started()` and blocks until `close()` is called.
        The try/finally ensures the managed channel is released if the runner
        task group is cancelled during teardown.
        """
        task_status.started()
        try:
            await self._close_event.wait()
        finally:
            await self.close()

    async def close(self) -> None:
        """Close the dispatcher (idempotent)."""
        self._close_event.set()
        if not self.external_channel and not self._closed:
            self._closed = True
            logger.info("Closing managed gRPC channel")
            await self.channel.close()

    def _resolve_timeout(self, opts: CallOptions | None) -> float | None:
        if opts is not None:
            t = opts.get("timeout")
            if t is not None:
                return t
        return self.default_timeout

    def _call_metadata(
        self, opts: CallOptions | None, params: Mapping[str, Any]
    ) -> tuple[tuple[str, str | bytes], ...]:
        """Return the gRPC metadata for one call.

        The fixed entries come first. Then come the transport headers that
        the SDK attached to the request: the protocol version, the method,
        and the name of the tool, prompt, or resource. HTTP transports send
        them as HTTP headers; here they travel as gRPC metadata, so a proxy
        or an interceptor can read them without the message body. The trace
        context of `_meta` comes last, unless an entry with that name exists.
        """
        entries = list(self.metadata)
        headers = opts.get("headers", {}) if opts is not None else {}
        for name, value in headers.items():
            # gRPC accepts only lowercase keys and printable ASCII text values.
            if value.isascii() and value.isprintable():
                entries.append((name.lower(), value))
            else:
                logger.debug("Not sending header %s as gRPC metadata: the value is not printable ASCII", name)
        present = {name for name, _ in entries}
        entries.extend(entry for entry in convert.trace_context_from_meta(params) if entry[0] not in present)
        return tuple(entries)

    async def send_raw_request(
        self,
        method: str,
        params: Mapping[str, Any] | None,
        opts: CallOptions | None = None,
    ) -> dict[str, Any]:
        """Send a request to the server and await the result.

        gRPC unary transport does not perform an MCP-level initialize handshake
        (no capability negotiation, no protocol-version exchange). Callers must
        not invoke `session.initialize()` against this transport; doing so will
        raise METHOD_NOT_FOUND.

        Dict-in / dict-out: the SDK has already validated `params` against the
        request's Pydantic schema before calling us, and will validate the
        returned dict against the result schema after we return. We translate
        directly between dict and proto without an intermediate Pydantic
        round-trip on either side.
        """
        binding = methods.BY_METHOD.get(method)
        if binding is None:
            hint = _UNSUPPORTED_METHOD_HINTS.get(method)
            raise MCPError(
                code=mcp_types.METHOD_NOT_FOUND,
                message=f"Method not found: {method}. {hint}" if hint else f"Method not found: {method}",
            )

        timeout = self._resolve_timeout(opts)
        # Defensive default so converters can read with .get(); the SDK passes
        # None for methods that take no params.
        params_dict: dict[str, Any] = dict(params) if params else {}

        if params_dict.get("cursor") is not None:
            # The proto list messages have no cursor fields. The server returns all items in one response.
            raise MCPError(
                code=mcp_types.INVALID_PARAMS,
                message="The gRPC transport cannot send a pagination cursor; a list request returns all items",
            )

        request_proto = binding.params_to_request(params_dict)
        rpc = getattr(self.stub, binding.rpc)
        try:
            response_proto = await rpc(
                request_proto,
                timeout=timeout,
                metadata=self._call_metadata(opts, params_dict),
                wait_for_ready=self.wait_for_ready,
                compression=self.compression,
            )
        except grpc.aio.AioRpcError as e:
            context = binding.error_context(params_dict)
            raise errors.grpc_error_to_mcp_error(e, f"Error during {binding.rpc}{context}") from e
        return binding.response_to_result(response_proto)

    async def notify(self, method: str, params: Mapping[str, Any] | None, opts: CallOptions | None = None) -> None:
        """Send a notification.

        Unary gRPC has no backchannel; notifications are not supported.
        """
        raise NoBackChannelError(method)


def adopt_modern_protocol(
    session: ClientSession,
    *,
    server_capabilities: mcp_types.ServerCapabilities | None = None,
    instructions: str | None = None,
) -> mcp_types.DiscoverResult:
    """Make `session` use the newest per-request protocol version, without a handshake.

    After this call, each request carries the protocol version, the client
    information, and the client capabilities in `_meta`.

    The `Mcp` gRPC service has no RPC for `server/discover`, so the session
    gets a configured `DiscoverResult` and not one from the server.

    Args:
        session: A `ClientSession` that uses a `GRPCClientDispatcher`.
        server_capabilities: The capabilities that `session.server_capabilities`
            reports. The default is the set of capabilities that the gRPC
            service can carry: tools, resources, prompts, and completions.
        instructions: The text that `session.instructions` reports.

    Returns:
        The `DiscoverResult` that the session now holds.
    """
    if server_capabilities is None:
        server_capabilities = mcp_types.ServerCapabilities(
            tools=mcp_types.ToolsCapability(),
            resources=mcp_types.ResourcesCapability(),
            prompts=mcp_types.PromptsCapability(),
            completions=mcp_types.CompletionsCapability(),
        )
    result = mcp_types.DiscoverResult(
        supported_versions=[LATEST_MODERN_VERSION],
        capabilities=server_capabilities,
        instructions=instructions,
    )
    session.adopt(result)
    return result


@asynccontextmanager
async def grpc_client_session(
    address: str | None = None,
    *,
    channel: grpc.aio.Channel | None = None,
    credentials: grpc.ChannelCredentials | None = None,
    options: list[tuple[str, int | str]] | None = None,
    default_timeout: float | None = None,
    metadata: Sequence[tuple[str, str | bytes]] | None = None,
    wait_for_ready: bool | None = None,
    compression: grpc.Compression | None = None,
    server_capabilities: mcp_types.ServerCapabilities | None = None,
    instructions: str | None = None,
    **session_kwargs: Any,
) -> AsyncIterator[ClientSession]:
    """Open an SDK `ClientSession` over gRPC that is ready for requests.

    This is the usual way to connect. It builds a `GRPCClientDispatcher`,
    enters a `ClientSession` on it, and calls `adopt_modern_protocol`.

    Args:
        address: Target endpoint, for example "localhost:50051". Necessary
            when `channel` is not given.
        channel: An existing `grpc.aio.Channel`. The caller closes it.
        credentials: Channel credentials for a secure connection.
        options: gRPC channel options.
        default_timeout: Timeout in seconds for requests that set none.
        metadata: gRPC metadata for every call, for example an
            `authorization` entry. Keys must be lowercase.
        wait_for_ready: When true, a call waits for the channel to connect.
        compression: Compression for every call.
        server_capabilities: See `adopt_modern_protocol`.
        instructions: See `adopt_modern_protocol`.
        **session_kwargs: Other `ClientSession` arguments, for example
            `client_info` or `elicitation_callback`.
    """
    dispatcher = GRPCClientDispatcher(
        address,
        channel,
        credentials=credentials,
        options=options,
        default_timeout=default_timeout,
        metadata=metadata,
        wait_for_ready=wait_for_ready,
        compression=compression,
    )
    async with ClientSession(dispatcher=dispatcher, **session_kwargs) as session:
        adopt_modern_protocol(session, server_capabilities=server_capabilities, instructions=instructions)
        yield session
