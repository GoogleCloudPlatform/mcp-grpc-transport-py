"""Server-side gRPC transport for MCP."""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import logging
from typing import Any, TypeVar

import anyio
import anyio.abc
from google.protobuf.message import Message
import grpc
from mcp.server import MCPServer, Server
from mcp.server.connection import Connection
from mcp.server.runner import serve_one
from mcp.shared.dispatcher import CallOptions, DispatchContext, Dispatcher, OnNotify, OnRequest
from mcp.shared.exceptions import MCPError, NoBackChannelError
from mcp.shared.inbound import InboundLadderRejection, classify_inbound_request
from mcp.shared.message import ServerMessageMetadata
from mcp.shared.transport_context import TransportContext
from mcp.types import INTERNAL_ERROR, RequestId
from mcp_grpc_transport_proto import mcp_messages_pb2, mcp_pb2, mcp_pb2_grpc

from mcp_grpc_transport import convert, errors, methods

logger = logging.getLogger(__name__)

RequestT = TypeVar("RequestT", bound=Message)
ResponseT = TypeVar("ResponseT", bound=Message)


def grpc_on_request(server: Server[Any], lifespan_state: Any) -> OnRequest:
    """Return an OnRequest callback that serves each RPC as one MCP request.

    Each request must carry the 2026-07-28 envelope in `_meta`: the protocol
    version and the client capabilities. The SDK classification ladder
    rejects a request without the envelope, or with an unsupported protocol
    version, before the handler runs.
    """

    async def handle(
        dctx: DispatchContext[TransportContext], method: str, params: Mapping[str, Any] | None
    ) -> dict[str, Any]:
        # `headers=None`: gRPC metadata does not mirror the envelope, so there is nothing to compare.
        route = classify_inbound_request({"method": method, "params": params})
        if isinstance(route, InboundLadderRejection):
            raise MCPError(code=route.code, message=route.message, data=route.data)
        connection = Connection.from_envelope(
            route.protocol_version,
            route.client_info,
            route.client_capabilities,
        )
        return await serve_one(
            server,
            dctx,
            method,
            params,
            connection=connection,
            lifespan_state=lifespan_state,
        )

    return handle


def _lowlevel_server(mcp_server: Server[Any] | MCPServer) -> Server[Any]:
    """Return the low-level `Server` that the SDK runner needs.

    SDK 2.3.0 has no public accessor on `MCPServer`, so this function is the
    only place that reads the private attribute.
    """
    if isinstance(mcp_server, MCPServer):
        return mcp_server._lowlevel_server
    return mcp_server


# Default grace period for managed gRPC server shutdown. None would mean
# immediate termination, which kills in-flight RPCs; 5s gives them a chance
# to finish cleanly while still being a sensible upper bound for tests.
DEFAULT_STOP_GRACE_SECONDS: float = 5.0


@dataclass(kw_only=True, frozen=True)
class GrpcTransportContext(TransportContext):
    """Transport data of one inbound gRPC request.

    A handler reads it from `ctx.request` (low-level `Server`) or from
    `ctx.request_context.request` (`MCPServer`).

    The inherited `headers` field has the text entries of the invocation
    metadata. When a key occurs more than once, its values are joined
    with ", ".
    """

    metadata: tuple[tuple[str, str | bytes], ...] = ()
    """All entries of the invocation metadata, in order. Values of `-bin` keys are bytes."""

    peer: str | None = None
    """Address of the client, for example `ipv4:127.0.0.1:53124`."""

    auth_context: Mapping[str, tuple[bytes, ...]] = field(default_factory=dict[str, tuple[bytes, ...]])
    """Authentication properties of the connection, for example the peer certificate names with TLS."""

    @classmethod
    def from_servicer_context(cls, context: grpc.aio.ServicerContext[Any, Any]) -> "GrpcTransportContext":
        metadata: tuple[tuple[str, str | bytes], ...] = tuple(
            (key, value) for key, value in context.invocation_metadata() or ()
        )
        headers: dict[str, str] = {}
        for key, value in metadata:
            if isinstance(value, str):
                headers[key] = f"{headers[key]}, {value}" if key in headers else value
        return cls(
            kind="grpc",
            can_send_request=False,
            headers=headers,
            metadata=metadata,
            peer=context.peer(),
            auth_context={key: tuple(values) for key, values in context.auth_context().items()},
        )


