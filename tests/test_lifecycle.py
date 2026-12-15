"""Tests for the lifecycle of McpGrpcServer."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest import IsolatedAsyncioTestCase

from absl.testing import absltest
import anyio
import grpc
from mcp.server.lowlevel.server import Server
from mcp.shared.exceptions import MCPError
import mcp.types as mcp_types

from mcp_grpc_transport import McpGrpcServer, grpc_client_session
from tests.helpers import find_free_port


async def _list_no_tools(ctx, params):
    return mcp_types.ListToolsResult(tools=[])


class ServerLifecycleTest(absltest.TestCase, IsolatedAsyncioTestCase):

    def setUp(self) -> None:
        self.address = f"localhost:{find_free_port()}"

    async def test_stop_before_start_and_second_stop_do_nothing(self):
        app = McpGrpcServer(Server("test-server", on_list_tools=_list_no_tools), address=self.address)

        await app.stop()
        await app.start()
        await app.stop()
        await app.stop()

        with self.assertRaisesRegex(RuntimeError, "starts one time"):
            await app.start()

    async def test_failed_start_stops_the_grpc_server(self):
        @asynccontextmanager
        async def broken_lifespan(server: Server) -> AsyncIterator[None]:
            raise RuntimeError("database is down")
            yield

        broken = McpGrpcServer(Server("broken", lifespan=broken_lifespan), address=self.address)
        with self.assertRaisesRegex(RuntimeError, "database is down"):
            await broken.start()

        # The port is free again only if the failed start stopped its gRPC server.
        async with McpGrpcServer(Server("test-server", on_list_tools=_list_no_tools), address=self.address):
            async with grpc_client_session(self.address) as session:
                await session.list_tools()

    async def test_unmanaged_stop_waits_for_requests_in_progress(self):
        events: list[str] = []
        handler_started = anyio.Event()
        release_handler = anyio.Event()

        @asynccontextmanager
        async def lifespan(server: Server) -> AsyncIterator[None]:
            yield
            events.append("lifespan closed")

        async def slow_list_tools(ctx, params):
            handler_started.set()
            await release_handler.wait()
            events.append("handler done")
            return mcp_types.ListToolsResult(tools=[])

        grpc_server = grpc.aio.server()
        grpc_server.add_insecure_port(self.address)
        await grpc_server.start()
        app = McpGrpcServer(Server("test-server", lifespan=lifespan, on_list_tools=slow_list_tools), server=grpc_server)
        await app.start()

        async def call_during_stop_then_release() -> None:
            # This task first runs when `stop()` waits, which is after it started to refuse requests.
            async with grpc_client_session(self.address) as session:
                with self.assertRaises(MCPError) as cm:
                    await session.list_tools()
            self.assertIn("Server not ready", cm.exception.message)
            release_handler.set()

        try:
            async with grpc_client_session(self.address) as session, anyio.create_task_group() as tg:
                tg.start_soon(session.list_tools)
                await handler_started.wait()
                tg.start_soon(call_during_stop_then_release)
                await app.stop(grace=5)
        finally:
            await grpc_server.stop(grace=None)

        self.assertEqual(events, ["handler done", "lifespan closed"])

    async def test_interceptors_see_each_rpc(self):
        seen_methods: list[str] = []

        class RecordingInterceptor(grpc.aio.ServerInterceptor):
            async def intercept_service(self, continuation, handler_call_details):
                seen_methods.append(handler_call_details.method)
                return await continuation(handler_call_details)

        server = Server("test-server", on_list_tools=_list_no_tools)
        async with McpGrpcServer(server, address=self.address, interceptors=[RecordingInterceptor()]):
            async with grpc_client_session(self.address) as session:
                await session.list_tools()

        self.assertEqual(seen_methods, ["/model_context_protocol.Mcp/ListTools"])


if __name__ == "__main__":
    absltest.main()
