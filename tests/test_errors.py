"""Unit tests for error mappings."""

from absl.testing import absltest
import grpc
from mcp.shared.exceptions import MCPError
import mcp.types as mcp_types
from pydantic import TypeAdapter, ValidationError

from mcp_grpc_transport import errors
from tests.helpers import make_fake_aio_rpc_error


class McpErrorToGrpcStatusTest(absltest.TestCase):

    def test_status_and_metadata_for_each_mapped_code(self):
        expected = {
            mcp_types.PARSE_ERROR: grpc.StatusCode.INVALID_ARGUMENT,
            mcp_types.INVALID_REQUEST: grpc.StatusCode.INVALID_ARGUMENT,
            mcp_types.INVALID_PARAMS: grpc.StatusCode.INVALID_ARGUMENT,
            mcp_types.METHOD_NOT_FOUND: grpc.StatusCode.UNIMPLEMENTED,
            mcp_types.INTERNAL_ERROR: grpc.StatusCode.INTERNAL,
            mcp_types.HEADER_MISMATCH: grpc.StatusCode.INVALID_ARGUMENT,
            mcp_types.MISSING_REQUIRED_CLIENT_CAPABILITY: grpc.StatusCode.FAILED_PRECONDITION,
            mcp_types.UNSUPPORTED_PROTOCOL_VERSION: grpc.StatusCode.UNIMPLEMENTED,
            mcp_types.REQUEST_TIMEOUT: grpc.StatusCode.DEADLINE_EXCEEDED,
            mcp_types.CONNECTION_CLOSED: grpc.StatusCode.UNAVAILABLE,
        }
        for code, expected_status in expected.items():
            with self.subTest(code=code):
                status, msg, metadata = errors.mcp_error_to_grpc_status(MCPError(code=code, message="text"))
                self.assertEqual(status, expected_status)
                self.assertEqual(msg, "text")
                self.assertEqual(metadata, ((errors.MCP_CODE_METADATA_KEY, str(code)),))

    def test_unknown_code_falls_back_to_internal_but_preserves_in_metadata(self):
        err = MCPError(code=-12345, message="custom")
        status, _, metadata = errors.mcp_error_to_grpc_status(err)
        self.assertEqual(status, grpc.StatusCode.INTERNAL)
        self.assertEqual(metadata, ((errors.MCP_CODE_METADATA_KEY, "-12345"),))

    def test_data_above_the_metadata_limit_is_not_sent(self):
        err = MCPError(code=mcp_types.INVALID_PARAMS, message="big", data="x" * errors.MAX_ERROR_DATA_BYTES)
        with self.assertLogs("mcp_grpc_transport.errors", "WARNING"):
            _, _, metadata = errors.mcp_error_to_grpc_status(err)
        self.assertEqual(metadata, ((errors.MCP_CODE_METADATA_KEY, str(mcp_types.INVALID_PARAMS)),))


class GrpcErrorToMcpErrorTest(absltest.TestCase):

    def test_mcp_code_in_metadata_gives_the_server_error_unchanged(self):
        # Trailing metadata wins over the status-code fallback: even though
        # INVALID_ARGUMENT defaults to INVALID_PARAMS, the metadata override
        # restores the exact original code (PARSE_ERROR). The message is the
        # server's message, so it gets no prefix.
        rpc_err = make_fake_aio_rpc_error(
            grpc.StatusCode.INVALID_ARGUMENT,
            "Anything",
            mcp_code=mcp_types.PARSE_ERROR,
        )
        mcp_err = errors.grpc_error_to_mcp_error(rpc_err, "Prefix")
        self.assertEqual(mcp_err.code, mcp_types.PARSE_ERROR)
        self.assertEqual(mcp_err.message, "Anything")

    def test_transport_failure_gets_the_prefix(self):
        rpc_err = make_fake_aio_rpc_error(grpc.StatusCode.UNAVAILABLE, "connection refused")
        mcp_err = errors.grpc_error_to_mcp_error(rpc_err, "Error during ListTools")
        self.assertEqual(mcp_err.message, "Error during ListTools: connection refused")

    def test_malformed_data_metadata_gives_the_error_without_data(self):
        rpc_err = make_fake_aio_rpc_error(
            grpc.StatusCode.INVALID_ARGUMENT, "bad", mcp_code=mcp_types.INVALID_PARAMS, mcp_data=b"{not json",
        )
        mcp_err = errors.grpc_error_to_mcp_error(rpc_err)
        self.assertEqual(mcp_err.code, mcp_types.INVALID_PARAMS)
        self.assertIsNone(mcp_err.data)

    def test_falls_back_to_status_map_without_metadata(self):
        rpc_err = make_fake_aio_rpc_error(grpc.StatusCode.UNIMPLEMENTED, "Not implemented")
        mcp_err = errors.grpc_error_to_mcp_error(rpc_err)
        self.assertEqual(mcp_err.code, mcp_types.METHOD_NOT_FOUND)
        self.assertEqual(mcp_err.message, "Not implemented")

        rpc_err = make_fake_aio_rpc_error(grpc.StatusCode.INTERNAL, "Crash")
        self.assertEqual(errors.grpc_error_to_mcp_error(rpc_err).code, mcp_types.INTERNAL_ERROR)

        rpc_err = make_fake_aio_rpc_error(grpc.StatusCode.DEADLINE_EXCEEDED, "Timeout")
        self.assertEqual(errors.grpc_error_to_mcp_error(rpc_err).code, mcp_types.REQUEST_TIMEOUT)

    def test_ignores_invalid_metadata(self):
        rpc_err = make_fake_aio_rpc_error(grpc.StatusCode.INVALID_ARGUMENT, "bad")
        # Inject malformed metadata directly.
        rpc_err._trailing = ((errors.MCP_CODE_METADATA_KEY, "not-an-int"),)
        mcp_err = errors.grpc_error_to_mcp_error(rpc_err)
        # Falls back to the status-code map (INVALID_ARGUMENT -> INVALID_PARAMS).
        self.assertEqual(mcp_err.code, mcp_types.INVALID_PARAMS)


class ExceptionToMcpErrorTest(absltest.TestCase):

    def test_mcp_error_passes_through_unchanged(self):
        err = MCPError(code=mcp_types.PARSE_ERROR, message="test")
        self.assertIs(errors.exception_to_mcp_error(err), err)

    def test_validation_error_becomes_invalid_params_without_pydantic_text(self):
        with self.assertRaises(ValidationError) as cm:
            TypeAdapter(int).validate_python("not-a-number")

        mcp_err = errors.exception_to_mcp_error(cm.exception)

        self.assertEqual(mcp_err.code, mcp_types.INVALID_PARAMS)
        self.assertNotIn("not-a-number", mcp_err.message)

if __name__ == "__main__":
    absltest.main()
