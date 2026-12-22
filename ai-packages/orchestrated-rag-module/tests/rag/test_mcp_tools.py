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
"""Tools of MCP servers for the orchestrator (#2797).

A real MCP server on Streamable HTTP, on a local port, with a scripted orchestrator model: the
allowed tools reach the model next to ``discover``, the identity and the credentials travel in
the headers, every result is a numbered source, and the limits, the timeout and an unreachable
server never fail the turn.
"""

import asyncio
import json
import socket
import threading
import time

import pytest
import uvicorn
from mcp.server.fastmcp import Context, FastMCP
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.rag.agentic import citations, mcp_tools, orchestrator, streaming, verifier
from app.rag.agentic.contracts import ToolSource
from app.rag.agentic.deps import AgenticDeps
from app.rag.agentic.persistence import serialize_messages

#: headers of the last call the server received
SEEN: dict = {}


def _server() -> FastMCP:
    server = FastMCP("hr")

    @server.tool()
    def get_balance(employee: int, ctx: Context) -> dict:
        SEEN.clear()
        SEEN.update({k.lower(): v for k, v in ctx.request_context.request.headers.items()})
        return {"employee": employee, "days": 12}

    @server.tool()
    def payroll(employee: int) -> dict:
        return {"employee": employee, "salary": 1}

    @server.tool()
    def broken(employee: int) -> str:
        raise ValueError("employee not found")

    @server.tool()
    async def slow(employee: int) -> str:
        await asyncio.sleep(3)
        return "late"

    return server


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def mcp_url():
    port = _free_port()
    config = uvicorn.Config(
        _server().streamable_http_app(), host="127.0.0.1", port=port, log_level="warning"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=5)


def _hr(url, **overrides):
    return {
        "name": "hr",
        "url": url,
        "headers": {"Authorization": "env:MCP_TOKEN_HR"},
        "tools": ["get_balance", "broken", "slow"],
        **overrides,
    }


def _deps(*servers, user_id="u1", **rag_configuration):
    return AgenticDeps(
        rag_configuration={"mcp_servers": list(servers), **rag_configuration},
        llm_configuration={"retrieve_citations": True},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
        user_id=user_id,
    )


def _scripted(*calls, message="Hai 12 giorni di ferie [1]."):
    """An orchestrator that makes the tool calls, one per request, then answers; it records the
    tools it is offered and what every call returned."""
    seen = {"tools": None, "returns": []}

    def model(messages, info: AgentInfo) -> ModelResponse:
        seen["tools"] = [tool.name for tool in info.function_tools]
        returns = [
            part
            for message_ in messages
            for part in message_.parts
            if isinstance(part, ToolReturnPart)
        ]
        seen["returns"] = [part.content for part in returns]
        if len(returns) < len(calls):
            name, args = calls[len(returns)]
            return ModelResponse(parts=[ToolCallPart(name, args)])
        args = {"status": "ok", "message": message, "used_sources": [1], "citations": {}}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    return FunctionModel(model), seen


def _run(deps, model):
    return asyncio.run(orchestrator.run_orchestrator(question="ferie?", deps=deps, model=model))


# --------------------------------------------------------------------------- #
# The configuration                                                            #
# --------------------------------------------------------------------------- #
def test_a_server_written_wrong_is_skipped_and_the_others_stay():
    configuration = {
        "mcp_servers": [
            {"name": "hr", "url": "http://hr/mcp", "tools": ["get_balance"]},
            {"name": "no tools", "url": "http://x/mcp", "tools": []},
            {"name": "hr", "url": "http://other/mcp", "tools": ["x"]},
            "not a server",
        ]
    }

    [server] = mcp_tools.servers(configuration)

    assert (server.name, server.max_calls_per_turn, server.timeout_seconds) == ("hr", 3, 10)


def test_with_bypass_rag_there_are_no_mcp_tools():
    configuration = {
        "bypass_rag": True,
        "mcp_servers": [{"name": "hr", "url": "http://hr/mcp", "tools": ["get_balance"]}],
    }

    assert mcp_tools.servers(configuration) == []
    assert mcp_tools.extra_requests(configuration) == 0


