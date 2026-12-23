"""MCP gRPC server example that authenticates each call with gRPC metadata.

The token is a fixed text to keep the example short. In production, use TLS
(`credentials=grpc.ssl_server_credentials(...)`) and a real token check.
"""

import asyncio

import grpc
from mcp.server.mcpserver import Context, MCPServer

from mcp_grpc_transport import McpGrpcServer

TOKEN = "example-token"

mcp = MCPServer("auth-server")


class TokenInterceptor(grpc.aio.ServerInterceptor):
    """Refuse each call that does not carry `authorization: Bearer <TOKEN>`."""

    async def intercept_service(self, continuation, handler_call_details):
        metadata = dict(handler_call_details.invocation_metadata)
        if metadata.get("authorization") == f"Bearer {TOKEN}":
            return await continuation(handler_call_details)
        return grpc.unary_unary_rpc_method_handler(self._refuse)

    @staticmethod
    async def _refuse(request, context):
        await context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid or missing token")


# A handler reads the gRPC metadata of its call from the request context.
@mcp.tool()
async def show_tenant(ctx: Context) -> str:
    """Return the tenant that the caller sent in the `x-tenant` metadata entry."""
    grpc_request = ctx.request_context.request
    return f"tenant={grpc_request.headers.get('x-tenant', 'none')}"


async def main(address: str = "localhost:50054") -> None:
    async with McpGrpcServer(mcp, address=address, interceptors=[TokenInterceptor()]) as app:
        print(f"MCP gRPC Auth Server running at {address}")
        print("Press Ctrl+C to stop.")
        await app.wait_for_termination()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nStopping server...")
