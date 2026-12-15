"""Tests for the multi round-trip request inputs: inputRequests and inputResponses."""

from absl.testing import absltest

from mcp_grpc_transport import methods


def _result_round_trip(input_requests: dict) -> dict:
    """Send an `input_required` result through the tools/call converters and return `inputRequests`."""
    result = {"resultType": "input_required", "inputRequests": input_requests}
    binding = methods.CALL_TOOL
    return binding.response_to_result(binding.result_to_response(result))["inputRequests"]


def _params_round_trip(input_responses: dict) -> dict:
    """Send a retry through the tools/call converters and return `inputResponses`."""
    params = {"name": "t", "inputResponses": input_responses}
    binding = methods.CALL_TOOL
    return binding.request_to_params(binding.params_to_request(params))["inputResponses"]


def _form(properties: dict, required: list[str] | None = None) -> dict:
    schema: dict = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return {"method": "elicitation/create", "params": {"mode": "form", "message": "Fill in", "requestedSchema": schema}}


class ElicitationRequestTest(absltest.TestCase):

    def test_form_round_trip_for_each_field_type(self):
        properties = {
            "email": {
                "type": "string",
                "title": "Email",
                "description": "Work address",
                "minLength": 3,
                "maxLength": 80,
                "format": "email",
                "default": "a@example.com",
            },
            "plain": {"type": "string"},
            "age": {"type": "integer", "minimum": 0, "maximum": 150, "default": 30},
            "count": {"type": "integer"},
            "ratio": {"type": "number", "minimum": 0.5, "default": 1.5},
            "confirmed": {"type": "boolean", "title": "Confirm", "default": True},
            "color": {"type": "string", "enum": ["red", "green"], "default": "red"},
            "size": {"type": "string", "oneOf": [{"const": "s", "title": "Small"}, {"const": "l", "title": "Large"}]},
            "tags": {
                "type": "array",
                "minItems": 1,
                "maxItems": 2,
                "items": {"type": "string", "enum": ["a", "b"]},
                "default": ["a"],
            },
            "languages": {"type": "array", "items": {"anyOf": [{"const": "py", "title": "Python"}]}},
        }
        requests = {"profile": _form(properties, required=["email", "age"])}

        self.assertEqual(_result_round_trip(requests), requests)

    def test_url_mode_round_trip(self):
        requests = {
            "login": {
                "method": "elicitation/create",
                "params": {
                    "mode": "url",
                    "message": "Sign in",
                    "url": "https://example.com/login",
                    "elicitationId": "e1",
                },
            }
        }
        self.assertEqual(_result_round_trip(requests), requests)

    def test_legacy_enum_names_read_as_titled_options(self):
        requests = {"q": _form({"level": {"type": "string", "enum": ["lo", "hi"], "enumNames": ["Low", "High"]}})}

        level = _result_round_trip(requests)["q"]["params"]["requestedSchema"]["properties"]["level"]

        self.assertEqual(
            level,
            {"type": "string", "oneOf": [{"const": "lo", "title": "Low"}, {"const": "hi", "title": "High"}]},
        )

    def test_boolean_default_false_reads_as_no_default(self):
        """The proto `BooleanSchema.default` has no presence."""
        requests = {"q": _form({"ok": {"type": "boolean", "default": False}})}

        ok = _result_round_trip(requests)["q"]["params"]["requestedSchema"]["properties"]["ok"]

        self.assertEqual(ok, {"type": "boolean"})

    def test_unsupported_input_request_method_raises(self):
        with self.assertRaisesRegex(ValueError, "Unsupported input request method"):
            _result_round_trip({"q": {"method": "vendor/custom", "params": {}}})


class ElicitationResponseTest(absltest.TestCase):

    def test_round_trip_for_each_action(self):
        responses = {
            "accepted": {"action": "accept", "content": {"email": "a@example.com", "age": 30, "tags": ["a", "b"]}},
            "declined": {"action": "decline"},
            "cancelled": {"action": "cancel"},
        }
        self.assertEqual(_params_round_trip(responses), responses)



class SamplingAndRootsTest(absltest.TestCase):

    def test_sampling_request_round_trip(self):
        requests = {
            "summarize": {
                "method": "sampling/createMessage",
                "params": {
                    "messages": [
                        {"role": "user", "content": {"type": "text", "text": "Summarize this"}},
                        {"role": "assistant", "content": {"type": "image", "data": "aGk=", "mimeType": "image/png"}},
                    ],
                    "modelPreferences": {"hints": [{"name": "small"}], "speedPriority": 0.8, "costPriority": 0.2},
                    "systemPrompt": "Be brief",
                    "includeContext": "thisServer",
                    "temperature": 0.7,
                    "maxTokens": 256,
                    "stopSequences": ["END"],
                },
            }
        }
        self.assertEqual(_result_round_trip(requests), requests)

    def test_sampling_request_with_tools_raises(self):
        params = {"messages": [], "maxTokens": 1, "tools": [{"name": "t", "inputSchema": {"type": "object"}}]}
        with self.assertRaisesRegex(ValueError, "with tools cannot be sent"):
            _result_round_trip({"q": {"method": "sampling/createMessage", "params": params}})

    def test_roots_request_round_trip(self):
        requests = {"roots": {"method": "roots/list"}}
        self.assertEqual(_result_round_trip(requests), requests)

    def test_sampling_and_roots_response_round_trip(self):
        responses = {
            "summarize": {
                "role": "assistant",
                "content": {"type": "text", "text": "Short summary"},
                "model": "small-1",
                "stopReason": "endTurn",
            },
            "roots": {"roots": [{"uri": "file:///repo", "name": "Repository"}, {"uri": "file:///tmp"}]},
        }
        self.assertEqual(_params_round_trip(responses), responses)


if __name__ == "__main__":
    absltest.main()