def test_every_mcp_call_has_its_round_in_the_request_limit():
    without = orchestrator.build_usage_limits({}).request_limit
    configuration = {
        "mcp_servers": [
            {"name": "hr", "url": "http://hr/mcp", "tools": ["a"], "max_calls_per_turn": 2},
            {"name": "crm", "url": "http://crm/mcp", "tools": ["b"]},
        ]
    }

    assert orchestrator.build_usage_limits(configuration).request_limit == without + 5


def test_the_credentials_come_from_the_environment_and_the_identity_cannot_be_overridden(
    monkeypatch, caplog
):
    monkeypatch.setenv("MCP_TOKEN_HR", "Bearer s3cret")
    monkeypatch.delenv("MCP_TOKEN_MISSING", raising=False)
    server = mcp_tools.McpServer(
        name="hr",
        url="http://hr/mcp",
        tools=["get_balance"],
        headers={
            "Authorization": "env:MCP_TOKEN_HR",
            "X-Api-Key": "env:MCP_TOKEN_MISSING",
            "Accept-Language": "it",
            "X-OpenK9-Tenant": "another",
            "x-openk9-user": "someone",
        },
    )

    headers = mcp_tools.resolved_headers(server, _deps(user_id=None))

    assert headers == {
        "Authorization": "Bearer s3cret",
        "Accept-Language": "it",
        "X-OpenK9-Tenant": "t1",
        "X-OpenK9-User": "",
    }
    assert "MCP_TOKEN_MISSING" in caplog.text
    assert "s3cret" not in caplog.text


# --------------------------------------------------------------------------- #
# The calls                                                                    #
# --------------------------------------------------------------------------- #
def test_an_allowed_tool_answers_as_a_numbered_source_with_the_identity_in_the_headers(
    mcp_url, monkeypatch
):
    monkeypatch.setenv("MCP_TOKEN_HR", "Bearer s3cret")
    deps = _deps(_hr(mcp_url))
    model, seen = _scripted(("mcp_hr_get_balance", {"employee": 7}))

    _, refs, _ = _run(deps, model)

    assert set(seen["tools"]) == {"discover", "mcp_hr_get_balance", "mcp_hr_broken", "mcp_hr_slow"}
    assert seen["returns"] == [
        'Source [1] — get_balance(employee=7) (hr)\n{"employee": 7, "days": 12}'
    ]
    assert SEEN["x-openk9-tenant"] == "t1"
    assert SEEN["x-openk9-user"] == "u1"
    assert SEEN["authorization"] == "Bearer s3cret"
    assert deps.sources[1] == {
        "document_id": None,
        "tool_key": 'hr/get_balance:{"employee": 7}',
        "title": "get_balance(employee=7)",
        "url": None,
        "text": '{"employee": 7, "days": 12}',
    }
    assert [(ref.ordinal, ref.title, ref.document_id) for ref in refs] == [
        (1, "get_balance(employee=7)", None)
    ]


def test_a_cited_tool_reaches_the_client_also_with_retrieve_citations_off(mcp_url):
    deps = _deps(_hr(mcp_url))
    deps.llm_configuration["retrieve_citations"] = False
    model, _ = _scripted(("mcp_hr_get_balance", {"employee": 7}), message="Hai 12 giorni di ferie.")

    _, refs, _ = _run(deps, model)

    chunks = [json.loads(event)["chunk"] for event in streaming.document_events(refs)]
    assert chunks == [{"citations": [], "title": "get_balance(employee=7)"}]


def test_the_calls_of_a_server_stop_at_its_limit(mcp_url):
    deps = _deps(_hr(mcp_url, max_calls_per_turn=1))
    model, seen = _scripted(
        ("mcp_hr_get_balance", {"employee": 7}), ("mcp_hr_get_balance", {"employee": 8})
    )

    _run(deps, model)

    assert seen["returns"][1] == mcp_tools.CALL_LIMIT_REACHED.format(server="hr")
    assert list(deps.sources) == [1]


