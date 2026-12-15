"""Tests for the MCP method table."""

from absl.testing import absltest
from mcp_grpc_transport_proto import mcp_messages_pb2, mcp_pb2

from mcp_grpc_transport import methods
from mcp_grpc_transport.server import McpServicer


class MethodTableTest(absltest.TestCase):

    def test_table_binds_every_rpc_of_the_service_and_the_servicer_implements_it(self):
        """A typo in a binding, an unbound RPC, or a missing servicer method fails here and not at call time."""
        service = mcp_pb2.DESCRIPTOR.services_by_name["Mcp"]
        service_rpcs = {rpc.name for rpc in service.methods}

        self.assertEqual({binding.rpc for binding in methods.BINDINGS}, service_rpcs)
        for rpc in service_rpcs:
            with self.subTest(rpc=rpc):
                self.assertIn(rpc, vars(McpServicer))

    def test_request_envelope_round_trip_for_every_method(self):
        """`_meta` and `requestState` belong to every request, so every binding must carry them."""
        minimal_params = {
            "tools/list": {},
            "tools/call": {"name": "t"},
            "resources/list": {},
            "resources/templates/list": {},
            "resources/read": {"uri": "file:///a"},
            "prompts/list": {},
            "prompts/get": {"name": "p"},
            "completion/complete": {"ref": {"type": "ref/prompt", "name": "p"}, "argument": {"name": "a", "value": ""}},
        }
        envelope = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}, "requestState": "opaque"}
        for binding in methods.BINDINGS:
            with self.subTest(method=binding.method):
                params = {**minimal_params[binding.method], **envelope}
                self.assertEqual(binding.request_to_params(binding.params_to_request(params)), params)

    def test_input_required_result_has_only_envelope_keys(self):
        """No method-specific defaults (`content`, `tools`) and no cache hints join an interim result."""
        result = {"resultType": "input_required", "requestState": "opaque"}
        for binding in methods.BINDINGS:
            with self.subTest(method=binding.method):
                self.assertEqual(binding.response_to_result(binding.result_to_response(result)), result)

    def test_result_envelope_round_trip_for_every_method(self):
        """Every result carries `_meta` and `resultType`; the cacheable results also carry the cache hints."""
        cache_hints = {"ttlMs": 60000, "cacheScope": "public"}
        minimal_results = {
            "tools/list": {"tools": [], **cache_hints},
            "tools/call": {"isError": False, "content": []},
            "resources/list": {"resources": [], **cache_hints},
            "resources/templates/list": {"resourceTemplates": [], **cache_hints},
            "resources/read": {"contents": [], **cache_hints},
            "prompts/list": {"prompts": [], **cache_hints},
            "prompts/get": {"messages": []},
            "completion/complete": {"completion": {"values": []}},
        }
        envelope = {
            "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "s", "version": "1"}},
            "resultType": "complete",
        }
        for binding in methods.BINDINGS:
            with self.subTest(method=binding.method):
                result = {**minimal_results[binding.method], **envelope}
                self.assertEqual(binding.response_to_result(binding.result_to_response(result)), result)

    def test_response_without_ttl_reads_as_do_not_cache(self):
        result = methods.LIST_TOOLS.response_to_result(mcp_messages_pb2.ListToolsResponse())
        self.assertEqual(result, {"tools": [], "ttlMs": 0, "cacheScope": "private"})

    def test_result_type_outside_the_proto_enum_raises(self):
        with self.assertRaisesRegex(ValueError, "Unsupported result type"):
            methods.LIST_TOOLS.result_to_response({"tools": [], "resultType": "vendor.example/custom"})


if __name__ == "__main__":
    absltest.main()