class GRPCDispatchContext(DispatchContext[TransportContext]):
    """Per-request context for gRPC transport."""

    def __init__(self, transport_ctx: TransportContext):
        self._transport = transport_ctx
        self._cancel_event = anyio.Event()
        # The SDK gives `request_context` to handlers as `ctx.request`.
        self._message_metadata = ServerMessageMetadata(request_context=transport_ctx, can_send_request=False)

    @property
    def transport(self) -> TransportContext:
        return self._transport

    @property
    def can_send_request(self) -> bool:
        # gRPC unary transport is stateless and does not support server-initiated requests.
        return False

    @property
    def request_id(self) -> RequestId | None:
        return None

    @property
    def message_metadata(self) -> ServerMessageMetadata:
        return self._message_metadata

    @property
    def cancel_requested(self) -> anyio.Event:
        return self._cancel_event

    async def progress(self, progress: float, total: float | None = None, message: str | None = None) -> None:
        # Progress notifications require a server->client channel which unary gRPC does not provide.
        # We drop them rather than raise, so handlers that opportunistically report progress still work.
        _log_dropped_notification("notifications/progress")

    async def send_raw_request(
        self,
        method: str,
        params: Mapping[str, Any] | None,
        opts: CallOptions | None = None,
    ) -> dict[str, Any]:
        raise NoBackChannelError(method)

    async def notify(self, method: str, params: Mapping[str, Any] | None, opts: CallOptions | None = None) -> None:
        # Server-to-client notifications are not supported on stateless unary gRPC.
        _log_dropped_notification(method)
        raise NoBackChannelError(method)


# The notification methods for which the one-time warning was logged.
_warned_dropped_notifications: set[str] = set()


def _log_dropped_notification(method: str) -> None:
    """Log that a notification has no path to the client: one warning for each method, then debug."""
    if method in _warned_dropped_notifications:
        logger.debug("Dropping %s: the gRPC transport cannot send notifications to the client", method)
        return
    _warned_dropped_notifications.add(method)
    logger.warning(
        "Dropping %s: the gRPC transport cannot send notifications to the client. "
        "More drops of this method are logged at debug level.",
        method,
    )


# Upper limit for the pages of one list request, as a guard against a handler that never ends its list.
MAX_LIST_PAGES = 1000


async def _collect_pages(
    on_request: OnRequest,
    dctx: DispatchContext[TransportContext],
    method: str,
    params: dict[str, Any],
    first_page: dict[str, Any],
    page_key: str,
) -> dict[str, Any]:
    """Return the complete list for a list request.

    The proto list messages have no cursor fields, so a client cannot ask for
    a second page. The server calls the handler again with each `nextCursor`
    and returns all items in one result. The result keeps the envelope of the
    first page and the shortest `ttlMs` of all pages.
    """
    cursor = first_page.get("nextCursor")
    if cursor is None:
        return first_page

    result = {key: value for key, value in first_page.items() if key != "nextCursor"}
    items: list[Any] = list(first_page.get(page_key) or [])
    pages = 1
    while cursor is not None:
        if pages >= MAX_LIST_PAGES:
            logger.error("%s did not end after %d pages", method, MAX_LIST_PAGES)
            raise MCPError(code=INTERNAL_ERROR, message=f"The list has more than {MAX_LIST_PAGES} pages")
        page = await on_request(dctx, method, {**params, "cursor": cursor})
        items.extend(page.get(page_key) or [])
        if "ttlMs" in result and "ttlMs" in page:
            result["ttlMs"] = min(result["ttlMs"], page["ttlMs"])
        cursor = page.get("nextCursor")
        pages += 1
    result[page_key] = items
    return result


