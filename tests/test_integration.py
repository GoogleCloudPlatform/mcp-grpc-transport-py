"""Loopback integration tests using McpGrpcServer and grpc_client_session."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest import IsolatedAsyncioTestCase

from absl.testing import absltest
import grpc
from mcp.client.session import ClientSession
from mcp.server.lowlevel.server import Server
from mcp.shared.exceptions import MCPError
import mcp.types as mcp_types
from mcp_types.version import LATEST_MODERN_VERSION, MODERN_PROTOCOL_VERSIONS

from mcp_grpc_transport import GRPCClientDispatcher, GrpcTransportContext, McpGrpcServer, grpc_client_session
from tests.helpers import find_free_port


@asynccontextmanager
async def run_server(server: Server, address: str) -> AsyncIterator[str]:
    async with McpGrpcServer(server, address=address):
        yield address


class IntegrationTest(absltest.TestCase, IsolatedAsyncioTestCase):
    """Async integration tests.

    Inherits from `absltest.TestCase` (for `assertLen` and friends) AND
    `IsolatedAsyncioTestCase` (for `async def test_*` support — absl doesn't
    ship an async-aware TestCase).
    """


    def setUp(self) -> None:
        self.address = f"localhost:{find_free_port()}"

    @staticmethod
    async def _list_no_tools(ctx, params):
        return mcp_types.ListToolsResult(tools=[])

    async def test_tools_round_trip(self):
        async def list_tools(ctx, params):
            return mcp_types.ListToolsResult(
                tools=[
                    mcp_types.Tool(
                        name="add",
                        description="add numbers",
                        input_schema={
                            "type": "object",
                            "properties": {
                                "a": {"type": "integer"},
                                "b": {"type": "integer"},
                            },
                            "required": ["a", "b"],
                        },
                    )
                ]
            )

        async def call_tool(ctx, params):
            if params.name == "add":
                a = int(params.arguments.get("a", 0))
                b = int(params.arguments.get("b", 0))
                return mcp_types.CallToolResult(
                    content=[mcp_types.TextContent(type="text", text=str(a + b))]
                )
            raise ValueError(f"Unknown tool: {params.name}")

        server = Server("test-server", on_list_tools=list_tools, on_call_tool=call_tool)

        async with run_server(server, self.address):
            async with grpc_client_session(self.address) as session:
                tools = await session.list_tools()
                self.assertLen(tools.tools, 1)
                self.assertEqual(tools.tools[0].name, "add")

                res = await session.call_tool("add", {"a": 2, "b": 3})
                self.assertFalse(res.is_error)
                self.assertLen(res.content, 1)
                self.assertEqual(res.content[0].text, "5")

    async def test_resources_round_trip(self):
        async def list_resources(ctx, params):
            return mcp_types.ListResourcesResult(
                resources=[
                    mcp_types.Resource(uri="test://data", name="data", mime_type="text/plain"),
                ]
            )

        async def read_resource(ctx, params):
            if str(params.uri) == "test://data":
                return mcp_types.ReadResourceResult(
                    contents=[
                        mcp_types.TextResourceContents(
                            uri=params.uri, mime_type="text/plain", text="resource contents",
                        ),
                    ]
                )
            raise ValueError(f"Resource not found: {params.uri}")

        server = Server(
            "test-server", on_list_resources=list_resources, on_read_resource=read_resource
        )

        async with run_server(server, self.address):
            async with grpc_client_session(self.address) as session:
                resources = await session.list_resources()
                self.assertLen(resources.resources, 1)
                self.assertEqual(resources.resources[0].name, "data")

                res = await session.read_resource("test://data")
                self.assertLen(res.contents, 1)
                self.assertEqual(res.contents[0].text, "resource contents")

    async def test_resource_templates(self):
        async def list_resource_templates(ctx, params):
            return mcp_types.ListResourceTemplatesResult(
                resource_templates=[
                    mcp_types.ResourceTemplate(
                        uri_template="test://template/{name}",
                        name="template",
                        mime_type="text/plain",
                    ),
                ]
            )

        server = Server("test-server", on_list_resource_templates=list_resource_templates)

        async with run_server(server, self.address):
            async with grpc_client_session(self.address) as session:
                templates = await session.list_resource_templates()
                self.assertLen(templates.resource_templates, 1)
                self.assertEqual(templates.resource_templates[0].name, "template")

    async def test_prompts_round_trip(self):
        async def list_prompts(ctx, params):
            return mcp_types.ListPromptsResult(
                prompts=[
                    mcp_types.Prompt(
                        name="greet",
                        arguments=[mcp_types.PromptArgument(name="who", required=True)],
                    )
                ]
            )

        async def get_prompt(ctx, params):
            return mcp_types.GetPromptResult(
                description="A greeting",
                messages=[
                    mcp_types.PromptMessage(
                        role="user",
                        content=mcp_types.TextContent(type="text", text=f"Hello {params.arguments['who']}"),
                    )
                ],
            )

        server = Server("test-server", on_list_prompts=list_prompts, on_get_prompt=get_prompt)

        async with run_server(server, self.address):
            async with grpc_client_session(self.address) as session:
                prompts = await session.list_prompts()
                self.assertLen(prompts.prompts, 1)
                self.assertEqual(prompts.prompts[0].name, "greet")
                self.assertTrue(prompts.prompts[0].arguments[0].required)

                prompt = await session.get_prompt("greet", {"who": "gRPC"})
                self.assertEqual(prompt.description, "A greeting")
                self.assertEqual(prompt.messages[0].role, "user")
                self.assertEqual(prompt.messages[0].content.text, "Hello gRPC")

    async def test_completion_round_trip(self):
        async def complete(ctx, params):
            self.assertEqual(params.ref.name, "greet")
            candidates = ["gRPC", "gateway", "HTTP"]
            values = [c for c in candidates if c.startswith(params.argument.value)]
            return mcp_types.CompleteResult(completion=mcp_types.Completion(values=values, total=len(values)))

        server = Server("test-server", on_completion=complete)

        async with run_server(server, self.address):
            async with grpc_client_session(self.address) as session:
                result = await session.complete(
                    mcp_types.PromptReference(type="ref/prompt", name="greet"),
                    {"name": "who", "value": "g"},
                )
                self.assertEqual(result.completion.values, ["gRPC", "gateway"])
                self.assertEqual(result.completion.total, 2)

    async def test_session_uses_the_modern_protocol_without_a_handshake(self):
        """Requests carry the protocol version and the client identity; results carry the server identity."""
        seen: dict[str, object] = {}

        async def list_tools(ctx, params):
            seen["protocol_version"] = ctx.protocol_version
            seen["client_info"] = (ctx.meta or {}).get(mcp_types.CLIENT_INFO_META_KEY)
            return mcp_types.ListToolsResult(tools=[])

        server = Server("identity-server", version="1.2.3", on_list_tools=list_tools)
        client_info = mcp_types.Implementation(name="identity-client", version="4.5.6")

        async with run_server(server, self.address):
            async with grpc_client_session(self.address, client_info=client_info) as session:
                self.assertEqual(session.protocol_version, LATEST_MODERN_VERSION)
                tools = await session.list_tools()

        self.assertEqual(seen["protocol_version"], LATEST_MODERN_VERSION)
        self.assertEqual(seen["client_info"], {"name": "identity-client", "version": "4.5.6"})
        self.assertEqual(tools.result_type, "complete")
        self.assertEqual(
            tools.meta[mcp_types.SERVER_INFO_META_KEY],
            {"name": "identity-server", "version": "1.2.3"},
        )

    async def test_request_without_the_protocol_envelope_is_rejected(self):
        """A session that did not select the modern protocol sends no envelope in `_meta`."""
        server = Server("test-server", on_list_tools=self._list_no_tools)

        async with run_server(server, self.address):
            async with ClientSession(dispatcher=GRPCClientDispatcher(self.address)) as session:
                with self.assertRaises(MCPError) as cm:
                    await session.list_tools()

        self.assertEqual(cm.exception.code, mcp_types.INVALID_PARAMS)
        self.assertIn(mcp_types.PROTOCOL_VERSION_META_KEY, cm.exception.message)

    async def test_unsupported_protocol_version_names_the_supported_versions(self):
        server = Server("test-server", on_list_tools=self._list_no_tools)
        envelope = {
            mcp_types.PROTOCOL_VERSION_META_KEY: "1900-01-01",
            mcp_types.CLIENT_CAPABILITIES_META_KEY: {},
        }

        async with run_server(server, self.address):
            dispatcher = GRPCClientDispatcher(self.address)
            try:
                with self.assertRaises(MCPError) as cm:
                    await dispatcher.send_raw_request("tools/list", {"_meta": envelope})
            finally:
                await dispatcher.close()

        self.assertEqual(cm.exception.code, mcp_types.UNSUPPORTED_PROTOCOL_VERSION)
        self.assertEqual(cm.exception.data, {"supported": list(MODERN_PROTOCOL_VERSIONS), "requested": "1900-01-01"})

    async def test_input_required_result_and_retry_with_request_state(self):
        """Multi round-trip: the server asks for a retry, and the retry carries the server's state back."""

        async def call_tool(ctx, params):
            if params.request_state is None:
                return mcp_types.InputRequiredResult(request_state="step-1")
            return mcp_types.CallToolResult(
                content=[mcp_types.TextContent(type="text", text=f"resumed from {params.request_state}")]
            )

        server = Server("test-server", on_list_tools=self._list_no_tools, on_call_tool=call_tool)

        async with run_server(server, self.address):
            async with grpc_client_session(self.address) as session:
                interim = await session.call_tool("wizard", {}, allow_input_required=True)
                self.assertIsInstance(interim, mcp_types.InputRequiredResult)
                self.assertEqual(interim.request_state, "step-1")

                final = await session.call_tool("wizard", {}, request_state=interim.request_state)
                self.assertEqual(final.content[0].text, "resumed from step-1")

    async def test_handler_reads_the_grpc_request_context(self):
        """Client metadata and the SDK routing headers reach the handler in `ctx.request`."""
        seen: dict[str, object] = {}

        async def list_tools(ctx, params):
            seen["request"] = ctx.request
            return mcp_types.ListToolsResult(tools=[])

        server = Server("test-server", on_list_tools=list_tools)
        metadata = (("x-tenant", "acme"), ("x-tenant", "beta"), ("x-trace-bin", b"\x00\x01"))

        async with run_server(server, self.address):
            async with grpc_client_session(self.address, metadata=metadata) as session:
                await session.list_tools()

        request = seen["request"]
        self.assertIsInstance(request, GrpcTransportContext)
        self.assertEqual(request.headers["x-tenant"], "acme, beta")
        self.assertNotIn("x-trace-bin", request.headers)
        self.assertIn(("x-trace-bin", b"\x00\x01"), request.metadata)
        self.assertEqual(request.headers["mcp-method"], "tools/list")
        self.assertEqual(request.headers["mcp-protocol-version"], LATEST_MODERN_VERSION)
        self.assertStartsWith(request.peer, "ipv")

    async def test_trace_context_travels_in_meta_and_in_metadata(self):
        from_metadata = "00-11111111111111111111111111111111-2222222222222222-01"
        from_meta = "00-33333333333333333333333333333333-4444444444444444-01"
        seen: list[tuple[object, object]] = []

        async def list_tools(ctx, params):
            seen.append((ctx.meta.get("traceparent"), ctx.request.headers.get("traceparent")))
            return mcp_types.ListToolsResult(tools=[])

        server = Server("test-server", on_list_tools=list_tools)

        async with run_server(server, self.address):
            # A tracing interceptor sets gRPC metadata only: the server copies it to `_meta`.
            async with grpc_client_session(self.address, metadata=(("traceparent", from_metadata),)) as session:
                await session.list_tools()
            # An MCP caller sets `_meta` only: the client copies it to gRPC metadata.
            async with grpc_client_session(self.address) as session:
                await session.list_tools(params=mcp_types.PaginatedRequestParams(_meta={"traceparent": from_meta}))

        self.assertEqual(seen, [(from_metadata, from_metadata), (from_meta, from_meta)])

    async def test_tool_elicits_input_and_the_retry_completes(self):
        """Multi round-trip with an input: the server asks a question and the retry carries the answer."""
        question = mcp_types.ElicitRequest(
            params=mcp_types.ElicitRequestFormParams(
                message="Who should I greet?",
                requested_schema={"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
            )
        )

        async def call_tool(ctx, params):
            if not params.input_responses:
                return mcp_types.InputRequiredResult(input_requests={"who": question})
            answer = params.input_responses["who"]
            return mcp_types.CallToolResult(
                content=[mcp_types.TextContent(type="text", text=f"Hello {answer.content['name']}")]
            )

        server = Server("test-server", on_list_tools=self._list_no_tools, on_call_tool=call_tool)

        async with run_server(server, self.address):
            async with grpc_client_session(self.address) as session:
                interim = await session.call_tool("greet", {}, allow_input_required=True)
                self.assertIsInstance(interim, mcp_types.InputRequiredResult)
                self.assertEqual(interim.input_requests["who"].params.message, "Who should I greet?")

                answer = mcp_types.ElicitResult(action="accept", content={"name": "Ada"})
                final = await session.call_tool("greet", {}, input_responses={"who": answer})
                self.assertEqual(final.content[0].text, "Hello Ada")

    async def test_error_propagation_preserves_mcp_code(self):
        async def list_tools(ctx, params):
            return mcp_types.ListToolsResult(
                tools=[mcp_types.Tool(name="fail", input_schema={"type": "object"})]
            )

        async def call_tool(ctx, params):
            if params.name == "fail":
                raise MCPError(code=mcp_types.INVALID_PARAMS, message="planned failure")
            raise ValueError("unknown tool")

        server = Server("test-server", on_list_tools=list_tools, on_call_tool=call_tool)

        async with run_server(server, self.address):
            async with grpc_client_session(self.address) as session:
                with self.assertRaises(MCPError) as cm:
                    await session.call_tool("fail", {})

                # Original MCP code (INVALID_PARAMS) is preserved via trailing metadata,
                # not lossily reconstructed from gRPC's INVALID_ARGUMENT.
                self.assertEqual(cm.exception.error.code, mcp_types.INVALID_PARAMS)
                self.assertIn("planned failure", cm.exception.message)

    async def test_mcp_server_high_level_decorator_api(self):
        """End-to-end with the high-level MCPServer (decorator API).

        Exercises the isinstance-based `_lowlevel_server` extraction path.
        """
        from mcp.server.mcpserver import MCPServer

        mcp = MCPServer("hl-test-server")

        @mcp.tool()
        async def echo(text: str) -> str:
            return text

        async with McpGrpcServer(mcp, address=self.address):
            async with grpc_client_session(self.address) as session:
                tools = await session.list_tools()
                self.assertTrue(any(t.name == "echo" for t in tools.tools))

                res = await session.call_tool("echo", {"text": "hi"})
                self.assertEqual(res.content[0].text, "hi")

    async def test_stale_handlers_cleared(self):
        grpc_server = grpc.aio.server()

        async def list_tools(ctx, params):
            return mcp_types.ListToolsResult(tools=[])

        server = Server("test-server", on_list_tools=list_tools)
        app = McpGrpcServer(server, server=grpc_server)

        grpc_server.add_insecure_port(self.address)
        await grpc_server.start()

        try:
            # 1. Runner active: handlers are registered on the servicer.
            async with app:
                async with grpc_client_session(self.address) as session:
                    tools = await session.list_tools()
                    self.assertLen(tools.tools, 0)

            # 2. Exited McpGrpcServer context: GRPCServerDispatcher.run's finally
            # block clears the servicer handlers, but the gRPC server is still running.
            async with grpc_client_session(self.address) as session2:
                # This call should be rejected by the servicer with UNAVAILABLE.
                with self.assertRaises(MCPError) as cm:
                    await session2.list_tools()
                self.assertEqual(cm.exception.error.code, mcp_types.INTERNAL_ERROR)
                self.assertIn("Server not ready", cm.exception.message)
        finally:
            await grpc_server.stop(grace=None)


if __name__ == "__main__":
    absltest.main()
