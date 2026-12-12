"""Translation of multi round-trip request (MRTR) inputs between MCP dicts and Protobuf.

A server that needs more information returns an `input_required` result with
`inputRequests`. The client retries the request with `inputResponses`. Both
are maps from a server-chosen key to one input:

* `inputRequests[key]` is a request dict: `{"method": ..., "params": ...}`.
* `inputResponses[key]` is the result dict of that request.

On the wire they are `ResponseFields.input_requests` and
`RequestFields.input_responses`.

Limits of the proto messages, which these converters cannot remove:

* The form fields are a proto map, so their order is not kept.
* `BooleanSchema.default` has no presence: a default of false reads as no default.
* The legacy `enumNames` form reads back as the `oneOf` form with titles.
* `_meta` inside an input request or an input response has no field.
"""

from typing import Any

from mcp_grpc_transport_proto import mcp_messages_pb2

from mcp_grpc_transport import convert

_ELICITATION_METHOD = "elicitation/create"

_Schema = mcp_messages_pb2.PrimitiveSchemaDefinition


# ============================== Envelope entry points ==============================

def set_input_requests(response: Any, result: dict[str, Any]) -> None:
    """Copy `inputRequests` of an SDK result dict to `response.common.input_requests`."""
    for key, request in (result.get("inputRequests") or {}).items():
        response.common.input_requests[key].CopyFrom(_input_request_dict_to_proto(request))


def read_input_requests(response: Any, out: dict[str, Any]) -> None:
    """Copy `response.common.input_requests` to `inputRequests` of an SDK result dict."""
    requests = response.common.input_requests
    if requests:
        out["inputRequests"] = {key: _input_request_proto_to_dict(requests[key]) for key in sorted(requests)}


def set_input_responses(request: Any, params: dict[str, Any]) -> None:
    """Copy `inputResponses` of an SDK params dict to `request.common.input_responses`."""
    for key, response in (params.get("inputResponses") or {}).items():
        request.common.input_responses[key].CopyFrom(_input_response_dict_to_proto(response))


def read_input_responses(request: Any, out: dict[str, Any]) -> None:
    """Copy `request.common.input_responses` to `inputResponses` of an SDK params dict."""
    responses = request.common.input_responses
    if responses:
        out["inputResponses"] = {key: _input_response_proto_to_dict(responses[key]) for key in sorted(responses)}


# ============================== Input request / response ==============================

def _input_request_dict_to_proto(d: dict[str, Any]) -> mcp_messages_pb2.InputRequest:
    method = d.get("method")
    params = d.get("params") or {}
    proto = mcp_messages_pb2.InputRequest()
    if method == _ELICITATION_METHOD:
        proto.elicit_request.CopyFrom(_elicit_params_dict_to_proto(params))
    else:
        raise ValueError(f"Unsupported input request method: {method!r}")
    return proto


def _input_request_proto_to_dict(proto: mcp_messages_pb2.InputRequest) -> dict[str, Any]:
    if proto.HasField("elicit_request"):
        return {"method": _ELICITATION_METHOD, "params": _elicit_params_proto_to_dict(proto.elicit_request)}
    raise ValueError("InputRequest has no request set")


def _input_response_dict_to_proto(d: dict[str, Any]) -> mcp_messages_pb2.InputResponse:
    """Convert one input response. The result dicts have no type tag, so the keys select the type."""
    proto = mcp_messages_pb2.InputResponse()
    if "action" in d:
        proto.elicit_result.CopyFrom(_elicit_result_dict_to_proto(d))
    else:
        raise ValueError(f"Unsupported input response with keys: {sorted(d)}")
    return proto


def _input_response_proto_to_dict(proto: mcp_messages_pb2.InputResponse) -> dict[str, Any]:
    if proto.HasField("elicit_result"):
        return _elicit_result_proto_to_dict(proto.elicit_result)
    raise ValueError("InputResponse has no result set")


# ============================== Elicitation ==============================

def _elicit_params_dict_to_proto(params: dict[str, Any]) -> mcp_messages_pb2.ElicitRequest:
    proto = mcp_messages_pb2.ElicitRequest(message=params.get("message", ""))
    if params.get("mode") == "url":
        proto.url_mode.CopyFrom(
            mcp_messages_pb2.ElicitRequest.UrlMode(id=params.get("elicitationId") or "", url=params.get("url", ""))
        )
        return proto

    schema = params.get("requestedSchema") or {}
    for name, definition in (schema.get("properties") or {}).items():
        proto.requested_schema[name].CopyFrom(_schema_dict_to_proto(definition))
    proto.required_fields.extend(schema.get("required") or [])
    return proto