class McpServicer(mcp_pb2_grpc.McpServicer):
    """gRPC servicer mapping RPCs to MCP handlers.

    All translation happens directly between dicts and protos via `convert.py`;
    we deliberately avoid building intermediate Pydantic models because the
    SDK runner validates `params` before invoking the handler and validates
    the handler's result before returning it to us, so any Pydantic step here
    is redundant work.
    """

    def __init__(self):
        self._on_request: OnRequest | None = None
        self._on_notify: OnNotify | None = None
        self._in_progress = 0
        # Set when the last request in progress ends; None while no request is in progress.
        self._idle: anyio.Event | None = None

    def set_handlers(self, on_request: OnRequest | None, on_notify: OnNotify | None) -> None:
        self._on_request = on_request
        self._on_notify = on_notify

    async def wait_idle(self, grace: float | None) -> None:
        """Wait until no request is in progress, for `grace` seconds at most. None does not wait."""
        idle = self._idle
        if idle is None or grace is None:
            return
        with anyio.move_on_after(grace):
            await idle.wait()

    async def _handle_rpc(
        self,
        binding: methods.MethodBinding[RequestT, ResponseT],
        request: RequestT,
        context: grpc.aio.ServicerContext,
    ) -> ResponseT:
        # Snapshot the callback to avoid TOCTOU between the None-check and the call:
        # set_handlers(None, None) can race with an in-flight RPC during shutdown.
        on_request = self._on_request
        if on_request is None:
            await context.abort(grpc.StatusCode.UNAVAILABLE, "Server not ready")

        transport_ctx = GrpcTransportContext.from_servicer_context(context)
        dctx = GRPCDispatchContext(transport_ctx)
        if self._idle is None:
            self._idle = anyio.Event()
        self._in_progress += 1
        try:
            params = binding.request_to_params(request)
            convert.add_trace_context_to_meta(params, transport_ctx.headers or {})
            result_dict = await on_request(dctx, binding.method, params)
            if binding.page_key is not None:
                result_dict = await _collect_pages(
                    on_request, dctx, binding.method, params, result_dict, binding.page_key
                )
            return binding.result_to_response(result_dict)
        except asyncio.CancelledError:
            # gRPC cancels this task when the client cancels the call or the deadline expires.
            dctx.cancel_requested.set()
            raise
        except Exception as e:
            if not isinstance(e, MCPError):
                logger.exception("Internal error in RPC handler: %s", binding.method)
            mcp_err = errors.exception_to_mcp_error(e)
            grpc_code, message, metadata = errors.mcp_error_to_grpc_status(mcp_err)
            await context.abort(grpc_code, message, metadata)
        finally:
            self._in_progress -= 1
            if self._in_progress == 0:
                self._idle.set()
                self._idle = None

    async def ListTools(
        self,
        request: mcp_messages_pb2.ListToolsRequest,
        context: grpc.aio.ServicerContext,
    ) -> mcp_messages_pb2.ListToolsResponse:
        return await self._handle_rpc(methods.LIST_TOOLS, request, context)

    async def CallTool(
        self,
        request: mcp_messages_pb2.CallToolRequest,
        context: grpc.aio.ServicerContext,
    ) -> mcp_messages_pb2.CallToolResponse:
        if not request.HasField("request") or not request.request.name:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Missing tool name")
        return await self._handle_rpc(methods.CALL_TOOL, request, context)

    async def ListResources(
        self,
        request: mcp_messages_pb2.ListResourcesRequest,
        context: grpc.aio.ServicerContext,
    ) -> mcp_messages_pb2.ListResourcesResponse:
        return await self._handle_rpc(methods.LIST_RESOURCES, request, context)

    async def ListResourceTemplates(
        self,
        request: mcp_messages_pb2.ListResourceTemplatesRequest,
        context: grpc.aio.ServicerContext,
    ) -> mcp_messages_pb2.ListResourceTemplatesResponse:
        return await self._handle_rpc(methods.LIST_RESOURCE_TEMPLATES, request, context)

    async def ReadResource(
        self,
        request: mcp_messages_pb2.ReadResourceRequest,
        context: grpc.aio.ServicerContext,
    ) -> mcp_messages_pb2.ReadResourceResponse:
        if not request.uri:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Missing resource URI")
        return await self._handle_rpc(methods.READ_RESOURCE, request, context)

    async def ListPrompts(
        self,
        request: mcp_messages_pb2.ListPromptsRequest,
        context: grpc.aio.ServicerContext,
    ) -> mcp_messages_pb2.ListPromptsResponse:
        return await self._handle_rpc(methods.LIST_PROMPTS, request, context)

    async def GetPrompt(
        self,
        request: mcp_messages_pb2.GetPromptRequest,
        context: grpc.aio.ServicerContext,
    ) -> mcp_messages_pb2.GetPromptResponse:
        if not request.name:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Missing prompt name")
        return await self._handle_rpc(methods.GET_PROMPT, request, context)

    async def Complete(
        self,
        request: mcp_messages_pb2.CompletionRequest,
        context: grpc.aio.ServicerContext,
    ) -> mcp_messages_pb2.CompletionResponse:
        if not request.HasField("resource_reference") and not request.HasField("prompt_reference"):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Missing completion reference")
        return await self._handle_rpc(methods.COMPLETE, request, context)


