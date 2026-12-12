"""Tests for the MCP method table."""

from absl.testing import absltest
from mcp_grpc_transport_proto import mcp_pb2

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

    def test_result_envelope_round_trip_for_every_method(self):
        """`_meta` and `resultType` belong to every result, so every binding must carry them."""
        minimal_results = {
            "tools/list": {"tools": []},
            "tools/call": {"isError": False, "content": []},
            "resources/list": {"resources": []},
            "resources/templates/list": {"resourceTemplates": []},
            "resources/read": {"contents": []},
            "prompts/list": {"prompts": []},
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

    def test_result_type_outside_the_proto_enum_raises(self):
        with self.assertRaisesRegex(ValueError, "Unsupported result type"):
            methods.LIST_TOOLS.result_to_response({"tools": [], "resultType": "vendor.example/custom"})


if __name__ == "__main__":
    absltest.main()
