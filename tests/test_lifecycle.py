"""Tests for the lifecycle of McpGrpcServer."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest import IsolatedAsyncioTestCase

from absl.testing import absltest
import anyio
import grpc
from grpc_health.v1 import health_pb2, health_pb2_grpc
from grpc_reflection.v1alpha import reflection_pb2, reflection_pb2_grpc
from mcp.server.lowlevel.server import Server
from mcp.shared.exceptions import MCPError
import mcp.types as mcp_types

from mcp_grpc_transport import McpGrpcServer, grpc_client_session
from mcp_grpc_transport.server import MCP_SERVICE_NAME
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


    async def test_health_service_reports_the_mcp_service_as_serving(self):
        server = Server("test-server", on_list_tools=_list_no_tools)
        async with McpGrpcServer(server, address=self.address, enable_health=True):
            async with grpc.aio.insecure_channel(self.address) as channel:
                response = await health_pb2_grpc.HealthStub(channel).Check(
                    health_pb2.HealthCheckRequest(service=MCP_SERVICE_NAME)
                )

        self.assertEqual(response.status, health_pb2.HealthCheckResponse.SERVING)

    async def test_reflection_lists_the_mcp_service(self):
        server = Server("test-server", on_list_tools=_list_no_tools)
        async with McpGrpcServer(server, address=self.address, enable_reflection=True):
            async with grpc.aio.insecure_channel(self.address) as channel:
                call = reflection_pb2_grpc.ServerReflectionStub(channel).ServerReflectionInfo(
                    iter([reflection_pb2.ServerReflectionRequest(list_services="")])
                )
                response = await call.read()
                call.cancel()

        services = [service.name for service in response.list_services_response.service]
        self.assertIn(MCP_SERVICE_NAME, services)


if __name__ == "__main__":
    absltest.main()
