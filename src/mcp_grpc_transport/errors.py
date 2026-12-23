"""Error mapping between MCP and gRPC.

The forward map (MCP code -> gRPC StatusCode) is many-to-one (PARSE_ERROR,
INVALID_REQUEST and INVALID_PARAMS all map to INVALID_ARGUMENT). To preserve
fidelity on the return trip we attach the original MCP code in trailing
metadata under MCP_CODE_METADATA_KEY and read it back on the client.
"""

import json
import logging
from typing import Any

import grpc
from mcp import types as mcp_types
from mcp.shared.exceptions import MCPError
from pydantic import ValidationError

logger = logging.getLogger(__name__)

MCP_CODE_METADATA_KEY = "mcp-error-code"

# Trailing metadata key for the JSON text of the MCP error `data`. The `-bin`
# suffix makes gRPC carry the value as bytes.
MCP_DATA_METADATA_KEY = "mcp-error-data-bin"

# gRPC limits the total metadata size (8 KiB by default), so larger error data is not sent.
MAX_ERROR_DATA_BYTES = 4096

# Messages for errors whose original text must stay on the server.
INTERNAL_ERROR_MESSAGE = "Internal server error"
INVALID_PARAMS_MESSAGE = "Invalid request parameters"

# The gRPC status is for gRPC tools (logs, metrics, retry policies). The MCP
# client reads the exact MCP code from trailing metadata.
MCP_TO_GRPC_CODE_MAP: dict[int, grpc.StatusCode] = {
    mcp_types.PARSE_ERROR: grpc.StatusCode.INVALID_ARGUMENT,
    mcp_types.INVALID_REQUEST: grpc.StatusCode.INVALID_ARGUMENT,
    mcp_types.METHOD_NOT_FOUND: grpc.StatusCode.UNIMPLEMENTED,
    mcp_types.INVALID_PARAMS: grpc.StatusCode.INVALID_ARGUMENT,
    mcp_types.INTERNAL_ERROR: grpc.StatusCode.INTERNAL,
    mcp_types.HEADER_MISMATCH: grpc.StatusCode.INVALID_ARGUMENT,
    mcp_types.MISSING_REQUIRED_CLIENT_CAPABILITY: grpc.StatusCode.FAILED_PRECONDITION,
    mcp_types.UNSUPPORTED_PROTOCOL_VERSION: grpc.StatusCode.UNIMPLEMENTED,
    mcp_types.REQUEST_TIMEOUT: grpc.StatusCode.DEADLINE_EXCEEDED,
    mcp_types.CONNECTION_CLOSED: grpc.StatusCode.UNAVAILABLE,
}

GRPC_TO_MCP_CODE_MAP: dict[grpc.StatusCode, int] = {
    grpc.StatusCode.INVALID_ARGUMENT: mcp_types.INVALID_PARAMS,
    grpc.StatusCode.UNIMPLEMENTED: mcp_types.METHOD_NOT_FOUND,
    grpc.StatusCode.INTERNAL: mcp_types.INTERNAL_ERROR,
    grpc.StatusCode.UNAVAILABLE: mcp_types.INTERNAL_ERROR,
    grpc.StatusCode.NOT_FOUND: mcp_types.INVALID_REQUEST,
    grpc.StatusCode.DEADLINE_EXCEEDED: mcp_types.REQUEST_TIMEOUT,
}


def mcp_error_to_grpc_status(
    error: MCPError,
) -> tuple[grpc.StatusCode, str, tuple[tuple[str, str | bytes], ...]]:
    """Maps an MCPError to (gRPC StatusCode, details, trailing_metadata).

    The trailing metadata carries the parts of the MCP error that a gRPC
    status cannot: the original MCP code (several MCP codes share one gRPC
    status) and the error `data` as JSON.
    """
    code = error.error.code
    message = error.error.message
    grpc_code = MCP_TO_GRPC_CODE_MAP.get(code, grpc.StatusCode.INTERNAL)
    metadata: list[tuple[str, str | bytes]] = [(MCP_CODE_METADATA_KEY, str(code))]
    encoded_data = _encode_error_data(error.error.data)
    if encoded_data is not None:
        metadata.append((MCP_DATA_METADATA_KEY, encoded_data))
    return grpc_code, message, tuple(metadata)


