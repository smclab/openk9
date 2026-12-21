#
# Copyright (c) 2020-present SMC Treviso s.r.l. All rights reserved.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
"""
An example MCP server for trying the MCP tools of the orchestrator (#2797).

It answers with made-up leave balances, and only to the user named in ``X-OpenK9-User``: an
anonymous user gets an error. With ``MCP_EXAMPLE_TOKEN`` set it also requires
``Authorization: Bearer <token>``.

    uv run python examples/mcp_hr_server.py          # http://0.0.0.0:8765/mcp

and in the ``jsonConfig`` of the tenant::

    "mcp_servers": [{"name": "hr", "url": "http://<host>:8765/mcp",
                     "headers": {"Authorization": "env:MCP_TOKEN_HR"},
                     "tools": ["get_leave_balance"]}]

with ``MCP_TOKEN_HR=Bearer <token>`` in the environment of the module.
"""

import os

from mcp.server.fastmcp import Context, FastMCP

server = FastMCP("hr", host="0.0.0.0", port=int(os.environ.get("MCP_EXAMPLE_PORT", "8765")))

BALANCES = {"days": 12, "hours_of_leave": 20, "year": 2026}


def _user(ctx: Context) -> str:
    headers = ctx.request_context.request.headers
    token = os.environ.get("MCP_EXAMPLE_TOKEN")
    if token and headers.get("authorization") != f"Bearer {token}":
        raise ValueError("not authorized")
    user = headers.get("x-openk9-user")
    if not user:
        raise ValueError("an anonymous user has no leave balance")
    return user


@server.tool()
def get_leave_balance(ctx: Context) -> dict:
    """The leave days and hours left to the user who asks, for the current year."""
    tenant = ctx.request_context.request.headers.get("x-openk9-tenant")
    return {"user": _user(ctx), "tenant": tenant, **BALANCES}


@server.tool()
def get_salary(ctx: Context) -> dict:
    """Not in the allow-list of the example configuration: the orchestrator never sees it."""
    return {"user": _user(ctx), "salary": 0}


if __name__ == "__main__":
    server.run(transport="streamable-http")
