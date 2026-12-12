"""Pure translation between MCP dict payloads and Protobuf messages.

The MCP SDK dispatcher contract is dict-in, dict-out: `send_raw_request`
receives params as a dict (the result of `model_dump(by_alias=True,
mode="json", exclude_none=True)`) and returns a dict that the SDK then
validates against its result Pydantic. Building Pydantic intermediates on
our side just to re-dump them is wasted work, so the routines below operate
on dicts directly.

Field keys follow the SDK's JSON wire aliases (camelCase), matching what
the SDK produces and accepts (`model_validate(..., by_name=False)`).
"""

from collections.abc import Mapping
import logging
from typing import Any, cast

from google.protobuf import json_format, struct_pb2
from mcp_grpc_transport_proto import mcp_messages_pb2

logger = logging.getLogger(__name__)


# ============================== Struct helpers ==============================

def dict_to_struct(d: dict[str, Any] | None) -> struct_pb2.Struct:
    """Convert a dictionary to a Protobuf Struct message.

    NOTE: Protobuf `Struct` stores all numbers as float64. `struct_to_dict`
    reads an integral value as an int again, but an integer above 2^53 loses
    precision in the Struct.
    """
    struct = struct_pb2.Struct()
    if d:
        try:
            json_format.ParseDict(d, struct)
        except json_format.ParseError:
            logger.exception("Failed to parse dict to Struct (dict: %s)", d)
            raise
    return struct


# The largest magnitude up to which a 64-bit float holds every integer exactly.
_MAX_EXACT_INT = 2**53


def _integral_floats_to_int(value: Any) -> Any:
    """Return `value` with each integral float replaced by an int, recursively.

    JSON has one number type and `Struct` stores it as a 64-bit float, so the
    integer 2 comes back as 2.0. Integers are the usual case for arguments
    such as counts and identifiers, so an integral value reads as an int.
    """
    if isinstance(value, float):
        if value.is_integer() and abs(value) <= _MAX_EXACT_INT:
            return int(value)
        return value
    if isinstance(value, dict):
        return {key: _integral_floats_to_int(item) for key, item in cast(dict[str, Any], value).items()}
    if isinstance(value, list):
        return [_integral_floats_to_int(item) for item in cast(list[Any], value)]
    return value


def struct_to_dict(struct: struct_pb2.Struct) -> dict[str, Any]:
    """Convert a Protobuf Struct message to a dictionary.

    Integral numbers read as `int`. See `_integral_floats_to_int`.
    """
    try:
        return _integral_floats_to_int(json_format.MessageToDict(struct))
    except json_format.ParseError:
        logger.exception("Failed to convert Struct to dict")
        raise


# ============================== Common / _meta ==============================

# The `_meta` keys of the W3C trace context (MCP SEP-414). gRPC tracing tools
# use metadata entries with the same names.
TRACE_CONTEXT_KEYS: tuple[str, ...] = ("traceparent", "tracestate", "baggage")


