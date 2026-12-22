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
Tools of MCP servers for the orchestrator (#2797).

The tenant lists its servers in ``mcp_servers`` of the RAG configuration::

    "mcp_servers": [
        {
            "name": "hr",
            "url": "https://hr.example.com/mcp",
            "headers": {"Authorization": "env:MCP_TOKEN_HR"},
            "tools": ["get_leave_balance"],
            "max_calls_per_turn": 3,
            "timeout_seconds": 10
        }
    ]

- Only the Streamable HTTP transport. A new client per turn: the identity of the request travels
  in the ``X-OpenK9-Tenant`` and ``X-OpenK9-User`` headers (empty for an anonymous user), which
  the configuration cannot override.
- A header value ``env:VAR`` is read from the environment of the module: the credentials stay
  out of the configuration. A variable that is not set drops the header, with a warning naming
  the variable.
- Only the tools of ``tools`` reach the orchestrator, named ``mcp_<server>_<tool>``.
- Every result is a numbered source (:func:`citations.deliver_tool`): «Source [n] — tool(arguments)
  (server)» and the text, which is saved with the chat.
- At most ``max_calls_per_turn`` calls per server and turn, each within ``timeout_seconds``. A
  server that cannot be reached at the start of the turn still offers its allowed tools, whose
  calls answer that the data is not available, as a call that fails or times out does: the
  answer says that the data is not available instead of not finding it.
"""

import asyncio
import json
import os
import time
from typing import Any, Optional

from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from pydantic_ai import RunContext
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool, WrapperToolset

from app.rag.agentic import citations
from app.rag.agentic.contracts import ToolSource
from app.rag.agentic.deps import AgenticDeps
from app.utils.logger import get_logger

logger = get_logger(__name__)

#: Prefix of the names of the MCP tools: tells them from ``discover`` in the saved history.
PREFIX = "mcp_"

#: Characters of a result the orchestrator reads: a larger result is cut.
MAX_RESULT_CHARS = 8000

#: Seconds to open the session of a server. It opens at the start of every turn, before the
#: orchestrator chooses a tool, so a server that never answers would hold the turn for its whole
#: ``timeout_seconds``.
INIT_TIMEOUT_SECONDS = 5

TENANT_HEADER = "X-OpenK9-Tenant"
USER_HEADER = "X-OpenK9-User"
ENV_PREFIX = "env:"

DATA_NOT_AVAILABLE = (
    "Data not available: the {server} system did not answer. This is not a source: say that the "
    "data could not be read."
)
CALL_LIMIT_REACHED = (
    "Call limit reached for the {server} tools in this turn: answer with the data already "
    "returned."
)

MCP_INSTRUCTION = """

External data tools: besides `discover`, you have tools whose names start with `mcp_`. They read
live data from external systems, such as the figures of a person, an account or a record, as
their descriptions say. Their results count as documents: answer from them and cite them.
- When the question asks for data that such a tool reads, call the tool: the documents give the
  rules, the tool gives the data. If `discover` finds nothing for that data, call the tool before
  answering; do not answer "unanswerable" without it.
- Give the tool a self-contained request, in the language of the user.
- A tool result starts with its source number, like this: Source [4] —
  get_balance(employee=12) (hr): cite it as you cite a document. A result that says the data is
  not available is not a source: say that the data could not be read, not that it was not found."""


class McpServer(BaseModel):
    """A server of ``mcp_servers``."""

    name: str = Field(pattern=r"^[A-Za-z0-9]+$", max_length=20)
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    tools: list[str] = Field(min_length=1)
    max_calls_per_turn: int = Field(default=3, ge=1, le=10)
    timeout_seconds: float = Field(default=10, gt=0, le=300)


def servers(rag_configuration: dict) -> list[McpServer]:
    """The valid servers of ``mcp_servers``: one written wrong is skipped with a warning, the
    others stay. With ``bypass_rag`` none: the orchestrator has no tools."""
    if rag_configuration.get("bypass_rag"):
        return []
    valid, names = [], set()
    for entry in rag_configuration.get("mcp_servers") or []:
        try:
            server = McpServer.model_validate(entry)
        except ValidationError as e:
            name = entry.get("name") if isinstance(entry, dict) else None
            fields = ", ".join(".".join(map(str, err["loc"])) for err in e.errors())
            logger.warning(f"[mcp] server {name!r} skipped: invalid {fields}")
            continue
        if server.name in names:
            logger.warning(f"[mcp] server {server.name!r} skipped: name already used")
            continue
        names.add(server.name)
        valid.append(server)
    return valid


def extra_requests(rag_configuration: dict) -> int:
    """Requests of the orchestrator the MCP tools can take in a turn: one round per call."""
    return sum(server.max_calls_per_turn for server in servers(rag_configuration))


def resolved_headers(server: McpServer, deps: AgenticDeps) -> dict[str, str]:
    """The headers of the server, with ``env:VAR`` read from the environment, and the identity
    of the request. No value is logged."""
    headers = {}
    identity = {TENANT_HEADER.lower(), USER_HEADER.lower()}
    for key, value in server.headers.items():
        if key.lower() in identity:
            # header names ignore case: in any spelling the configuration would send a second one
            logger.warning(f"[mcp] {server.name}: header {key} dropped, the identity is the module's")
            continue
        if value.startswith(ENV_PREFIX):
            variable = value[len(ENV_PREFIX) :]
            value = os.environ.get(variable)
            if value is None:
                logger.warning(f"[mcp] {server.name}: {variable} is not set, header {key} dropped")
                continue
        headers[key] = value
    headers[TENANT_HEADER] = deps.tenant_id or ""
    headers[USER_HEADER] = deps.user_id or ""
    return headers


def title_of(tool: str, args: dict) -> str:
    """«tool(arg=value, …)»: the title of a result, composed by the code."""
    rendered = ", ".join(f"{key}={_value(value)}" for key, value in args.items())
    return f"{tool}({rendered})"


def _value(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def result_text(result: Any) -> str:
    """The text of a tool result: a string as it is, structured data as JSON, cut at
    :data:`MAX_RESULT_CHARS`."""
    if isinstance(result, (list, tuple)) and all(isinstance(r, str) for r in result):
        text = "\n".join(result)
    elif isinstance(result, str):
        text = result
    else:
        text = json.dumps(result, ensure_ascii=False, default=str)
    if len(text) > MAX_RESULT_CHARS:
        logger.info(f"[mcp] result of {len(text)} characters cut at {MAX_RESULT_CHARS}")
        text = text[:MAX_RESULT_CHARS]
    return text


#: Arguments of a tool of a server that cannot be reached: any, the call answers anyway.
ANY_ARGUMENTS = TypeAdapter(dict[str, Any])


class ServerTools(WrapperToolset[AgenticDeps]):
    """The allowed tools of a server, with the call limit and timeout of the turn and the result
    delivered as a source. A server that cannot be reached does not fail the turn: its allowed
    tools are still offered, without their arguments, and every call answers that the data is
    not available, so that the answer says so instead of «not found»."""

    def __init__(self, wrapped: AbstractToolset[AgenticDeps], server: McpServer):
        super().__init__(wrapped)
        self.server = server
        self.entered = False
        self.available = False

    async def __aenter__(self):
        try:
            await self.wrapped.__aenter__()
            self.entered = self.available = True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[mcp] {self.server.name} not reachable: {type(e).__name__}")
        return self

    async def __aexit__(self, *args: object) -> Optional[bool]:
        if not self.entered:
            return None
        self.entered = False
        try:
            return await self.wrapped.__aexit__(*args)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[mcp] {self.server.name} closed with {type(e).__name__}")
            return None

    async def get_tools(self, ctx: RunContext[AgenticDeps]):
        if self.available:
            try:
                return await self.wrapped.get_tools(ctx)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[mcp] {self.server.name}: tools not listed: {type(e).__name__}")
                self.available = False
        return {name: self._unavailable(name) for name in self.server.tools}

    def _unavailable(self, name: str) -> ToolsetTool[AgenticDeps]:
        description = f"Reads data from the {self.server.name} system, which is not available now."
        return ToolsetTool(
            toolset=self,
            tool_def=ToolDefinition(
                name=name,
                description=description,
                parameters_json_schema={"type": "object", "additionalProperties": True},
            ),
            max_retries=1,
            args_validator=ANY_ARGUMENTS.validator,
        )

    async def call_tool(self, name: str, tool_args: dict, ctx: RunContext[AgenticDeps], tool):
        from fastmcp.exceptions import ToolError

        deps, server = ctx.deps, self.server
        calls = deps.mcp_calls.get(server.name, 0)
        if calls >= server.max_calls_per_turn:
            logger.info(f"[mcp] {server.name}: limit of {server.max_calls_per_turn} calls reached")
            return CALL_LIMIT_REACHED.format(server=server.name)
        deps.mcp_calls[server.name] = calls + 1
        if not self.available:
            logger.info(f"[mcp] {server.name}.{name}: server not available")
            return DATA_NOT_AVAILABLE.format(server=server.name)
        started = time.monotonic()
        try:
            result = await asyncio.wait_for(
                self.wrapped.call_tool(name, tool_args, ctx, tool), server.timeout_seconds
            )
        except ToolError as e:
            # the error of the tool, for instance an argument it does not accept: the model reads it
            logger.info(f"[mcp] {server.name}.{name}: tool error")
            return f"Tool error: {e}"
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[mcp] {server.name}.{name} failed: {type(e).__name__}")
            return DATA_NOT_AVAILABLE.format(server=server.name)
        text = result_text(result)
        title = title_of(name, tool_args)
        key = f"{server.name}/{name}:{json.dumps(tool_args, sort_keys=True, default=str)}"
        ordinal = citations.deliver_tool(deps, key, title, text)
        logger.info(
            f"[mcp] {server.name}.{name} -> source [{ordinal}] "
            f"in {time.monotonic() - started:.2f}s"
        )
        return ToolSource(source=ordinal, title=title, server=server.name, content=text).render()


def toolsets(deps: AgenticDeps) -> list[AbstractToolset[AgenticDeps]]:
    """The toolsets of the MCP servers of the tenant for this turn."""
    built = []
    for server in servers(deps.rag_configuration):
        allowed = set(server.tools)
        client = MCPToolset(
            server.url,
            headers=resolved_headers(server, deps),
            tool_error_behavior="error",
            init_timeout=min(server.timeout_seconds, INIT_TIMEOUT_SECONDS),
            read_timeout=server.timeout_seconds,
        )
        allowed_tools = client.filtered(lambda ctx, tool, allowed=allowed: tool.name in allowed)
        built.append(ServerTools(allowed_tools, server).prefixed(f"{PREFIX}{server.name}"))
    return built
