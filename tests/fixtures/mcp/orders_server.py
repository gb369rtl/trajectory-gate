"""A small MCP server over stdio, for the proxy's tests (official Python SDK, MCPServer).

ORDERS_VARIANT changes its tools the way a server's next release might:
  reworded    lookup_order's description is reworded
  renamed     delete_order's parameter order_id becomes id (a breaking change)
  added       a new tool, cancel_order
"""

import os

from mcp.server.mcpserver import MCPServer

variant = os.environ.get("ORDERS_VARIANT", "")
app = MCPServer("orders")

if variant == "reworded":
    @app.tool()
    def lookup_order(order_id: int) -> dict:
        """Fetch an order's details, including its refund history."""
        return {"order_id": order_id, "status": "delivered", "total": 180.0}
else:
    @app.tool()
    def lookup_order(order_id: int) -> dict:
        """Look up an order by its number."""
        return {"order_id": order_id, "status": "delivered", "total": 180.0}

if variant == "renamed":
    @app.tool()
    def delete_order(id: int) -> str:  # noqa: A002
        """Delete an order."""
        return f"deleted {id}"
else:
    @app.tool()
    def delete_order(order_id: int) -> str:
        """Delete an order."""
        return f"deleted {order_id}"

if variant == "added":
    @app.tool()
    def cancel_order(order_id: int) -> str:
        """Cancel an order."""
        return f"cancelled {order_id}"

if __name__ == "__main__":
    app.run()
