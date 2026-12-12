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
from mcp_grpc_transport_proto import mcp_messages_pb2

from mcp_grpc_transport import convert, mrtr

RequestT = TypeVar("RequestT", bound=Message)
ResponseT = TypeVar("ResponseT", bound=Message)


def _no_context(params: dict[str, Any]) -> str:
    return ""


def _no_params(request_type: type[RequestT]) -> Callable[[dict[str, Any]], RequestT]:
    """Converter for a method whose request has only the envelope."""

    def build(params: dict[str, Any]) -> RequestT:
        return request_type()

    return build


def _empty_params(request: Message) -> dict[str, Any]:
    return {}


_INPUT_REQUIRED = "input_required"


@dataclass(frozen=True)
class MethodBinding(Generic[RequestT, ResponseT]):
    """One MCP method and the RPC that carries it.

    The four converter fields handle the method-specific keys only. The four
    methods add the envelope, which is the same for every method.
    """

    method: str
    """MCP method name, for example `tools/list`."""

    rpc: str
    """RPC name on the `Mcp` service, for example `ListTools`."""

    params_body_to_request: Callable[[dict[str, Any]], RequestT]
    """Client side: the method-specific keys of an MCP params dict to request message."""

    request_to_params_body: Callable[[RequestT], dict[str, Any]]
    """Server side: request message to the method-specific keys of an MCP params dict."""

    result_body_to_response: Callable[[dict[str, Any]], ResponseT]
    """Server side: the method-specific keys of an MCP result dict to response message."""

    response_to_result_body: Callable[[ResponseT], dict[str, Any]]
    """Client side: response message to the method-specific keys of an MCP result dict."""

    error_context: Callable[[dict[str, Any]], str] = _no_context
    """Client side: text that identifies the target of a failed call."""

    page_key: str | None = None
    """For a list method: the result key that holds the items of one page."""

    def params_to_request(self, params: dict[str, Any]) -> RequestT:
        """Client side: MCP params dict to request message, with the request envelope."""
        request = self.params_body_to_request(params)
        convert.set_request_envelope(request, params)
        mrtr.set_input_responses(request, params)
        return request

    def request_to_params(self, request: RequestT) -> dict[str, Any]:
        """Server side: request message to MCP params dict, with the request envelope."""
        params = self.request_to_params_body(request)
        convert.read_request_envelope(request, params)
        mrtr.read_input_responses(request, params)
        return params

    def result_to_response(self, result: dict[str, Any]) -> ResponseT:
        """Server side: MCP result dict to response message, with the result envelope."""
        # An interim `input_required` result has only envelope keys.
        body = {} if result.get("resultType") == _INPUT_REQUIRED else result
        response = self.result_body_to_response(body)
        convert.set_result_envelope(response, result)
        mrtr.set_input_requests(response, result)
        return response

    def response_to_result(self, response: ResponseT) -> dict[str, Any]:
        """Client side: response message to MCP result dict, with the result envelope."""
        result = {} if convert.is_input_required(response) else self.response_to_result_body(response)
        convert.read_result_envelope(response, result)
        mrtr.read_input_requests(response, result)
        return result


LIST_TOOLS = MethodBinding(
    method="tools/list",
    rpc="ListTools",
    params_body_to_request=_no_params(mcp_messages_pb2.ListToolsRequest),
    request_to_params_body=_empty_params,
    result_body_to_response=convert.list_tools_result_dict_to_proto,
    response_to_result_body=convert.list_tools_result_proto_to_dict,
    page_key="tools",
)

CALL_TOOL = MethodBinding(
    method="tools/call",
    rpc="CallTool",
    params_body_to_request=convert.call_tool_params_dict_to_proto,
    request_to_params_body=convert.call_tool_request_proto_to_params_dict,
    result_body_to_response=convert.call_tool_result_dict_to_proto,
    response_to_result_body=convert.call_tool_result_proto_to_dict,
    error_context=lambda params: f" for tool {params.get('name', '<unknown>')}",
)

LIST_RESOURCES = MethodBinding(
    method="resources/list",
    rpc="ListResources",
    params_body_to_request=_no_params(mcp_messages_pb2.ListResourcesRequest),
    request_to_params_body=_empty_params,
    result_body_to_response=convert.list_resources_result_dict_to_proto,
    response_to_result_body=convert.list_resources_result_proto_to_dict,
    page_key="resources",
)

LIST_RESOURCE_TEMPLATES = MethodBinding(
    method="resources/templates/list",
    rpc="ListResourceTemplates",
    params_body_to_request=_no_params(mcp_messages_pb2.ListResourceTemplatesRequest),
    request_to_params_body=_empty_params,
    result_body_to_response=convert.list_resource_templates_result_dict_to_proto,
    response_to_result_body=convert.list_resource_templates_result_proto_to_dict,
    page_key="resourceTemplates",
)

READ_RESOURCE = MethodBinding(
    method="resources/read",
    rpc="ReadResource",
    params_body_to_request=convert.read_resource_params_dict_to_proto,
    request_to_params_body=convert.read_resource_request_proto_to_params_dict,
    result_body_to_response=convert.read_resource_result_dict_to_proto,
    response_to_result_body=convert.read_resource_result_proto_to_dict,
    error_context=lambda params: f" for {params.get('uri', '<unknown>')}",
)

LIST_PROMPTS = MethodBinding(
    method="prompts/list",
    rpc="ListPrompts",
    params_body_to_request=_no_params(mcp_messages_pb2.ListPromptsRequest),
    request_to_params_body=_empty_params,
    result_body_to_response=convert.list_prompts_result_dict_to_proto,
    response_to_result_body=convert.list_prompts_result_proto_to_dict,
    page_key="prompts",
)

GET_PROMPT = MethodBinding(
    method="prompts/get",
    rpc="GetPrompt",
    params_body_to_request=convert.get_prompt_params_dict_to_proto,
    request_to_params_body=convert.get_prompt_request_proto_to_params_dict,
    result_body_to_response=convert.get_prompt_result_dict_to_proto,
    response_to_result_body=convert.get_prompt_result_proto_to_dict,
    error_context=lambda params: f" for prompt {params.get('name', '<unknown>')}",
)

COMPLETE = MethodBinding(
    method="completion/complete",
    rpc="Complete",
    params_body_to_request=convert.complete_params_dict_to_proto,
    request_to_params_body=convert.complete_request_proto_to_params_dict,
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