class GRPCServerDispatcher(Dispatcher[TransportContext]):
    """Server-side gRPC dispatcher."""

    def __init__(self, servicer: McpServicer):
        self.servicer = servicer
        self._close_event = anyio.Event()

    async def run(
        self,
        on_request: OnRequest,
        on_notify: OnNotify,
        on_notify_intercept: Callable[[str, Mapping[str, Any] | None], bool] | None = None,
        *,
        task_status: anyio.abc.TaskStatus[None] = anyio.TASK_STATUS_IGNORED,
    ) -> None:
        """Register handlers and park until closed."""
        self.servicer.set_handlers(on_request, on_notify)
        task_status.started()
        try:
            await self._close_event.wait()
        finally:
            self.servicer.set_handlers(None, None)

    def close(self):
        """Unblock run()."""
        self._close_event.set()

    async def send_raw_request(
        self,
        method: str,
        params: Mapping[str, Any] | None,
        opts: CallOptions | None = None,
    ) -> dict[str, Any]:
        raise NoBackChannelError(method)

    async def notify(self, method: str, params: Mapping[str, Any] | None, opts: CallOptions | None = None) -> None:
        # Stateless unary gRPC cannot push notifications to the client.
        raise NoBackChannelError(method)


# Full name of the MCP service, for example for health checks.
MCP_SERVICE_NAME: str = mcp_pb2.DESCRIPTOR.services_by_name["Mcp"].full_name


class _HealthService:
    """The standard gRPC health service, with one status for the whole server and for the MCP service."""

    def __init__(self, servicer: Any, serving: Any, not_serving: Any):
        self._servicer = servicer
        self._serving = serving
        self._not_serving = not_serving

    async def set_serving(self, serving: bool) -> None:
        status = self._serving if serving else self._not_serving
        # The empty name is the conventional name for the health of the whole server.
        for service in ("", MCP_SERVICE_NAME):
            await self._servicer.set(service, status)


def _add_health_service(server: grpc.aio.Server) -> _HealthService:
    # The import is here because the package is an optional dependency.
    try:
        from grpc_health.v1 import health, health_pb2, health_pb2_grpc
    except ImportError as error:
        raise ImportError("enable_health needs the 'health' extra: install mcp-grpc-transport[health]") from error

    # The type stubs of grpc_health do not declare the `aio` module, so read it by name.
    health_aio: Any = getattr(health, "aio")  # noqa: B009
    servicer = health_aio.HealthServicer()
    health_pb2_grpc.add_HealthServicer_to_server(servicer, server)
    return _HealthService(
        servicer,
        health_pb2.HealthCheckResponse.SERVING,
        health_pb2.HealthCheckResponse.NOT_SERVING,
    )


def _add_reflection_service(server: grpc.aio.Server, *, with_health: bool) -> None:
    # The import is here because the package is an optional dependency.
    try:
        from grpc_reflection.v1alpha import reflection
    except ImportError as error:
        raise ImportError(
            "enable_reflection needs the 'reflection' extra: install mcp-grpc-transport[reflection]"
        ) from error

    service_names = [MCP_SERVICE_NAME, reflection.SERVICE_NAME]
    if with_health:
        service_names.append("grpc.health.v1.Health")
    reflection.enable_server_reflection(service_names, server)


class _ReadySignal:
    """`TaskStatus` for `Dispatcher.run()` that completes a future when the dispatcher is ready."""

    def __init__(self, ready: "asyncio.Future[None]"):
        self._ready = ready

    def started(self, value: None = None) -> None:
        if not self._ready.done():
            self._ready.set_result(None)


