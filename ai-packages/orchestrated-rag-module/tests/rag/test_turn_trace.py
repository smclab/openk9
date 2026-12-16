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
"""One turn, one trace.

Every turn opens a root span, ``orchestrated_rag_turn``, before it does anything and keeps it
current until it ends: the runs of the agents of the turn become its children, so Phoenix shows
the turn as one trace, filtered by chat (the session) and user. The root carries the error of a
failed turn, closes when the client goes away, and keeps the ``output.value`` the offline
evaluation reads back.
"""

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.instrumented import InstrumentationSettings
from pydantic_ai.profiles import ModelProfile

from app.rag import evaluations
from app.rag.agentic import entrypoint

QUERY = "Chi e' il RUP?"
ANSWER = "Non ho trovato il RUP nei documenti."


@pytest.fixture
def spans(monkeypatch):
    """Tracing on, as ``server.py`` turns it on: the turn and every agent on one provider."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(evaluations.trace, "get_tracer", provider.get_tracer)
    Agent.instrument_all(InstrumentationSettings(tracer_provider=provider))
    yield exporter
    Agent.instrument_all(False)


def _is_orchestrator(info: AgentInfo) -> bool:
    return any(tool.name == "discover" for tool in info.function_tools)


OUTPUT_ARGS = json.dumps({"status": "unanswerable", "message": ANSWER, "used_document_ids": []})


def _model(fail=False, error="model down"):
    """The orchestrator delegates one Discovery, which finds nothing; the title is text."""

    def function(messages, info: AgentInfo) -> ModelResponse:
        if fail:
            raise RuntimeError(error)
        if any("Unanswerable" in tool.name for tool in info.output_tools):
            unanswerable = next(t for t in info.output_tools if "Unanswerable" in t.name)
            return ModelResponse(parts=[ToolCallPart(unanswerable.name, {"reason": "nulla"})])
        return ModelResponse(parts=[TextPart("Il RUP")])

    async def stream_function(messages, info: AgentInfo):
        if fail:
            raise RuntimeError(error)
        if isinstance(messages[-1].parts[-1], ToolReturnPart):
            yield {0: DeltaToolCall(name=info.output_tools[0].name, json_args=OUTPUT_ARGS)}
        else:
            yield {0: DeltaToolCall(name="discover", json_args=json.dumps({"question": QUERY}))}

    return FunctionModel(function, stream_function=stream_function)


def _request(monkeypatch, model, stop_after=None):
    """Run a request of a logged user through ``get_agentic_rag``; with ``stop_after`` the
    client goes away after that many events."""
    monkeypatch.setattr(entrypoint, "build_model", lambda _: model)
    monkeypatch.setattr(entrypoint, "OpenSearchConversationStore", MagicMock())

    async def collect():
        events = []
        stream = entrypoint.get_agentic_rag(
            rag_type="CHAT_RAG",
            search_query=None,
            datasource_ids=None,
            after_key=None,
            suggest_keyword=None,
            suggestion_category_id=None,
            jwt=None,
            extra=None,
            sort=None,
            sort_after_key=None,
            language=None,
            search_text=QUERY,
            chat_id="c1",
            user_id="u1",
            tenant_id="t1",
            retrieve_from_uploaded_documents=False,
            chat_history=None,
            timestamp=None,
            chat_sequence_number=1,
            rag_configuration={"enable_conversation_title": True},
            llm_configuration={"model": "test"},
            guardrails_configuration={},
            opensearch_host="http://os",
            grpc_host_embedding="em:9000",
            grpc_host_datasource="ds:9000",
        )
        async for event in stream:
            events.append(json.loads(event))
            if stop_after is not None and len(events) == stop_after:
                await stream.aclose()
                break
        return events

    return asyncio.run(collect())


def _root(exporter):
    (root,) = [span for span in exporter.get_finished_spans() if span.parent is None]
    return root


def test_a_turn_is_one_trace(monkeypatch, spans):
    events = _request(monkeypatch, _model())

    assert events[-1]["type"] == "END"
    finished = spans.get_finished_spans()
    root = _root(spans)
    assert root.name == evaluations.TURN_SPAN_NAME
    assert {span.context.trace_id for span in finished} == {root.context.trace_id}
    names = [span.name for span in finished]
    for agent in ("orchestrator", "discovery", "title"):
        assert f"invoke_agent {agent}" in names
    assert root.attributes["session.id"] == "c1"
    assert root.attributes["user.id"] == "u1"
    assert root.attributes["input.value"] == QUERY
    assert json.loads(root.attributes["output.value"])["response"] == ANSWER


def test_every_agent_of_the_turn_has_the_chat_as_its_conversation(monkeypatch, spans):
    _request(monkeypatch, _model())

    agents = [span for span in spans.get_finished_spans() if span.name.startswith("invoke_agent")]
    assert {span.attributes["gen_ai.conversation.id"] for span in agents} == {"c1"}


def test_a_failed_turn_leaves_its_trace_with_the_error(monkeypatch, spans):
    events = _request(monkeypatch, _model(fail=True))

    assert events[-1]["type"] == "ERROR"
    root = _root(spans)
    assert root.name == evaluations.TURN_SPAN_NAME
    assert root.status.status_code == StatusCode.ERROR
    assert any(event.name == "exception" for event in root.events)
    assert root.attributes["session.id"] == "c1"


def test_a_turn_blocked_by_the_content_policy_is_not_an_error(monkeypatch, spans):
    events = _request(monkeypatch, _model(fail=True, error="Error code: 400 content_filter"))

    assert events[-2]["type"] == "GUARDRAIL"
    root = _root(spans)
    assert root.status.status_code != StatusCode.ERROR
    assert any(event.name == "exception" for event in root.events)


def test_a_turn_ended_early_with_an_error_event_is_an_error(monkeypatch, spans):
    model = FunctionModel(lambda messages, info: None, profile=ModelProfile(supports_tools=False))
    events = _request(monkeypatch, model)

    assert events == [{"chunk": entrypoint.MODEL_WITHOUT_TOOLS_MESSAGE, "type": "ERROR"}]
    assert _root(spans).status.status_code == StatusCode.ERROR


def test_an_interrupted_turn_still_closes_its_root(monkeypatch, spans):
    _request(monkeypatch, _model(), stop_after=1)

    root = _root(spans)
    assert root.name == evaluations.TURN_SPAN_NAME
    assert root.status.status_code != StatusCode.ERROR


def test_the_offline_evaluation_finds_the_traced_turn(monkeypatch, spans):
    _request(monkeypatch, _model())
    # the spans as Phoenix returns them
    phoenix_spans = [
        {
            "name": span.name,
            "parent_id": span.parent and format(span.parent.span_id, "016x"),
            "context": {"span_id": format(span.context.span_id, "016x")},
            "attributes": dict(span.attributes),
        }
        for span in spans.get_finished_spans()
    ]
    client = MagicMock(spec=evaluations.Client)
    client.spans.get_spans.return_value = phoenix_spans
    monkeypatch.setattr(evaluations, "Client", lambda base_url: client)
    monkeypatch.setattr(evaluations, "build_model", lambda configuration: None)
    judged = []

    async def judge(model, output_type, prompt):
        judged.append(prompt)
        return evaluations.ClassificationResponse(judgment="CLEAR", explanation="x", vote=9)

    monkeypatch.setattr(evaluations, "_judge", judge)

    evaluated = asyncio.run(
        evaluations.evaluations(
            rag_configuration={},
            llm_configuration={},
            arize_phoenix_project_name="p",
            arize_phoenix_base_url="http://phoenix",
            limit=100,
            start_time=None,
            end_time=None,
            evaluate_rag_router=False,
            evaluate_retriever=False,
            evaluate_response=True,
        )
    )

    assert evaluated == {format(_root(spans).context.span_id, "016x")}
    (prompt,) = judged
    assert QUERY in prompt and ANSWER in prompt