def _encode_error_data(data: Any) -> bytes | None:
    """Encode error `data` for trailing metadata, or return None when it cannot be sent."""
    if data is None:
        return None
    try:
        encoded = json.dumps(data, separators=(",", ":")).encode()
    except (TypeError, ValueError):
        logger.warning("MCP error data is not JSON; the client receives the error without data")
        return None
    if len(encoded) > MAX_ERROR_DATA_BYTES:
        logger.warning(
            "MCP error data has %d bytes, more than the limit of %d; the client receives the error without data",
            len(encoded),
            MAX_ERROR_DATA_BYTES,
        )
        return None
    return encoded


def _metadata_value(grpc_error: grpc.aio.AioRpcError, key: str) -> str | bytes | None:
    """Return the value of one trailing metadata key, if present."""
    for entry in grpc_error.trailing_metadata() or ():
        # gRPC metadata entries can be (key, value) tuples or Metadatum objects.
        entry_key = entry[0] if isinstance(entry, tuple) else getattr(entry, "key", None)
        if entry_key == key:
            return entry[1] if isinstance(entry, tuple) else getattr(entry, "value", None)
    return None


def _mcp_code_from_metadata(grpc_error: grpc.aio.AioRpcError) -> int | None:
    """Extract the original MCP code from trailing metadata, if present."""
    value = _metadata_value(grpc_error, MCP_CODE_METADATA_KEY)
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        logger.warning("Invalid %s metadata value: %r", MCP_CODE_METADATA_KEY, value)
        return None


def _mcp_data_from_metadata(grpc_error: grpc.aio.AioRpcError) -> Any:
    """Extract the MCP error `data` from trailing metadata; None when absent or malformed."""
    value = _metadata_value(grpc_error, MCP_DATA_METADATA_KEY)
    if value is None:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        logger.warning("Invalid %s metadata value; the error has no data", MCP_DATA_METADATA_KEY)
        return None


def grpc_error_to_mcp_error(
    grpc_error: grpc.aio.AioRpcError,
    error_msg_prefix: str = "",
) -> MCPError:
    """Converts a gRPC AioRpcError to an MCPError.

    When the trailing metadata carries an MCP code, the server sent an MCP
    error: the result has that code, the unchanged message, and the data.
    Without an MCP code the failure comes from gRPC itself (for example an
    unreachable server or a deadline): the code comes from
    GRPC_TO_MCP_CODE_MAP and the message gets `error_msg_prefix`.
    """
    details = grpc_error.details() or ""
    mcp_code = _mcp_code_from_metadata(grpc_error)
    if mcp_code is not None:
        return MCPError(code=mcp_code, message=details, data=_mcp_data_from_metadata(grpc_error))

    mcp_code = GRPC_TO_MCP_CODE_MAP.get(grpc_error.code(), mcp_types.INTERNAL_ERROR)
    message = f"{error_msg_prefix}: {details}" if error_msg_prefix else details
    return MCPError(code=mcp_code, message=message)


def exception_to_mcp_error(error: Exception) -> MCPError:
    """Converts an exception from the server handler chain to the MCPError for the wire.

    Only an `MCPError` carries text that is meant for the client. A pydantic
    `ValidationError` becomes INVALID_PARAMS without the pydantic text, and
    every other exception becomes a generic INTERNAL_ERROR, so that internal
    details of the server do not reach the client. The caller logs the
    original exception.
    """
    if isinstance(error, MCPError):
        return error

    if isinstance(error, ValidationError):
        return MCPError(code=mcp_types.INVALID_PARAMS, message=INVALID_PARAMS_MESSAGE)

    return MCPError(code=mcp_types.INTERNAL_ERROR, message=INTERNAL_ERROR_MESSAGE)