def _elicit_params_proto_to_dict(proto: mcp_messages_pb2.ElicitRequest) -> dict[str, Any]:
    if proto.HasField("url_mode"):
        out: dict[str, Any] = {"mode": "url", "message": proto.message, "url": proto.url_mode.url}
        if proto.url_mode.id:
            out["elicitationId"] = proto.url_mode.id
        return out

    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            name: _schema_proto_to_dict(proto.requested_schema[name]) for name in sorted(proto.requested_schema)
        },
    }
    if proto.required_fields:
        schema["required"] = list(proto.required_fields)
    return {"mode": "form", "message": proto.message, "requestedSchema": schema}


_ACTION_TO_PROTO: dict[str, mcp_messages_pb2.ElicitResult.Type] = {
    "accept": mcp_messages_pb2.ElicitResult.TYPE_ACCEPT,
    "decline": mcp_messages_pb2.ElicitResult.TYPE_DECLINE,
    "cancel": mcp_messages_pb2.ElicitResult.TYPE_CANCEL,
}
_ACTION_FROM_PROTO: dict[int, str] = {value: key for key, value in _ACTION_TO_PROTO.items()}


def _elicit_result_dict_to_proto(d: dict[str, Any]) -> mcp_messages_pb2.ElicitResult:
    action = d.get("action")
    action_type = _ACTION_TO_PROTO.get(action) if isinstance(action, str) else None
    if action_type is None:
        raise ValueError(f"Unsupported elicitation action: {action!r}")
    proto = mcp_messages_pb2.ElicitResult(type=action_type)
    content = d.get("content")
    if content is not None:
        proto.content.CopyFrom(convert.dict_to_struct(content))
    return proto


def _elicit_result_proto_to_dict(proto: mcp_messages_pb2.ElicitResult) -> dict[str, Any]:
    try:
        out: dict[str, Any] = {"action": _ACTION_FROM_PROTO[proto.type]}
    except KeyError:
        raise ValueError(f"Unsupported elicitation result type: {proto.type!r}") from None
    if proto.HasField("content"):
        out["content"] = convert.struct_to_dict(proto.content)
    return out


# ============================== Form field schemas ==============================

_FORMAT_TO_PROTO: dict[str, _Schema.StringSchema.Format] = {
    "email": _Schema.StringSchema.FORMAT_EMAIL,
    "uri": _Schema.StringSchema.FORMAT_URI,
    "date": _Schema.StringSchema.FORMAT_DATE,
    "date-time": _Schema.StringSchema.FORMAT_DATE_TIME,
}
_FORMAT_FROM_PROTO: dict[int, str] = {value: key for key, value in _FORMAT_TO_PROTO.items()}


def _schema_dict_to_proto(d: dict[str, Any]) -> _Schema:
    """Convert the JSON schema of one form field. The `type` and the enum keys select the proto variant."""
    schema_type = d.get("type")
    proto = _Schema()
    if schema_type == "boolean":
        proto.boolean_schema.CopyFrom(_boolean_dict_to_proto(d))
    elif schema_type in ("number", "integer"):
        proto.number_schema.CopyFrom(_number_dict_to_proto(d))
    elif schema_type == "array":
        proto.enum_schema.CopyFrom(_multi_select_dict_to_proto(d))
    elif schema_type == "string" and ("enum" in d or "oneOf" in d):
        proto.enum_schema.CopyFrom(_single_select_dict_to_proto(d))
    elif schema_type == "string":
        proto.string_schema.CopyFrom(_string_dict_to_proto(d))
    else:
        raise ValueError(f"Unsupported form field type: {schema_type!r}")
    return proto


def _schema_proto_to_dict(proto: _Schema) -> dict[str, Any]:
    if proto.HasField("string_schema"):
        return _string_proto_to_dict(proto.string_schema)
    if proto.HasField("number_schema"):
        return _number_proto_to_dict(proto.number_schema)
    if proto.HasField("boolean_schema"):
        return _boolean_proto_to_dict(proto.boolean_schema)
    if proto.HasField("enum_schema"):
        return _enum_proto_to_dict(proto.enum_schema)
    raise ValueError("PrimitiveSchemaDefinition has no schema set")


def _labels(proto: Any) -> dict[str, Any]:
    """The `title` and `description` keys that every field schema can have."""
    out: dict[str, Any] = {}
    if proto.title:
        out["title"] = proto.title
    if proto.description:
        out["description"] = proto.description
    return out


def _string_dict_to_proto(d: dict[str, Any]) -> _Schema.StringSchema:
    proto = _Schema.StringSchema(title=d.get("title") or "", description=d.get("description") or "")
    if d.get("minLength") is not None:
        proto.min_length = d["minLength"]
    if d.get("maxLength") is not None:
        proto.max_length = d["maxLength"]
    string_format = d.get("format")
    if string_format is not None:
        try:
            proto.format = _FORMAT_TO_PROTO[string_format]
        except KeyError:
            raise ValueError(f"Unsupported string format: {string_format!r}") from None
    if d.get("default") is not None:
        proto.default_value = d["default"]
    return proto