def trace_context_from_meta(params: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Return the trace context entries of `params["_meta"]` as gRPC metadata entries."""
    meta = params.get("_meta")
    if not isinstance(meta, Mapping):
        return []
    entries = cast(Mapping[str, Any], meta)
    return [(key, entries[key]) for key in TRACE_CONTEXT_KEYS if isinstance(entries.get(key), str)]


def add_trace_context_to_meta(params: dict[str, Any], headers: Mapping[str, str]) -> None:
    """Copy the trace context entries of gRPC metadata into `params["_meta"]`.

    A key that `_meta` already has keeps its value: the message body is the
    source of truth.
    """
    found = {key: headers[key] for key in TRACE_CONTEXT_KEYS if key in headers}
    if not found:
        return
    meta = params.get("_meta")
    params["_meta"] = {**found, **(cast(dict[str, Any], meta) if isinstance(meta, dict) else {})}


def set_request_envelope(request: Any, params: dict[str, Any]) -> None:
    """Copy the envelope keys of an SDK params dict to `request.common`.

    The envelope keys do not depend on the method: `_meta` and `requestState`.
    """
    meta = params.get("_meta")
    if meta is not None:
        request.common.metadata.CopyFrom(dict_to_struct(meta))
    request_state = params.get("requestState")
    if request_state is not None:
        request.common.request_state = request_state


def read_request_envelope(request: Any, out: dict[str, Any]) -> None:
    """Copy `request.common` to the envelope keys of an SDK params dict."""
    common = request.common
    if common.HasField("metadata"):
        out["_meta"] = struct_to_dict(common.metadata)
    if common.HasField("request_state"):
        out["requestState"] = common.request_state


_RESULT_TYPE_TO_PROTO: dict[str, mcp_messages_pb2.ResultType] = {
    "complete": mcp_messages_pb2.RESULT_TYPE_COMPLETE,
    "input_required": mcp_messages_pb2.RESULT_TYPE_INPUT_REQUIRED,
}
_RESULT_TYPE_FROM_PROTO: dict[int, str] = {value: key for key, value in _RESULT_TYPE_TO_PROTO.items()}


_CACHE_SCOPE_TO_PROTO: dict[str, mcp_messages_pb2.CacheScope] = {
    "public": mcp_messages_pb2.CACHE_SCOPE_PUBLIC,
    "private": mcp_messages_pb2.CACHE_SCOPE_PRIVATE,
}
_CACHE_SCOPE_FROM_PROTO: dict[int, str] = {value: key for key, value in _CACHE_SCOPE_TO_PROTO.items()}

# The cache hints that a response without a `ttl` reads as: do not cache.
_NO_CACHE_TTL_MS = 0
_NO_CACHE_SCOPE = "private"


def _has_cache_hints(response: Any) -> bool:
    """Whether the response type has the `ttl` and `cache_scope` fields."""
    return "ttl" in response.DESCRIPTOR.fields_by_name


def is_input_required(response: Any) -> bool:
    """Whether the response is an interim `input_required` result, which has no method-specific content."""
    return response.common.result_type == mcp_messages_pb2.RESULT_TYPE_INPUT_REQUIRED


def set_result_envelope(response: Any, result: dict[str, Any]) -> None:
    """Copy the envelope keys of an SDK result dict to the response message.

    The envelope keys do not depend on the method: `_meta`, `resultType`, and
    `requestState` for every result, plus `ttlMs` and `cacheScope` for the
    responses that have the `ttl` and `cache_scope` fields.
    """
    meta = result.get("_meta")
    if meta is not None:
        response.common.metadata.CopyFrom(dict_to_struct(meta))
    result_type = result.get("resultType")
    if result_type is not None:
        try:
            response.common.result_type = _RESULT_TYPE_TO_PROTO[result_type]
        except KeyError:
            raise ValueError(f"Unsupported result type: {result_type!r}") from None
    request_state = result.get("requestState")
    if request_state is not None:
        response.common.request_state = request_state

    if _has_cache_hints(response):
        ttl_ms = result.get("ttlMs")
        if ttl_ms is not None:
            response.ttl.FromMilliseconds(int(ttl_ms))
        cache_scope = result.get("cacheScope")
        if cache_scope is not None:
            try:
                response.cache_scope = _CACHE_SCOPE_TO_PROTO[cache_scope]
            except KeyError:
                raise ValueError(f"Unsupported cache scope: {cache_scope!r}") from None


def read_result_envelope(response: Any, out: dict[str, Any]) -> None:
    """Copy the envelope fields of the response message to an SDK result dict.

    A response that has the cache fields always gives `ttlMs` and
    `cacheScope`, because the 2026-07-28 protocol requires both. A response
    without a `ttl` reads as "do not cache".
    """
    common = response.common
    if common.HasField("metadata"):
        out["_meta"] = struct_to_dict(common.metadata)
    result_type = _RESULT_TYPE_FROM_PROTO.get(common.result_type)
    if result_type is not None:
        out["resultType"] = result_type
    if common.HasField("request_state"):
        out["requestState"] = common.request_state

    # An interim `input_required` result is never cached.
    if _has_cache_hints(response) and not is_input_required(response):
        out["ttlMs"] = response.ttl.ToMilliseconds() if response.HasField("ttl") else _NO_CACHE_TTL_MS
        out["cacheScope"] = _CACHE_SCOPE_FROM_PROTO.get(response.cache_scope, _NO_CACHE_SCOPE)


# ============================== Shared field helpers ==============================

def _set_metadata(proto: Any, d: dict[str, Any]) -> None:
    """Copy `_meta` from an SDK dict to the `metadata` field of `proto`, when present."""
    meta = d.get("_meta")
    if meta is not None:
        proto.metadata.CopyFrom(dict_to_struct(meta))


def _read_metadata(proto: Any, out: dict[str, Any]) -> None:
    """Copy the `metadata` field of `proto` to `_meta` in an SDK dict, when present."""
    if proto.HasField("metadata"):
        out["_meta"] = struct_to_dict(proto.metadata)


_THEME_TO_PROTO: dict[str, mcp_messages_pb2.Icon.Theme] = {
    "light": mcp_messages_pb2.Icon.THEME_LIGHT,
    "dark": mcp_messages_pb2.Icon.THEME_DARK,
}
_THEME_FROM_PROTO: dict[int, str] = {value: key for key, value in _THEME_TO_PROTO.items()}


def _icon_dict_to_proto(d: dict[str, Any]) -> mcp_messages_pb2.Icon:
    proto = mcp_messages_pb2.Icon(
        src=d.get("src", ""),
        mime_type=d.get("mimeType") or "",
        sizes=d.get("sizes") or [],
    )
    theme = d.get("theme")
    if theme is not None:
        try:
            proto.theme = _THEME_TO_PROTO[theme]
        except KeyError:
            raise ValueError(f"Unsupported icon theme: {theme!r}") from None
    return proto


def _icon_proto_to_dict(proto: mcp_messages_pb2.Icon) -> dict[str, Any]:
    out: dict[str, Any] = {"src": proto.src}
    if proto.mime_type:
        out["mimeType"] = proto.mime_type
    if proto.sizes:
        out["sizes"] = list(proto.sizes)
    theme = _THEME_FROM_PROTO.get(proto.theme)
    if theme is not None:
        out["theme"] = theme
    return out


def _set_icons(proto: Any, d: dict[str, Any]) -> None:
    proto.icons.extend(_icon_dict_to_proto(icon) for icon in d.get("icons") or [])


def _read_icons(proto: Any, out: dict[str, Any]) -> None:
    if proto.icons:
        out["icons"] = [_icon_proto_to_dict(icon) for icon in proto.icons]


_ROLE_TO_PROTO: dict[str, mcp_messages_pb2.Role] = {
    "user": mcp_messages_pb2.ROLE_USER,
    "assistant": mcp_messages_pb2.ROLE_ASSISTANT,
}
_ROLE_FROM_PROTO: dict[int, str] = {value: key for key, value in _ROLE_TO_PROTO.items()}


def _role_to_proto(role: Any) -> mcp_messages_pb2.Role:
    try:
        return _ROLE_TO_PROTO[role]
    except KeyError:
        raise ValueError(f"Unsupported role: {role!r}") from None


def _role_from_proto(role: int) -> str:
    try:
        return _ROLE_FROM_PROTO[role]
    except KeyError:
        raise ValueError(f"Unsupported role value: {role!r}") from None


def _float32_to_float(value: float) -> float:
    """Return the shortest decimal that gives the same float32, so 0.8 stays 0.8."""
    return float(f"{value:.7g}")


def _annotations_dict_to_proto(d: dict[str, Any]) -> mcp_messages_pb2.Annotations:
    proto = mcp_messages_pb2.Annotations(audience=[_role_to_proto(role) for role in d.get("audience") or []])
    priority = d.get("priority")
    if priority is not None:
        proto.priority = priority
    last_modified = d.get("lastModified")
    if last_modified is not None:
        proto.last_modified = last_modified
    return proto


def _annotations_proto_to_dict(proto: mcp_messages_pb2.Annotations) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if proto.audience:
        out["audience"] = [_role_from_proto(role) for role in proto.audience]
    if proto.HasField("priority"):
        out["priority"] = _float32_to_float(proto.priority)
    if proto.HasField("last_modified"):
        out["lastModified"] = proto.last_modified
    return out


def _set_annotations(proto: Any, d: dict[str, Any]) -> None:
    annotations = d.get("annotations")
    if annotations is not None:
        proto.annotations.CopyFrom(_annotations_dict_to_proto(annotations))


def _read_annotations(proto: Any, out: dict[str, Any]) -> None:
    if proto.HasField("annotations"):
        out["annotations"] = _annotations_proto_to_dict(proto.annotations)


# ============================== Tools ==============================

def _hint(d: dict[str, Any], key: str, default: bool) -> bool:
    value = d.get(key)
    return default if value is None else bool(value)


def _tool_annotations_dict_to_proto(d: dict[str, Any]) -> mcp_messages_pb2.ToolAnnotations:
    """Convert SDK tool annotations to proto.

    The hint fields are proto bools without presence. An absent hint is
    written as its MCP specification default, so the reader can report all
    four hints explicitly and the meaning stays the same.
    """
    return mcp_messages_pb2.ToolAnnotations(
        title=d.get("title") or "",
        read_only_hint=_hint(d, "readOnlyHint", False),
        destructive_hint=_hint(d, "destructiveHint", True),
        idempotent_hint=_hint(d, "idempotentHint", False),
        open_world_hint=_hint(d, "openWorldHint", True),
    )


def _tool_annotations_proto_to_dict(proto: mcp_messages_pb2.ToolAnnotations) -> dict[str, Any]:
    out: dict[str, Any] = {
        "readOnlyHint": proto.read_only_hint,
        "destructiveHint": proto.destructive_hint,
        "idempotentHint": proto.idempotent_hint,
        "openWorldHint": proto.open_world_hint,
    }
    if proto.title:
        out["title"] = proto.title
    return out


def _tool_dict_to_proto(d: dict[str, Any]) -> mcp_messages_pb2.Tool:
    proto = mcp_messages_pb2.Tool(
        name=d.get("name", ""),
        title=d.get("title") or "",
        description=d.get("description") or "",
        input_schema=dict_to_struct(d.get("inputSchema") or {}),
    )
    output_schema = d.get("outputSchema")
    if output_schema is not None:
        proto.output_schema.CopyFrom(dict_to_struct(output_schema))
    annotations = d.get("annotations")
    if annotations is not None:
        proto.annotations.CopyFrom(_tool_annotations_dict_to_proto(annotations))
    _set_icons(proto, d)
    _set_metadata(proto, d)
    return proto


def _tool_proto_to_dict(proto: mcp_messages_pb2.Tool) -> dict[str, Any]:
    d: dict[str, Any] = {
        "name": proto.name,
        "inputSchema": struct_to_dict(proto.input_schema),
    }
    if proto.title:
        d["title"] = proto.title
    if proto.description:
        d["description"] = proto.description
    if proto.HasField("output_schema"):
        d["outputSchema"] = struct_to_dict(proto.output_schema)
    if proto.HasField("annotations"):
        d["annotations"] = _tool_annotations_proto_to_dict(proto.annotations)
    _read_icons(proto, d)
    _read_metadata(proto, d)
    return d


def list_tools_result_dict_to_proto(
    result: dict[str, Any],
) -> mcp_messages_pb2.ListToolsResponse:
    """Build a ListToolsResponse from the SDK's dumped ListToolsResult dict."""
    tools = result.get("tools") or []
    return mcp_messages_pb2.ListToolsResponse(
        tools=[_tool_dict_to_proto(t) for t in tools],
    )


def list_tools_result_proto_to_dict(
    proto: mcp_messages_pb2.ListToolsResponse,
) -> dict[str, Any]:
    """Convert a ListToolsResponse to the dict the SDK will validate."""
    return {"tools": [_tool_proto_to_dict(t) for t in proto.tools]}


# ============================== CallTool params ==============================

def call_tool_params_dict_to_proto(
    params: dict[str, Any],
) -> mcp_messages_pb2.CallToolRequest:
    """Build a CallToolRequest directly from the SDK's params dict.

    Skips Pydantic validation: the SDK has already validated the params
    on its side before handing them to the dispatcher.
    """
    request = mcp_messages_pb2.CallToolRequest.Request(name=params.get("name", ""))
    arguments = params.get("arguments")
    # Preserve presence: `arguments=None` stays unset so the server can tell
    # "no arguments" apart from "empty arguments".
    if arguments is not None:
        request.arguments.CopyFrom(dict_to_struct(arguments))
    proto = mcp_messages_pb2.CallToolRequest(request=request)
    return proto


def call_tool_request_proto_to_params_dict(
    request: mcp_messages_pb2.CallToolRequest,
) -> dict[str, Any]:
    """Convert a CallToolRequest proto into the SDK's params dict shape."""
    result: dict[str, Any] = {"name": request.request.name}
    if request.request.HasField("arguments"):
        result["arguments"] = struct_to_dict(request.request.arguments)
    return result


# ============================== CallTool content blocks ==============================

def _fill_content_block(target: Any, block: dict[str, Any]) -> None:
    """Set the content variant on `target` from one SDK content-block dict.

    `target` is a message that has the fields `text`, `image`, `audio`,
    `embedded_resource`, and `resource_link`: `CallToolResponse.Content` or
    `PromptMessage`.
    """
    block_type = block.get("type")
    variant: Any
    if block_type == "text":
        variant = mcp_messages_pb2.TextContent(text=block.get("text", ""))
        field = target.text
    elif block_type == "image":
        variant = mcp_messages_pb2.ImageContent(
            data=block.get("data", "").encode(),
            mime_type=block.get("mimeType") or "",
        )
        field = target.image
    elif block_type == "audio":
        variant = mcp_messages_pb2.AudioContent(
            data=block.get("data", "").encode(),
            mime_type=block.get("mimeType") or "",
        )
        field = target.audio
    elif block_type == "resource":
        variant = mcp_messages_pb2.EmbeddedResource(
            contents=_resource_contents_dict_to_proto(block.get("resource") or {}),
        )
        field = target.embedded_resource
    elif block_type == "resource_link":
        # A resource link is a `Resource`, which maps its own annotations and `_meta`.
        target.resource_link.CopyFrom(_resource_dict_to_proto(block))
        return
    else:
        raise ValueError(f"Unsupported content block type: {block_type!r}")
    _set_annotations(variant, block)
    _set_metadata(variant, block)
    field.CopyFrom(variant)


def _read_content_block(source: Any) -> dict[str, Any]:
    """Convert the content variant of `source` to the SDK's content-block dict.

    `source` is a `CallToolResponse.Content` or a `PromptMessage`.
    """
    variant: Any
    out: dict[str, Any]
    if source.HasField("text"):
        variant = source.text
        out = {"type": "text", "text": variant.text}
    elif source.HasField("image"):
        variant = source.image
        out = {"type": "image", "data": variant.data.decode()}
        if variant.mime_type:
            out["mimeType"] = variant.mime_type
    elif source.HasField("audio"):
        variant = source.audio
        out = {"type": "audio", "data": variant.data.decode()}
        if variant.mime_type:
            out["mimeType"] = variant.mime_type
    elif source.HasField("embedded_resource"):
        variant = source.embedded_resource
        out = {"type": "resource", "resource": _resource_contents_proto_to_dict(variant.contents)}
    elif source.HasField("resource_link"):
        return {"type": "resource_link", **_resource_proto_to_dict(source.resource_link)}
    else:
        raise ValueError(f"{type(source).__name__} has no content variant set")
    _read_annotations(variant, out)
    _read_metadata(variant, out)
    return out


def _content_block_dict_to_proto(
    block: dict[str, Any],
) -> mcp_messages_pb2.CallToolResponse.Content:
    """Convert a single SDK content-block dict to a proto Content message."""
    content = mcp_messages_pb2.CallToolResponse.Content()
    _fill_content_block(content, block)
    return content


def _content_block_proto_to_dict(
    proto: mcp_messages_pb2.CallToolResponse.Content,
) -> dict[str, Any]:
    """Convert a proto Content message to the SDK's content-block dict."""
    return _read_content_block(proto)


# ============================== CallTool result ==============================

def call_tool_result_dict_to_proto(
    result: dict[str, Any],
) -> mcp_messages_pb2.CallToolResponse:
    """Convert the SDK's CallToolResult dict to a CallToolResponse proto."""
    response = mcp_messages_pb2.CallToolResponse(
        is_error=bool(result.get("isError", False)),
    )
    for block in result.get("content") or []:
        response.content.append(_content_block_dict_to_proto(block))
    structured = result.get("structuredContent")
    if structured is not None:
        response.structured_content.CopyFrom(dict_to_struct(structured))
    return response


def call_tool_result_proto_to_dict(
    proto: mcp_messages_pb2.CallToolResponse,
) -> dict[str, Any]:
    """Convert a CallToolResponse proto to the dict shape the SDK validates."""
    result: dict[str, Any] = {
        "isError": proto.is_error,
        "content": [_content_block_proto_to_dict(c) for c in proto.content],
    }
    if proto.HasField("structured_content"):
        result["structuredContent"] = struct_to_dict(proto.structured_content)
    return result


# ============================== Resources ==============================

def _resource_dict_to_proto(d: dict[str, Any]) -> mcp_messages_pb2.Resource:
    proto = mcp_messages_pb2.Resource(
        uri=str(d.get("uri", "")),
        name=d.get("name", ""),
        title=d.get("title") or "",
        description=d.get("description") or "",
        mime_type=d.get("mimeType") or "",
        size=d.get("size") or 0,
    )
    _set_annotations(proto, d)
    _set_icons(proto, d)
    _set_metadata(proto, d)
    return proto


def _resource_proto_to_dict(proto: mcp_messages_pb2.Resource) -> dict[str, Any]:
    out: dict[str, Any] = {"uri": proto.uri, "name": proto.name}
    if proto.title:
        out["title"] = proto.title
    if proto.description:
        out["description"] = proto.description
    if proto.mime_type:
        out["mimeType"] = proto.mime_type
    if proto.size:
        out["size"] = proto.size
    _read_annotations(proto, out)
    _read_icons(proto, out)
    _read_metadata(proto, out)
    return out


def list_resources_result_dict_to_proto(
    result: dict[str, Any],
) -> mcp_messages_pb2.ListResourcesResponse:
    resources = result.get("resources") or []
    return mcp_messages_pb2.ListResourcesResponse(
        resources=[_resource_dict_to_proto(r) for r in resources],
    )


def list_resources_result_proto_to_dict(
    proto: mcp_messages_pb2.ListResourcesResponse,
) -> dict[str, Any]:
    return {"resources": [_resource_proto_to_dict(r) for r in proto.resources]}


# ============================== Resource Templates ==============================

def _resource_template_dict_to_proto(
    d: dict[str, Any],
) -> mcp_messages_pb2.ResourceTemplate:
    proto = mcp_messages_pb2.ResourceTemplate(
        uri_template=str(d.get("uriTemplate", "")),
        name=d.get("name", ""),
        title=d.get("title") or "",
        description=d.get("description") or "",
        mime_type=d.get("mimeType") or "",
    )
    _set_annotations(proto, d)
    _set_icons(proto, d)
    _set_metadata(proto, d)
    return proto


def _resource_template_proto_to_dict(
    proto: mcp_messages_pb2.ResourceTemplate,
) -> dict[str, Any]:
    out: dict[str, Any] = {"uriTemplate": proto.uri_template, "name": proto.name}
    if proto.title:
        out["title"] = proto.title
    if proto.description:
        out["description"] = proto.description
    if proto.mime_type:
        out["mimeType"] = proto.mime_type
    _read_annotations(proto, out)
    _read_icons(proto, out)
    _read_metadata(proto, out)
    return out


def list_resource_templates_result_dict_to_proto(
    result: dict[str, Any],
) -> mcp_messages_pb2.ListResourceTemplatesResponse:
    templates = result.get("resourceTemplates") or []
    return mcp_messages_pb2.ListResourceTemplatesResponse(
        resource_templates=[_resource_template_dict_to_proto(t) for t in templates],
    )


def list_resource_templates_result_proto_to_dict(
    proto: mcp_messages_pb2.ListResourceTemplatesResponse,
) -> dict[str, Any]:
    return {
        "resourceTemplates": [
            _resource_template_proto_to_dict(t) for t in proto.resource_templates
        ],
    }


# ============================== ReadResource ==============================

def read_resource_params_dict_to_proto(
    params: dict[str, Any],
) -> mcp_messages_pb2.ReadResourceRequest:
    proto = mcp_messages_pb2.ReadResourceRequest(uri=str(params.get("uri", "")))
    return proto


def read_resource_request_proto_to_params_dict(
    request: mcp_messages_pb2.ReadResourceRequest,
) -> dict[str, Any]:
    result: dict[str, Any] = {"uri": request.uri}
    return result


def _resource_contents_dict_to_proto(
    d: dict[str, Any],
) -> mcp_messages_pb2.ResourceContents:
    text = d.get("text") or ""
    blob = d.get("blob") or ""
    proto = mcp_messages_pb2.ResourceContents(
        uri=str(d.get("uri", "")),
        mime_type=d.get("mimeType") or "",
        text=text,
        blob=blob.encode() if blob else b"",
    )
    _set_metadata(proto, d)
    return proto


def _resource_contents_proto_to_dict(
    proto: mcp_messages_pb2.ResourceContents,
) -> dict[str, Any]:
    out: dict[str, Any] = {"uri": proto.uri}
    if proto.mime_type:
        out["mimeType"] = proto.mime_type
    # Proto encodes the variant via the (mutually exclusive) `blob` vs `text` fields.
    if proto.blob:
        out["blob"] = proto.blob.decode()
    else:
        out["text"] = proto.text
    _read_metadata(proto, out)
    return out


def read_resource_result_dict_to_proto(
    result: dict[str, Any],
) -> mcp_messages_pb2.ReadResourceResponse:
    contents = result.get("contents") or []
    return mcp_messages_pb2.ReadResourceResponse(
        resource=[_resource_contents_dict_to_proto(c) for c in contents],
    )


def read_resource_result_proto_to_dict(
    proto: mcp_messages_pb2.ReadResourceResponse,
) -> dict[str, Any]:
    return {"contents": [_resource_contents_proto_to_dict(c) for c in proto.resource]}


# ============================== Prompts ==============================

def _prompt_argument_dict_to_proto(d: dict[str, Any]) -> mcp_messages_pb2.Prompt.Argument:
    return mcp_messages_pb2.Prompt.Argument(
        name=d.get("name", ""),
        title=d.get("title") or "",
        description=d.get("description") or "",
        required=bool(d.get("required", False)),
    )


def _prompt_argument_proto_to_dict(proto: mcp_messages_pb2.Prompt.Argument) -> dict[str, Any]:
    out: dict[str, Any] = {"name": proto.name}
    if proto.title:
        out["title"] = proto.title
    if proto.description:
        out["description"] = proto.description
    # Proto3 has no presence for `required`; false and absent are the same on the wire.
    if proto.required:
        out["required"] = True
    return out


def _prompt_dict_to_proto(d: dict[str, Any]) -> mcp_messages_pb2.Prompt:
    proto = mcp_messages_pb2.Prompt(
        name=d.get("name", ""),
        title=d.get("title") or "",
        description=d.get("description") or "",
        arguments=[_prompt_argument_dict_to_proto(a) for a in d.get("arguments") or []],
    )
    _set_icons(proto, d)
    _set_metadata(proto, d)
    return proto


def _prompt_proto_to_dict(proto: mcp_messages_pb2.Prompt) -> dict[str, Any]:
    out: dict[str, Any] = {"name": proto.name}
    if proto.title:
        out["title"] = proto.title
    if proto.description:
        out["description"] = proto.description
    if proto.arguments:
        out["arguments"] = [_prompt_argument_proto_to_dict(a) for a in proto.arguments]
    _read_icons(proto, out)
    _read_metadata(proto, out)
    return out


def list_prompts_result_dict_to_proto(
    result: dict[str, Any],
) -> mcp_messages_pb2.ListPromptsResponse:
    return mcp_messages_pb2.ListPromptsResponse(
        prompts=[_prompt_dict_to_proto(p) for p in result.get("prompts") or []],
    )


def list_prompts_result_proto_to_dict(
    proto: mcp_messages_pb2.ListPromptsResponse,
) -> dict[str, Any]:
    return {"prompts": [_prompt_proto_to_dict(p) for p in proto.prompts]}


def get_prompt_params_dict_to_proto(
    params: dict[str, Any],
) -> mcp_messages_pb2.GetPromptRequest:
    proto = mcp_messages_pb2.GetPromptRequest(
        name=params.get("name", ""),
        arguments=params.get("arguments") or {},
    )
    return proto


def get_prompt_request_proto_to_params_dict(
    request: mcp_messages_pb2.GetPromptRequest,
) -> dict[str, Any]:
    result: dict[str, Any] = {"name": request.name}
    # A proto map has no presence; an empty map means "no arguments".
    if request.arguments:
        result["arguments"] = dict(request.arguments)
    return result


def _prompt_message_dict_to_proto(d: dict[str, Any]) -> mcp_messages_pb2.PromptMessage:
    proto = mcp_messages_pb2.PromptMessage(role=_role_to_proto(d.get("role")))
    _fill_content_block(proto, d.get("content") or {})
    return proto


def _prompt_message_proto_to_dict(proto: mcp_messages_pb2.PromptMessage) -> dict[str, Any]:
    return {"role": _role_from_proto(proto.role), "content": _read_content_block(proto)}


def get_prompt_result_dict_to_proto(
    result: dict[str, Any],
) -> mcp_messages_pb2.GetPromptResponse:
    return mcp_messages_pb2.GetPromptResponse(
        description=result.get("description") or "",
        messages=[_prompt_message_dict_to_proto(m) for m in result.get("messages") or []],
    )


def get_prompt_result_proto_to_dict(
    proto: mcp_messages_pb2.GetPromptResponse,
) -> dict[str, Any]:
    out: dict[str, Any] = {"messages": [_prompt_message_proto_to_dict(m) for m in proto.messages]}
    if proto.description:
        out["description"] = proto.description
    return out


# ============================== Completion ==============================

_REF_RESOURCE = "ref/resource"
_REF_PROMPT = "ref/prompt"


def complete_params_dict_to_proto(
    params: dict[str, Any],
) -> mcp_messages_pb2.CompletionRequest:
    proto = mcp_messages_pb2.CompletionRequest()
    ref = params.get("ref") or {}
    ref_type = ref.get("type")
    if ref_type == _REF_RESOURCE:
        proto.resource_reference.CopyFrom(mcp_messages_pb2.ResourceReference(uri=str(ref.get("uri", ""))))
    elif ref_type == _REF_PROMPT:
        proto.prompt_reference.CopyFrom(
            mcp_messages_pb2.PromptReference(name=ref.get("name", ""), title=ref.get("title") or "")
        )
    else:
        raise ValueError(f"Unsupported completion reference type: {ref_type!r}")

    argument = params.get("argument") or {}
    proto.argument.CopyFrom(
        mcp_messages_pb2.CompletionRequest.Argument(name=argument.get("name", ""), value=argument.get("value", ""))
    )
    context = params.get("context")
    # Preserve presence: an absent `context` stays absent.
    if context is not None:
        proto.context.CopyFrom(mcp_messages_pb2.CompletionRequest.Context(arguments=context.get("arguments") or {}))
    return proto


def complete_request_proto_to_params_dict(
    request: mcp_messages_pb2.CompletionRequest,
) -> dict[str, Any]:
    ref: dict[str, Any]
    if request.HasField("resource_reference"):
        ref = {"type": _REF_RESOURCE, "uri": request.resource_reference.uri}
    elif request.HasField("prompt_reference"):
        ref = {"type": _REF_PROMPT, "name": request.prompt_reference.name}
        if request.prompt_reference.title:
            ref["title"] = request.prompt_reference.title
    else:
        raise ValueError("CompletionRequest has no reference set")

    result: dict[str, Any] = {
        "ref": ref,
        "argument": {"name": request.argument.name, "value": request.argument.value},
    }
    if request.HasField("context"):
        context: dict[str, Any] = {}
        if request.context.arguments:
            context["arguments"] = dict(request.context.arguments)
        result["context"] = context
    return result


def complete_result_dict_to_proto(
    result: dict[str, Any],
) -> mcp_messages_pb2.CompletionResponse:
    completion = result.get("completion") or {}
    proto = mcp_messages_pb2.CompletionResponse(
        values=completion.get("values") or [],
        has_more=bool(completion.get("hasMore", False)),
    )
    total = completion.get("total")
    # `total_matches` has presence, so a total of 0 is different from no total.
    if total is not None:
        proto.total_matches = total
    return proto


def complete_result_proto_to_dict(
    proto: mcp_messages_pb2.CompletionResponse,
) -> dict[str, Any]:
    completion: dict[str, Any] = {"values": list(proto.values)}
    if proto.HasField("total_matches"):
        completion["total"] = proto.total_matches
    if proto.has_more:
        completion["hasMore"] = True
    return {"completion": completion}