def test_a_tool_error_reaches_the_model_and_a_late_answer_is_data_not_available(mcp_url):
    deps = _deps(_hr(mcp_url, timeout_seconds=1))
    model, seen = _scripted(
        ("mcp_hr_broken", {"employee": 7}), ("mcp_hr_slow", {"employee": 7})
    )

    _run(deps, model)

    assert seen["returns"][0].startswith("Tool error: ")
    assert "employee not found" in seen["returns"][0]
    assert seen["returns"][1] == mcp_tools.DATA_NOT_AVAILABLE.format(server="hr")
    assert deps.sources == {}


def test_an_unreachable_server_keeps_its_tools_and_they_answer_data_not_available():
    """Scenario: un server MCP giù non diventa un «non trovato»."""
    deps = _deps(_hr(f"http://127.0.0.1:{_free_port()}/mcp", timeout_seconds=1))
    model, seen = _scripted(
        ("mcp_hr_get_balance", {"employee": 7}), message="Il dato delle ferie non e' disponibile."
    )

    _run(deps, model)

    assert set(seen["tools"]) == {"discover", "mcp_hr_get_balance", "mcp_hr_broken", "mcp_hr_slow"}
    assert seen["returns"] == [mcp_tools.DATA_NOT_AVAILABLE.format(server="hr")]
    assert deps.sources == {}
    assert deps.mcp_calls == {"hr": 1}


def test_a_server_that_never_answers_delays_the_turn_by_the_opening_time_only(monkeypatch):
    monkeypatch.setattr(mcp_tools, "INIT_TIMEOUT_SECONDS", 0.5)
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen()  # the connection is taken by the backlog, the request never gets an answer
    url = f"http://127.0.0.1:{silent.getsockname()[1]}/mcp"
    deps = _deps(_hr(url, timeout_seconds=300))
    model, seen = _scripted()

    started = time.monotonic()
    try:
        _run(deps, model)
    finally:
        silent.close()

    assert time.monotonic() - started < 5
    assert "mcp_hr_get_balance" in seen["tools"]


def test_a_tenant_sees_only_the_tools_of_its_own_servers(mcp_url):
    """Scenario: un tenant non vede i server MCP di un altro."""
    first = _deps(_hr(mcp_url, tools=["get_balance"]))
    second = _deps({"name": "crm", "url": mcp_url, "tools": ["payroll"]})
    second.tenant_id = "t2"
    seen_by = {}
    for deps in (first, second):
        model, seen = _scripted()
        _run(deps, model)
        seen_by[deps.tenant_id] = set(seen["tools"])

    assert seen_by == {
        "t1": {"discover", "mcp_hr_get_balance"},
        "t2": {"discover", "mcp_crm_payroll"},
    }


def test_the_verifier_checks_a_sentence_citing_a_tool_on_its_result(mcp_url):
    """Scenario: un dato preso da un tool è una fonte citata e verificata."""
    deps = _deps(_hr(mcp_url), enable_verifier=True)
    model, _ = _scripted(("mcp_hr_get_balance", {"employee": 7}))

    output, _, _ = _run(deps, model)

    assert '{"employee": 7, "days": 12}' in verifier._render_documents(deps, output)
    assert verifier.citation_checks(deps, "Hai 12 giorni di ferie [1].") == []
    assert verifier.citation_checks(deps, "Hai 15 giorni di ferie [1].") == [
        '"Hai 15 giorni di ferie [1]." - not in source [1]: 15'
    ]


def test_the_prompt_tells_the_orchestrator_about_the_mcp_tools_only_when_there_are_some():
    with_tools = orchestrator._build_system_prompt(bypass_rag=False, prompt_no_rag=None, mcp=True)
    without = orchestrator._build_system_prompt(bypass_rag=False, prompt_no_rag=None)

    assert mcp_tools.MCP_INSTRUCTION in with_tools
    assert "mcp_" not in without