class McpGrpcServer:
    """Orchestrator for MCP gRPC server.

    Operates in two modes:

    * **Managed** — provide `address` (and optionally `credentials`, `options`,
      and `interceptors`); the orchestrator constructs and owns the underlying
      `grpc.aio.Server`.
    * **Unmanaged** — provide a pre-built `server`; the orchestrator only owns
      the runner loop and leaves the gRPC server lifecycle to the caller.

    An instance starts one time. After `stop()`, or after a `start()` that
    failed, create a new instance.
    """

    def __init__(
        self,
        mcp_server: Server | MCPServer,
        address: str | None = None,
        server: grpc.aio.Server | None = None,
        *,
        credentials: grpc.ServerCredentials | None = None,
        options: list[tuple[str, int | str]] | None = None,
        interceptors: Sequence[grpc.aio.ServerInterceptor] | None = None,
        enable_health: bool = False,
        enable_reflection: bool = False,
    ):
        """Initialize the orchestrator.

        Args:
            mcp_server: The SDK server that handles the requests.
            address: Listening address in managed mode, for example "[::]:50051".
            server: An existing `grpc.aio.Server` for unmanaged mode. Construct
                this object before the gRPC server starts, because it adds
                services to the server.
            credentials: Server credentials for a secure port (managed mode).
            options: gRPC server options (managed mode).
            interceptors: gRPC server interceptors (managed mode).
            enable_health: Register the standard gRPC health service. It
                reports SERVING between `start()` and `stop()`. Needs the
                `health` extra.
            enable_reflection: Register the gRPC server reflection service.
                Needs the `reflection` extra.
        """
        self.mcp_server = _lowlevel_server(mcp_server)
        self.address = address
        self.credentials = credentials

        self.external_server = server is not None
        if server is not None:
            self.grpc_server = server
        else:
            if address is None:
                raise ValueError("address is required in managed mode")
            self.grpc_server = grpc.aio.server(options=options, interceptors=interceptors)

        self.servicer = McpServicer()
        mcp_pb2_grpc.add_McpServicer_to_server(self.servicer, self.grpc_server)

        self._health = _add_health_service(self.grpc_server) if enable_health else None
        if enable_reflection:
            _add_reflection_service(self.grpc_server, with_health=enable_health)

        self.dispatcher = GRPCServerDispatcher(self.servicer)
        self._runner: asyncio.Task[None] | None = None
        self._started = False
        self._stopped = False

    async def start(self) -> None:
        """Start the gRPC server (if managed) and the MCP runner.

        If a part of the start fails, the parts that already started are
        stopped again before the exception propagates.
        """
        if self._started or self._stopped:
            raise RuntimeError("McpGrpcServer starts one time; create a new instance")
        self._started = True
        try:
            await self._start()
        except BaseException:
            await self.stop(grace=None)
            raise

    async def _start(self) -> None:
        # Bring the gRPC server up first so the wire is ready before we
        # register handlers. In managed mode we own the listening socket;
        # in unmanaged mode the caller is expected to have started it.
        if not self.external_server:
            # `__init__` rejects managed mode without an address.
            assert self.address is not None
            if self.credentials is not None:
                self.grpc_server.add_secure_port(self.address, self.credentials)
            else:
                self.grpc_server.add_insecure_port(self.address)
            await self.grpc_server.start()

        ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._runner = asyncio.create_task(self._run(ready))
        await ready
        if self._health is not None:
            await self._health.set_serving(True)

    async def _run(self, ready: "asyncio.Future[None]") -> None:
        """Hold the server lifespan open and serve requests until `stop()`.

        This runs in its own task, so the lifespan is entered and left in one
        task. `start()` and `stop()` can then be called from different tasks
        and from inside other task groups.
        """

        async def on_notify(
            dctx: DispatchContext[TransportContext], method: str, params: Mapping[str, Any] | None
        ) -> None:
            raise NoBackChannelError(method)

        try:
            async with self.mcp_server.lifespan(self.mcp_server) as lifespan_state:
                on_request = grpc_on_request(self.mcp_server, lifespan_state)
                await self.dispatcher.run(on_request, on_notify, task_status=_ReadySignal(ready))
        except BaseException as error:
            if ready.done():
                raise
            # The lifespan did not start: report the failure to `start()`.
            ready.set_exception(error)

    async def stop(self, grace: float | None = DEFAULT_STOP_GRACE_SECONDS) -> None:
        """Stop the MCP runner and (if managed) the gRPC server.

        Requests in progress get `grace` seconds to finish before the server
        lifespan closes. New requests are refused during that time. A call
        before `start()`, or a second call, does nothing.

        Args:
            grace: Seconds to allow in-flight RPCs to complete before forcing
                shutdown. Defaults to DEFAULT_STOP_GRACE_SECONDS; pass None to
                terminate immediately.
        """
        if not self._started or self._stopped:
            return
        self._stopped = True
        if self._health is not None:
            await self._health.set_serving(False)
        if not self.external_server:
            # Refuses new RPCs and waits for the RPCs in progress.
            await self.grpc_server.stop(grace)
        else:
            # The caller owns the gRPC server, so refuse new requests here and
            # wait for the requests in progress before the lifespan closes.
            self.servicer.set_handlers(None, None)
            await self.servicer.wait_idle(grace)
        self.dispatcher.close()
        if self._runner is not None:
            await self._runner

    async def wait_for_termination(self) -> None:
        """Wait for the gRPC server to terminate."""
        await self.grpc_server.wait_for_termination()

    async def __aenter__(self) -> "McpGrpcServer":
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.stop()
