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

if __name__ == "__main__":
    absltest.main()
