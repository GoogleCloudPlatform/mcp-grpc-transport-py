"""Tests for the MCP method table."""

from absl.testing import absltest
from mcp_grpc_transport_proto import mcp_pb2

from mcp_grpc_transport import methods
from mcp_grpc_transport.server import McpServicer


class MethodTableTest(absltest.TestCase):

    def test_each_binding_names_an_rpc_that_the_servicer_implements(self):
        """A typo in a binding, or a missing servicer method, fails here and not at call time."""
        service = mcp_pb2.DESCRIPTOR.services_by_name["Mcp"]
        service_rpcs = {rpc.name for rpc in service.methods}

        for binding in methods.BINDINGS:
            with self.subTest(method=binding.method):
                self.assertIn(binding.rpc, service_rpcs)
                self.assertIn(binding.rpc, vars(McpServicer))


if __name__ == "__main__":
    absltest.main()