def _string_proto_to_dict(proto: _Schema.StringSchema) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "string", **_labels(proto)}
    if proto.HasField("min_length"):
        out["minLength"] = proto.min_length
    if proto.HasField("max_length"):
        out["maxLength"] = proto.max_length
    string_format = _FORMAT_FROM_PROTO.get(proto.format)
    if string_format is not None:
        out["format"] = string_format
    if proto.HasField("default_value"):
        out["default"] = proto.default_value
    return out


def _number_dict_to_proto(d: dict[str, Any]) -> _Schema.NumberSchema:
    """Convert a number field. The range message that is present records the type: integer or number."""
    proto = _Schema.NumberSchema(title=d.get("title") or "", description=d.get("description") or "")
    is_integer = d.get("type") == "integer"
    limits: Any = proto.integer_range if is_integer else proto.double_range
    # An empty range is still present, so the type survives without limits.
    limits.SetInParent()
    if d.get("minimum") is not None:
        limits.minimum = d["minimum"]
    if d.get("maximum") is not None:
        limits.maximum = d["maximum"]
    if d.get("default") is not None:
        if is_integer:
            proto.default_integer = d["default"]
        else:
            proto.default_number = d["default"]
    return proto


def _number_proto_to_dict(proto: _Schema.NumberSchema) -> dict[str, Any]:
    is_integer = proto.HasField("integer_range")
    limits: Any = proto.integer_range if is_integer else proto.double_range
    out: dict[str, Any] = {"type": "integer" if is_integer else "number", **_labels(proto)}
    if limits.HasField("minimum"):
        out["minimum"] = limits.minimum
    if limits.HasField("maximum"):
        out["maximum"] = limits.maximum
    if is_integer and proto.HasField("default_integer"):
        out["default"] = proto.default_integer
    elif not is_integer and proto.HasField("default_number"):
        out["default"] = proto.default_number
    return convert.integral_floats_to_int(out)


def _boolean_dict_to_proto(d: dict[str, Any]) -> _Schema.BooleanSchema:
    return _Schema.BooleanSchema(
        title=d.get("title") or "",
        description=d.get("description") or "",
        default=bool(d.get("default", False)),
    )


def _boolean_proto_to_dict(proto: _Schema.BooleanSchema) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "boolean", **_labels(proto)}
    # `default` has no presence in the proto: false and absent are the same on the wire.
    if proto.default:
        out["default"] = True
    return out


def _options_to_proto(proto: _Schema.EnumSchema, options: dict[str, Any], titled_key: str) -> None:
    """Fill the values, and the titles when present, from an `enum` list or a titled option list."""
    titled = options.get(titled_key)
    if titled is not None:
        proto.enum_list.extend(option.get("const", "") for option in titled)
        proto.enum_names.extend(option.get("title", "") for option in titled)
    else:
        proto.enum_list.extend(options.get("enum") or [])
        # The legacy form: titles in a parallel `enumNames` list.
        proto.enum_names.extend(options.get("enumNames") or [])


def _options_from_proto(proto: _Schema.EnumSchema, titled_key: str) -> dict[str, Any]:
    if proto.enum_names:
        pairs = zip(proto.enum_list, proto.enum_names, strict=True)
        return {titled_key: [{"const": value, "title": title} for value, title in pairs]}
    return {"type": "string", "enum": list(proto.enum_list)}


def _single_select_dict_to_proto(d: dict[str, Any]) -> _Schema.EnumSchema:
    proto = _Schema.EnumSchema(title=d.get("title") or "", description=d.get("description") or "")
    _options_to_proto(proto, d, "oneOf")
    proto.single_select.SetInParent()
    if d.get("default") is not None:
        proto.single_select.default_item = d["default"]
    return proto


def _multi_select_dict_to_proto(d: dict[str, Any]) -> _Schema.EnumSchema:
    proto = _Schema.EnumSchema(title=d.get("title") or "", description=d.get("description") or "")
    _options_to_proto(proto, d.get("items") or {}, "anyOf")
    proto.multi_select.SetInParent()
    proto.multi_select.default_items.extend(d.get("default") or [])
    if d.get("minItems") is not None:
        proto.multi_select.min_items = d["minItems"]
    if d.get("maxItems") is not None:
        proto.multi_select.max_items = d["maxItems"]
    return proto


def _enum_proto_to_dict(proto: _Schema.EnumSchema) -> dict[str, Any]:
    if proto.HasField("multi_select"):
        out: dict[str, Any] = {"type": "array", **_labels(proto), "items": _options_from_proto(proto, "anyOf")}
        if proto.multi_select.HasField("min_items"):
            out["minItems"] = proto.multi_select.min_items
        if proto.multi_select.HasField("max_items"):
            out["maxItems"] = proto.multi_select.max_items
        if proto.multi_select.default_items:
            out["default"] = list(proto.multi_select.default_items)
        return out

    out = {"type": "string", **_labels(proto), **_options_from_proto(proto, "oneOf")}
    if proto.single_select.HasField("default_item"):
        out["default"] = proto.single_select.default_item
    return out
