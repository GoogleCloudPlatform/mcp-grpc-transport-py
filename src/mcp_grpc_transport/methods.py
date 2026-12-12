"""Table of the MCP methods that the `Mcp` gRPC service carries.

Each `MethodBinding` connects one MCP method name to one RPC and to the four
converters for its request and its result. The client dispatcher and the
servicer both read this table. To add an RPC, add its converters to
`convert.py`, one binding here, and one method on `McpServicer`.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from google.protobuf.message import Message

from mcp_grpc_transport import convert

RequestT = TypeVar("RequestT", bound=Message)
ResponseT = TypeVar("ResponseT", bound=Message)


def _no_context(params: dict[str, Any]) -> str:
    return ""


@dataclass(frozen=True)
class MethodBinding(Generic[RequestT, ResponseT]):
    """One MCP method and the RPC that carries it."""

    method: str
    """MCP method name, for example `tools/list`."""

    rpc: str
    """RPC name on the `Mcp` service, for example `ListTools`."""

    params_to_request: Callable[[dict[str, Any]], RequestT]
    """Client side: MCP params dict to request message."""

    request_to_params: Callable[[RequestT], dict[str, Any]]
    """Server side: request message to MCP params dict."""

    result_body_to_response: Callable[[dict[str, Any]], ResponseT]
    """Server side: the method-specific keys of an MCP result dict to response message."""

    response_to_result_body: Callable[[ResponseT], dict[str, Any]]
    """Client side: response message to the method-specific keys of an MCP result dict."""

    error_context: Callable[[dict[str, Any]], str] = _no_context
    """Client side: text that identifies the target of a failed call."""

    def result_to_response(self, result: dict[str, Any]) -> ResponseT:
        """Server side: MCP result dict to response message, with the result envelope."""
        response = self.result_body_to_response(result)
        convert.set_result_envelope(response, result)
        return response

    def response_to_result(self, response: ResponseT) -> dict[str, Any]:
        """Client side: response message to MCP result dict, with the result envelope."""
        result = self.response_to_result_body(response)
        convert.read_result_envelope(response, result)
        return result


LIST_TOOLS = MethodBinding(
    method="tools/list",
    rpc="ListTools",
    params_to_request=convert.list_tools_params_dict_to_proto,
    request_to_params=convert.meta_only_request_proto_to_params_dict,
    result_body_to_response=convert.list_tools_result_dict_to_proto,
    response_to_result_body=convert.list_tools_result_proto_to_dict,
)

CALL_TOOL = MethodBinding(
    method="tools/call",
    rpc="CallTool",
    params_to_request=convert.call_tool_params_dict_to_proto,
    request_to_params=convert.call_tool_request_proto_to_params_dict,
    result_body_to_response=convert.call_tool_result_dict_to_proto,
    response_to_result_body=convert.call_tool_result_proto_to_dict,
    error_context=lambda params: f" for tool {params.get('name', '<unknown>')}",
)

LIST_RESOURCES = MethodBinding(
    method="resources/list",
    rpc="ListResources",
    params_to_request=convert.list_resources_params_dict_to_proto,
    request_to_params=convert.meta_only_request_proto_to_params_dict,
    result_body_to_response=convert.list_resources_result_dict_to_proto,
    response_to_result_body=convert.list_resources_result_proto_to_dict,
)

LIST_RESOURCE_TEMPLATES = MethodBinding(
    method="resources/templates/list",
    rpc="ListResourceTemplates",
    params_to_request=convert.list_resource_templates_params_dict_to_proto,
    request_to_params=convert.meta_only_request_proto_to_params_dict,
    result_body_to_response=convert.list_resource_templates_result_dict_to_proto,
    response_to_result_body=convert.list_resource_templates_result_proto_to_dict,
)

READ_RESOURCE = MethodBinding(
    method="resources/read",
    rpc="ReadResource",
    params_to_request=convert.read_resource_params_dict_to_proto,
    request_to_params=convert.read_resource_request_proto_to_params_dict,
    result_body_to_response=convert.read_resource_result_dict_to_proto,
    response_to_result_body=convert.read_resource_result_proto_to_dict,
    error_context=lambda params: f" for {params.get('uri', '<unknown>')}",
)

LIST_PROMPTS = MethodBinding(
    method="prompts/list",
    rpc="ListPrompts",
    params_to_request=convert.list_prompts_params_dict_to_proto,
    request_to_params=convert.meta_only_request_proto_to_params_dict,
    result_body_to_response=convert.list_prompts_result_dict_to_proto,
    response_to_result_body=convert.list_prompts_result_proto_to_dict,
)

GET_PROMPT = MethodBinding(
    method="prompts/get",
    rpc="GetPrompt",
    params_to_request=convert.get_prompt_params_dict_to_proto,
    request_to_params=convert.get_prompt_request_proto_to_params_dict,
    result_body_to_response=convert.get_prompt_result_dict_to_proto,
    response_to_result_body=convert.get_prompt_result_proto_to_dict,
    error_context=lambda params: f" for prompt {params.get('name', '<unknown>')}",
)

COMPLETE = MethodBinding(
    method="completion/complete",
    rpc="Complete",
    params_to_request=convert.complete_params_dict_to_proto,
    request_to_params=convert.complete_request_proto_to_params_dict,
    result_body_to_response=convert.complete_result_dict_to_proto,
    response_to_result_body=convert.complete_result_proto_to_dict,
)

BINDINGS: tuple[MethodBinding[Any, Any], ...] = (
    LIST_TOOLS,
    CALL_TOOL,
    LIST_RESOURCES,
    LIST_RESOURCE_TEMPLATES,
    READ_RESOURCE,
    LIST_PROMPTS,
    GET_PROMPT,
    COMPLETE,
)

BY_METHOD: dict[str, MethodBinding[Any, Any]] = {binding.method: binding for binding in BINDINGS}

__all__ = [
    "BINDINGS",
    "BY_METHOD",
    "CALL_TOOL",
    "COMPLETE",
    "GET_PROMPT",
    "LIST_PROMPTS",
    "LIST_RESOURCES",
    "LIST_RESOURCE_TEMPLATES",
    "LIST_TOOLS",
    "READ_RESOURCE",
    "MethodBinding",
]