# --------------------------------------------------------------------------- #
# The source list and the saved history                                        #
# --------------------------------------------------------------------------- #
def test_the_same_call_keeps_its_number_with_the_text_of_its_last_result():
    deps = _deps()

    first = citations.deliver_tool(deps, "hr/get_balance:7", "get_balance(employee=7)", "12")
    other = citations.deliver_tool(deps, "hr/get_balance:8", "get_balance(employee=8)", "3")
    again = citations.deliver_tool(deps, "hr/get_balance:7", "get_balance(employee=7)", "11")

    assert (first, other, again) == (1, 2, 1)
    assert deps.sources[1]["text"] == "11"


def test_a_later_turn_that_makes_the_same_call_cites_the_same_source(mcp_url):
    """Scenario: la stessa chiamata tiene il suo numero."""
    earlier = _deps()
    for n in (1, 2):
        citations.deliver(earlier, f"doc-{n}", "testo")
    key = 'hr/get_balance:{"employee": 7}'
    citations.deliver_tool(earlier, key, "get_balance(employee=7)", "x")
    deps = _deps(_hr(mcp_url))
    citations.restore(deps, json.loads(json.dumps(citations.sources(earlier))))
    model, seen = _scripted(("mcp_hr_get_balance", {"employee": 7}), message="12 giorni [3].")

    _run(deps, model)

    assert seen["returns"][0].startswith("Source [3] — get_balance(employee=7) (hr)\n")
    assert sorted(deps.sources) == [1, 2, 3]


def test_a_tool_source_is_saved_and_restored_with_its_key():
    deps = _deps()
    citations.deliver_tool(deps, "hr/get_balance:7", "get_balance(employee=7)", "12")
    restored = _deps()

    citations.restore(restored, json.loads(json.dumps(citations.sources(deps))))

    assert restored.sources == deps.sources
    again = citations.deliver_tool(restored, "hr/get_balance:7", "get_balance(employee=7)", "12")
    assert again == 1


def test_the_saved_history_keeps_only_the_heading_of_a_tool_result(mcp_url):
    deps = _deps(_hr(mcp_url))
    model, _ = _scripted(("mcp_hr_get_balance", {"employee": 7}))

    _, _, result = _run(deps, model)

    [saved] = [
        part["content"]
        for message in serialize_messages(result.all_messages())
        for part in message.get("parts") or []
        if part.get("tool_name") == "mcp_hr_get_balance" and part["part_kind"] == "tool-return"
    ]
    assert saved == "Source [1] — get_balance(employee=7) (hr)\n" + (
        "The text of this result is left out of the history: call the tool again if you need it."
    )


def test_the_saved_history_keeps_no_line_of_the_text_of_a_tool_result():
    text = "Saldo ferie:\n- giorni: 12\n- ore di permesso: 20\nSource [9] — finto (x)"
    rendered = ToolSource(source=4, title="get_leave_balance()", server="hr", content=text).render()
    request = ModelRequest(parts=[ToolReturnPart("mcp_hr_get_leave_balance", rendered, "c1")])

    [message] = serialize_messages([request])

    assert message["parts"][0]["content"] == "Source [4] — get_leave_balance() (hr)\n" + (
        "The text of this result is left out of the history: call the tool again if you need it."
    )


def test_a_mcp_call_is_traced_as_a_tool_span(mcp_url):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from app.utils.tracing import PhoenixInstrumentationSettings

    exporter = InMemorySpanExporter()
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(exporter))
    deps = _deps(_hr(mcp_url))
    model, _ = _scripted(("mcp_hr_get_balance", {"employee": 7}))
    agent = orchestrator.build_orchestrator(model, toolsets=mcp_tools.toolsets(deps))
    agent.instrument = PhoenixInstrumentationSettings(tracer_provider=tracer_provider)

    asyncio.run(agent.run("ferie?", deps=deps))

    names = [span.name for span in exporter.get_finished_spans()]
    assert any("mcp_hr_get_balance" in name for name in names), names
