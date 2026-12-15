"""Golden tests: fixed MCP dicts against fixed Protobuf messages in text format.

The files in `tests/golden/` are the wire contract of the gRPC binding. If a
change to the converters makes this test fail, the change breaks other
implementations of the binding. Update a golden file only for an intended
change of the contract.
"""

from pathlib import Path
from typing import Any

from absl.testing import absltest
from google.protobuf import text_format
from mcp_grpc_transport_proto import mcp_messages_pb2

from mcp_grpc_transport import methods

GOLDEN_DIR = Path(__file__).parent / "golden"

ENVELOPE_META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}},
}

CALL_TOOL_PARAMS = {
    "name": "book_table",
    "arguments": {"guests": 4, "tags": ["window", "quiet"]},
    "_meta": ENVELOPE_META,
    "requestState": "state-1",
    "inputResponses": {"confirm": {"action": "accept", "content": {"confirmed": True}}},
}

CALL_TOOL_RESULT = {
    "isError": False,
    "content": [
        {"type": "text", "text": "Table booked"},
        # "aGVsbG8=" is the base64 text of b"hello". The bytes field holds this text, not b"hello".
        {"type": "image", "data": "aGVsbG8=", "mimeType": "image/png"},
    ],
    "structuredContent": {"table": 12},
    "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "restaurant", "version": "1.0.0"}},
    "resultType": "complete",
}

LIST_TOOLS_RESULT = {
    "tools": [
        {
            "name": "book_table",
            "title": "Book a table",
            "description": "Books a table",
            "inputSchema": {"type": "object", "properties": {"guests": {"type": "integer"}}, "required": ["guests"]},
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": True,
                "idempotentHint": False,
                "openWorldHint": True,
            },
            "icons": [{"src": "https://example.com/icon.png", "mimeType": "image/png", "theme": "dark"}],
        }
    ],
    "ttlMs": 1500,
    "cacheScope": "public",
    "resultType": "complete",
}

INPUT_REQUIRED_RESULT = {
    "resultType": "input_required",
    "requestState": "state-1",
    "inputRequests": {
        "confirm": {
            "method": "elicitation/create",
            "params": {
                "mode": "form",
                "message": "Confirm the booking",
                "requestedSchema": {
                    "type": "object",
                    "properties": {
                        "confirmed": {"type": "boolean", "title": "Confirm"},
                        "guests": {"type": "integer", "minimum": 1, "maximum": 12},
                    },
                    "required": ["confirmed"],
                },
            },
        }
    },
}

_CALL_TOOL = methods.CALL_TOOL
_LIST_TOOLS = methods.LIST_TOOLS

# Golden file -> (MCP dict, message type, dict-to-message converter, message-to-dict converter).
CASES: dict[str, tuple[dict[str, Any], Any, Any, Any]] = {
    "call_tool_request.textproto": (
        CALL_TOOL_PARAMS,
        mcp_messages_pb2.CallToolRequest,
        _CALL_TOOL.params_to_request,
        _CALL_TOOL.request_to_params,
    ),
    "call_tool_response.textproto": (
        CALL_TOOL_RESULT,
        mcp_messages_pb2.CallToolResponse,
        _CALL_TOOL.result_to_response,
        _CALL_TOOL.response_to_result,
    ),
    "list_tools_response.textproto": (
        LIST_TOOLS_RESULT,
        mcp_messages_pb2.ListToolsResponse,
        _LIST_TOOLS.result_to_response,
        _LIST_TOOLS.response_to_result,
    ),
    "input_required_response.textproto": (
        INPUT_REQUIRED_RESULT,
        mcp_messages_pb2.CallToolResponse,
        _CALL_TOOL.result_to_response,
        _CALL_TOOL.response_to_result,
    ),
}


class GoldenTest(absltest.TestCase):

    def test_converters_match_the_golden_messages_in_both_directions(self):
        for file_name, (mcp_dict, message_type, to_message, to_dict) in CASES.items():
            with self.subTest(file=file_name):
                golden = text_format.Parse((GOLDEN_DIR / file_name).read_text(), message_type())

                actual = to_message(mcp_dict)
                self.assertEqual(actual, golden, f"actual message:\n{text_format.MessageToString(actual)}")
                self.assertEqual(to_dict(golden), mcp_dict)


if __name__ == "__main__":
    absltest.main()
