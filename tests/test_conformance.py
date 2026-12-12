"""Conformance tests for gRPC dispatcher contract."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest import IsolatedAsyncioTestCase

from absl.testing import absltest
import anyio
import grpc
from mcp.shared.dispatcher import OnNotify, OnRequest
from mcp.shared.exceptions import MCPError, NoBackChannelError
import mcp.types as mcp_types
from mcp_grpc_transport_proto import mcp_pb2_grpc

from mcp_grpc_transport import GRPCClientDispatcher
from mcp_grpc_transport import server as server_module
from mcp_grpc_transport.server import GRPCServerDispatcher, McpServicer
from tests.helpers import find_free_port


@asynccontextmanager
async def running_pair(
    client: GRPCClientDispatcher,
    server: GRPCServerDispatcher,
    *,
    server_on_request: OnRequest,
    server_on_notify: OnNotify,
) -> AsyncIterator[None]:
    """Drive both dispatchers under one task group and tear them down on exit."""

    async def mock_client_on_request(*args: Any) -> dict[str, Any]:
        return {}

    async def mock_client_on_notify(*args: Any) -> None:
        pass

    async with anyio.create_task_group() as tg:
        await tg.start(server.run, server_on_request, server_on_notify)
        await tg.start(client.run, mock_client_on_request, mock_client_on_notify)
        try:
            yield
        finally:
            tg.cancel_scope.cancel()


class _BlockingHandler:
    """Server `on_request` that never returns; it records how the transport stops it."""

    def __init__(self) -> None:
        self.started = anyio.Event()
        self.cancelled = anyio.Event()
        self.cancel_requested = anyio.Event()

    async def __call__(self, ctx: Any, method: str, params: Any) -> dict[str, Any]:
        self.cancel_requested = ctx.cancel_requested
        self.started.set()
        try:
            await anyio.Event().wait()
        except anyio.get_cancelled_exc_class():
            self.cancelled.set()
            raise
        return {}

    async def wait_until_stopped(self) -> None:
        """Wait until the handler task is cancelled and its context reports the cancellation."""
        with anyio.fail_after(5):
            await self.cancelled.wait()
            await self.cancel_requested.wait()


class DispatcherConformanceTest(absltest.TestCase, IsolatedAsyncioTestCase):
    """Async tests share a fresh client/server dispatcher pair per case.

    Mixes `absltest.TestCase` (for richer assertions like `assertLen`) with
    `IsolatedAsyncioTestCase` (for native async test method support — absl
    doesn't ship an async-aware TestCase).
    """

    async def asyncSetUp(self) -> None:
        port = find_free_port()
        self.address = f"localhost:{port}"
        self.grpc_server = grpc.aio.server()
        self.servicer = McpServicer()
        mcp_pb2_grpc.add_McpServicer_to_server(self.servicer, self.grpc_server)
        self.grpc_server.add_insecure_port(self.address)
        await self.grpc_server.start()

        self.server_dispatcher = GRPCServerDispatcher(self.servicer)
        self.client_dispatcher = GRPCClientDispatcher(self.address)

    async def asyncTearDown(self) -> None:
        self.server_dispatcher.close()
        await self.client_dispatcher.close()
        await self.grpc_server.stop(0)

    async def test_send_raw_request_success(self):
        async def on_request(ctx, method, params):
            self.assertEqual(method, "tools/list")
            return {"tools": [{"name": "test", "inputSchema": {"type": "object"}}]}

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=on_request, server_on_notify=on_notify,
        ):
            res = await self.client_dispatcher.send_raw_request("tools/list", {})

        self.assertIn("tools", res)
        self.assertEqual(res["tools"][0]["name"], "test")

    async def test_send_raw_request_mcp_error_keeps_code_message_and_data(self):
        data = {"supported": ["2026-07-28"], "requested": "1900-01-01"}

        async def on_request(ctx, method, params):
            raise MCPError(
                code=mcp_types.UNSUPPORTED_PROTOCOL_VERSION, message="Unsupported protocol version", data=data
            )

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=on_request, server_on_notify=on_notify,
        ):
            with self.assertRaises(MCPError) as cm:
                await self.client_dispatcher.send_raw_request("tools/list", {})

        self.assertEqual(cm.exception.error.code, mcp_types.UNSUPPORTED_PROTOCOL_VERSION)
        self.assertEqual(cm.exception.message, "Unsupported protocol version")
        self.assertEqual(cm.exception.data, data)

    async def test_send_raw_request_generic_error_keeps_internal_text_on_the_server(self):
        async def on_request(ctx, method, params):
            raise ValueError("secret-internal-detail")

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=on_request, server_on_notify=on_notify,
        ):
            with self.assertRaises(MCPError) as cm, self.assertLogs("mcp_grpc_transport.server", "ERROR") as logs:
                await self.client_dispatcher.send_raw_request("tools/list", {})

        self.assertEqual(cm.exception.error.code, mcp_types.INTERNAL_ERROR)
        self.assertNotIn("secret-internal-detail", cm.exception.message)
        self.assertIn("secret-internal-detail", "\n".join(logs.output))

    async def test_server_to_client_request_raises_no_backchannel(self):
        async def on_request(ctx, method, params):
            self.assertFalse(ctx.can_send_request)
            with self.assertRaises(NoBackChannelError):
                await ctx.send_raw_request("sampling/createMessage", {})
            return {"tools": []}

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=on_request, server_on_notify=on_notify,
        ):
            await self.client_dispatcher.send_raw_request("tools/list", {})

    async def test_client_notify_always_raises(self):
        """Unary gRPC has no backchannel; the dispatcher rejects every notify.

        The calls pass `opts` positionally, as `ClientSession` does.
        """

        async def on_request(ctx, m, p):
            return {}

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=on_request, server_on_notify=on_notify,
        ):
            with self.assertRaises(NoBackChannelError):
                await self.client_dispatcher.notify("notifications/initialized", {}, {})
            with self.assertRaises(NoBackChannelError):
                await self.client_dispatcher.notify("notifications/roots/list_changed", {}, {})

    async def test_expired_deadline_gives_request_timeout_and_cancels_the_handler(self):
        handler = _BlockingHandler()

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=handler, server_on_notify=on_notify,
        ):
            with self.assertRaises(MCPError) as cm:
                await self.client_dispatcher.send_raw_request("tools/list", {}, {"timeout": 0.1})
            await handler.wait_until_stopped()

        self.assertEqual(cm.exception.error.code, mcp_types.REQUEST_TIMEOUT)

    async def test_client_cancellation_cancels_the_handler(self):
        handler = _BlockingHandler()

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=handler, server_on_notify=on_notify,
        ):
            async with anyio.create_task_group() as tg:
                tg.start_soon(self.client_dispatcher.send_raw_request, "tools/list", {})
                await handler.started.wait()
                tg.cancel_scope.cancel()
            await handler.wait_until_stopped()

    async def test_list_request_returns_all_pages_for_each_list_method(self):
        """The proto has no cursor fields, so the server follows `nextCursor` itself."""
        page_keys = {
            "tools/list": ("tools", {"inputSchema": {"type": "object"}}),
            "resources/list": ("resources", {"uri": "file:///x"}),
            "resources/templates/list": ("resourceTemplates", {"uriTemplate": "file:///{x}"}),
            "prompts/list": ("prompts", {}),
        }
        cursors_seen: list[object] = []

        async def on_request(ctx, method, params):
            key, extra = page_keys[method]
            cursor = (params or {}).get("cursor")
            cursors_seen.append(cursor)
            page_number = {None: 1, "to-2": 2, "to-3": 3}[cursor]
            page: dict[str, Any] = {key: [{"name": f"item-{page_number}", **extra}], "ttlMs": 100 * page_number}
            if page_number < 3:
                page["nextCursor"] = f"to-{page_number + 1}"
            return page

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=on_request, server_on_notify=on_notify,
        ):
            for method, (key, _) in page_keys.items():
                with self.subTest(method=method):
                    cursors_seen.clear()
                    result = await self.client_dispatcher.send_raw_request(method, {})

                    self.assertEqual([item["name"] for item in result[key]], ["item-1", "item-2", "item-3"])
                    self.assertEqual(cursors_seen, [None, "to-2", "to-3"])
                    self.assertNotIn("nextCursor", result)
                    self.assertEqual(result["ttlMs"], 100)

    async def test_list_that_never_ends_stops_with_an_error(self):
        async def on_request(ctx, method, params):
            return {"tools": [], "nextCursor": "again"}

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=on_request, server_on_notify=on_notify,
        ):
            with self.assertRaises(MCPError) as cm, self.assertLogs("mcp_grpc_transport.server", "ERROR"):
                await self.client_dispatcher.send_raw_request("tools/list", {})

        self.assertEqual(cm.exception.error.code, mcp_types.INTERNAL_ERROR)

    async def test_client_rejects_a_pagination_cursor(self):
        with self.assertRaises(MCPError) as cm:
            await self.client_dispatcher.send_raw_request("tools/list", {"cursor": "to-2"})

        self.assertEqual(cm.exception.error.code, mcp_types.INVALID_PARAMS)
        self.assertIn("cursor", cm.exception.message)

    async def test_dropped_progress_logs_one_warning(self):
        server_module._warned_dropped_notifications.clear()

        async def on_request(ctx, method, params):
            await ctx.progress(1, 2)
            await ctx.progress(2, 2)
            return {"tools": []}

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=on_request, server_on_notify=on_notify,
        ):
            with self.assertLogs("mcp_grpc_transport.server", "WARNING") as logs:
                await self.client_dispatcher.send_raw_request("tools/list", {})

        self.assertLen(logs.output, 1)
        self.assertIn("notifications/progress", logs.output[0])

    async def test_unsupported_method_error_explains_the_limit(self):
        expected_hints = {
            "initialize": "adopt_modern_protocol",
            "server/discover": "adopt_modern_protocol",
            "subscriptions/listen": "no RPC that sends notifications",
        }
        for method, hint in expected_hints.items():
            with self.subTest(method=method):
                with self.assertRaises(MCPError) as cm:
                    await self.client_dispatcher.send_raw_request(method, {})
                self.assertEqual(cm.exception.error.code, mcp_types.METHOD_NOT_FOUND)
                self.assertIn(hint, cm.exception.message)

    async def test_meta_round_trips_to_server(self):
        """`_meta` supplied on the client must reach the server's handler params."""
        seen_params: dict[str, Any] = {}

        async def on_request(ctx, method, params):
            seen_params.update(params or {})
            return {"tools": []}

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=on_request, server_on_notify=on_notify,
        ):
            await self.client_dispatcher.send_raw_request(
                "tools/list", {"_meta": {"trace_id": "abc-123"}}
            )

        self.assertEqual(seen_params.get("_meta"), {"trace_id": "abc-123"})

    async def test_error_preserves_original_mcp_code(self):
        """All three INVALID_ARGUMENT-mapped MCP codes must round-trip exactly."""
        raise_code: list[int] = [mcp_types.PARSE_ERROR]

        async def on_request(ctx, method, params):
            raise MCPError(code=raise_code[0], message="boom")

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=on_request, server_on_notify=on_notify,
        ):
            for code in (mcp_types.PARSE_ERROR, mcp_types.INVALID_REQUEST, mcp_types.INVALID_PARAMS):
                raise_code[0] = code
                with self.assertRaises(MCPError) as cm:
                    await self.client_dispatcher.send_raw_request("tools/list", {})
                self.assertEqual(cm.exception.error.code, code, f"expected {code}")

    async def test_server_dispatch_context_notify_raises_no_backchannel(self):
        """ctx.notify must raise NoBackChannelError (was previously a silent drop)."""

        async def on_request(ctx, method, params):
            with self.assertRaises(NoBackChannelError):
                await ctx.notify("notifications/progress", {}, {})
            return {"tools": []}

        async def on_notify(ctx, m, p):
            pass

        async with running_pair(
            self.client_dispatcher, self.server_dispatcher,
            server_on_request=on_request, server_on_notify=on_notify,
        ):
            await self.client_dispatcher.send_raw_request("tools/list", {})

    async def test_server_dispatcher_notify_raises_no_backchannel(self):
        """The dispatcher-level notify path also rejects backchannel attempts."""
        with self.assertRaises(NoBackChannelError):
            await self.server_dispatcher.notify("notifications/progress", {}, {})


class ClientConstructionTest(absltest.TestCase):

    def test_requires_address_or_channel(self):
        """Constructing a dispatcher with neither address nor channel must fail loudly."""
        with self.assertRaisesRegex(ValueError, "address.*channel"):
            GRPCClientDispatcher()


if __name__ == "__main__":
    absltest.main()
