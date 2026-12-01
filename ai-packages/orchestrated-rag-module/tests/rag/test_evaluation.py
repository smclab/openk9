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
"""Evaluation of the turns: in real time, on the complete answer, and offline, on the spans the
turns leave on Phoenix.

In real time three judges look at the turn, as the evaluation graph of agentic-rag-module did:
the routing, every delivered document, the clarity of the answer. They start once the answer
has been streamed, before the turn is saved: the answer does not wait for them. Their verdicts
go into the saved turn, never into the stream, and a failed judge never costs the answer. The
turn runs without input guardrail and intent detection, as that graph did.

Offline, every turn leaves a root span with the JSON the evaluate route reads back.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.rag import evaluations
from app.rag.agentic import citations, entrypoint, evaluation, guardrails, intent, orchestrator
from app.rag.agentic.contracts import OrchestratorOutput, VerificationOk
from app.rag.agentic.deps import AgenticDeps
from app.rag.agentic.persistence import build_checkpoint
from tests.rag.orchestrator_stub import streamed


def _judges(fail=()):
    """A model that answers each judge: the router with text, the others with their output."""
    prompts = []

    def model(messages, info: AgentInfo) -> ModelResponse:
        prompt = messages[-1].parts[-1].content
        prompts.append(prompt)
        if any(word in prompt for word in fail):
            raise RuntimeError("judge down")
        if not info.output_tools:
            return ModelResponse(parts=[TextPart("correct")])
        tool = info.output_tools[0]
        if "chunk_id" in json.dumps(tool.parameters_json_schema):
            chunk_id = prompt.split("with chunk_id ")[1].split()[0]
            args = {"chunk_id": chunk_id, "judgment": "RELEVANT", "explanation": "x", "vote": 8}
        else:
            args = {"judgment": "CLEAR", "explanation": "x", "vote": 9}
        return ModelResponse(parts=[ToolCallPart(tool.name, args)])

    return FunctionModel(model), prompts


def _deps(model=None, **rag_configuration):
    deps = AgenticDeps(
        rag_configuration=rag_configuration,
        llm_configuration={},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
        orchestrator_model=model,
    )
    deps.discovered = {"d1": {"content": "Il RUP e' Mario Rossi."}, "d2": {"content": "Altro."}}
    deps.delivered_ids = ["d1"]
    citations.deliver(deps, "d1", "Il RUP e' Mario Rossi.")
    return deps


OUTPUT = OrchestratorOutput(status="ok", message="Il RUP e' Mario Rossi [1].")


# --------------------------------------------------------------------------- #
# The real-time judges                                                         #
# --------------------------------------------------------------------------- #
def test_the_three_judges_fill_the_fields_of_the_saved_turn():
    model, prompts = _judges()
    deps = _deps(model, rag_tool_description="Cerca nei documenti")

    fields = asyncio.run(
        evaluation.run_evaluations(question="Chi e' il RUP?", output=OUTPUT, deps=deps, used_rag=True)
    )

    assert fields == {
        "rag_router_evaluation": "correct",
        "retriever_chunks_evaluation": [
            {"chunk_id": "d1", "judgment": "RELEVANT", "explanation": "x", "vote": 8}
        ],
        "response_evaluation": "CLEAR",
    }
    router = next(p for p in prompts if "tool" in p.lower() and "Cerca nei documenti" in p)
    assert "rag_tool" in router


def test_only_the_delivered_documents_are_judged():
    model, prompts = _judges()

    asyncio.run(
        evaluation.run_evaluations(question="q", output=OUTPUT, deps=_deps(model), used_rag=True)
    )

    assert not any("Altro." in p for p in prompts)


def test_the_judged_chunk_is_the_text_delivered_to_the_orchestrator():
    """#2780: the chunks of the document that another delegation found without selecting them
    are not judged."""
    model, prompts = _judges()
    deps = _deps(model)
    deps.discovered["d1"]["content"] += " Chunk trovato e non scelto."

    asyncio.run(evaluation.run_evaluations(question="q", output=OUTPUT, deps=deps, used_rag=True))

    chunk_prompt = next(p for p in prompts if "with chunk_id d1" in p)
    assert "Il RUP e' Mario Rossi." in chunk_prompt
    assert "Chunk trovato e non scelto." not in chunk_prompt


def test_without_a_search_no_document_is_judged():
    model, _ = _judges()

    fields = asyncio.run(
        evaluation.run_evaluations(
            question="ciao", output=OUTPUT, deps=_deps(model), used_rag=False
        )
    )

    assert fields["retriever_chunks_evaluation"] is None
    assert fields["rag_router_evaluation"] == "correct"


def test_a_failed_judge_leaves_only_its_field_empty():
    model, _ = _judges(fail=("clarity",))

    fields = asyncio.run(
        evaluation.run_evaluations(question="q", output=OUTPUT, deps=_deps(model), used_rag=True)
    )

    assert fields["response_evaluation"] is None
    assert fields["rag_router_evaluation"] == "correct"
    assert fields["retriever_chunks_evaluation"]


def test_the_fields_are_saved_with_the_turn():
    values = build_checkpoint(
        original_query="q",
        current_query="q",
        response="r",
        conversation_title=None,
        chat_sequence_number=1,
        retrieve_from_uploaded_documents=False,
        used_document_refs=[],
        message_history=[],
        evaluation_fields={"response_evaluation": "CLEAR", "rag_router_evaluation": "correct"},
    )["channel_values"]

    assert values["response_evaluation"] == "CLEAR"
    assert values["rag_router_evaluation"] == "correct"


# --------------------------------------------------------------------------- #
# The turn with real-time evaluation                                           #
# --------------------------------------------------------------------------- #
def _turn(monkeypatch, *, real_time, judges=None, with_verifier=False):
    calls = []

    async def fake_guardrail(**_):
        calls.append("guardrail")
        return guardrails.SAFE

    async def fake_detect(**_):
        calls.append("intent")
        return [], []

    async def fake_run_orchestrator(*, deps, **_):
        calls.append("orchestrator")
        return OUTPUT, [], MagicMock(all_messages=lambda: [])

    async def fake_verify(**_):
        calls.append("verifier")
        return VerificationOk()

    async def fake_evaluations(**_):
        calls.append("evaluation")
        return {"response_evaluation": "CLEAR"}

    monkeypatch.setattr(guardrails, "input_guardrail", fake_guardrail)
    monkeypatch.setattr(intent, "detect_domains", fake_detect)
    monkeypatch.setattr(orchestrator, "run_orchestrator", fake_run_orchestrator)
    monkeypatch.setattr(orchestrator, "stream_orchestrator", streamed(fake_run_orchestrator))
    monkeypatch.setattr(orchestrator.verifier, "verify", fake_verify)
    if judges is None:
        monkeypatch.setattr(evaluation, "run_evaluations", fake_evaluations)
    store = MagicMock()

    async def collect():
        return [
            json.loads(event)
            async for event in entrypoint.run_turn(
                rag_type="CHAT_RAG",
                search_text="Chi e' il RUP?",
                # the evaluation alone buffers the answer
                deps=_deps(
                    judges,
                    enable_real_time_evaluation=real_time,
                    enable_verifier=with_verifier,
                    enable_intent_detection=True,
                ),
                store=store,
                chat_id="c1",
                user_id="u1",
                guardrails_configuration={"input_guardrail": {"enable_input_guardrail": True}},
            )
        ]

    return asyncio.run(collect()), calls, store


def test_with_real_time_evaluation_the_turn_runs_like_the_evaluation_graph(monkeypatch):
    events, calls, store = _turn(monkeypatch, real_time=True)

    assert calls == ["orchestrator", "evaluation"]
    # the judges run after the answer: no phase announces them before it
    phases = [e["chunk"] for e in events if e["type"] == "STATUS"]
    assert phases == ["planning", "generating"]
    assert store.save_turn.call_args.kwargs["evaluation_fields"] == {"response_evaluation": "CLEAR"}


def test_the_judges_start_once_the_answer_is_complete(monkeypatch):
    """Scenario: i giudici partono a risposta finita."""
    timeline = []

    async def fake_run_orchestrator(**_):
        return OUTPUT, [], MagicMock(all_messages=lambda: [])

    async def fake_evaluations(**_):
        timeline.append("judges")
        return {"response_evaluation": "CLEAR"}

    monkeypatch.setattr(orchestrator, "run_orchestrator", fake_run_orchestrator)
    monkeypatch.setattr(evaluation, "run_evaluations", fake_evaluations)
    store = MagicMock()
    store.save_turn.side_effect = lambda **_: timeline.append("save")

    async def collect():
        async for event in entrypoint.run_turn(
            rag_type="CHAT_RAG",
            search_text="Chi e' il RUP?",
            deps=_deps(enable_real_time_evaluation=True),
            store=store,
            chat_id="c1",
            user_id="u1",
        ):
            timeline.append(json.loads(event)["type"])

    asyncio.run(collect())

    last_chunk = len(timeline) - 1 - timeline[::-1].index("CHUNK")
    assert timeline.index("judges") > last_chunk
    assert timeline.index("judges") < timeline.index("save") < timeline.index("END")
    assert store.save_turn.call_args.kwargs["evaluation_fields"] == {"response_evaluation": "CLEAR"}


def test_a_client_that_leaves_while_the_judges_run_does_not_lose_the_turn(monkeypatch):
    async def fake_run_orchestrator(**_):
        return OUTPUT, [], MagicMock(all_messages=lambda: [])

    judges_started = asyncio.Event()

    async def slow_evaluations(**_):
        judges_started.set()
        await asyncio.sleep(0.05)
        return {"response_evaluation": "CLEAR"}

    monkeypatch.setattr(orchestrator, "run_orchestrator", fake_run_orchestrator)
    monkeypatch.setattr(evaluation, "run_evaluations", slow_evaluations)
    store = MagicMock()

    async def collect():
        async for _ in entrypoint.run_turn(
            rag_type="CHAT_RAG",
            search_text="Chi e' il RUP?",
            deps=_deps(enable_real_time_evaluation=True),
            store=store,
            chat_id="c1",
            user_id="u1",
        ):
            pass

    async def client_leaves():
        # il server annulla lo stream quando il client chiude la connessione
        reader = asyncio.ensure_future(collect())
        await judges_started.wait()
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader
        await asyncio.sleep(0.1)

    asyncio.run(client_leaves())

    assert store.save_turn.call_args.kwargs["evaluation_fields"] == {"response_evaluation": "CLEAR"}


def test_a_client_that_leaves_before_the_title_is_ready_does_not_lose_the_turn(monkeypatch):
    """The title is written while the answer is: a client that leaves while the judges run must
    not cancel the title the save is waiting for."""

    async def fake_run_orchestrator(**_):
        return OUTPUT, [], MagicMock(all_messages=lambda: [])

    judges_started = asyncio.Event()

    async def slow_evaluations(**_):
        judges_started.set()
        return {"response_evaluation": "CLEAR"}

    async def slow_title(*_, **__):
        await judges_started.wait()
        await asyncio.sleep(0.05)
        return "Il RUP", True

    monkeypatch.setattr(orchestrator, "run_orchestrator", fake_run_orchestrator)
    monkeypatch.setattr(evaluation, "run_evaluations", slow_evaluations)
    monkeypatch.setattr(entrypoint, "resolve_conversation_title", slow_title)
    store = MagicMock()

    async def collect():
        async for _ in entrypoint.run_turn(
            rag_type="CHAT_RAG",
            search_text="Chi e' il RUP?",
            deps=_deps(enable_real_time_evaluation=True),
            store=store,
            chat_id="c1",
            user_id="u1",
            enable_conversation_title=True,
        ):
            pass

    async def client_leaves():
        reader = asyncio.ensure_future(collect())
        await judges_started.wait()
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader
        await asyncio.sleep(0.1)

    asyncio.run(client_leaves())

    saved = store.save_turn.call_args.kwargs
    assert saved["conversation_title"] == "Il RUP"
    assert saved["evaluation_fields"] == {"response_evaluation": "CLEAR"}


def test_with_the_verifier_too_the_judges_come_after_its_verdict(monkeypatch):
    events, calls, _ = _turn(monkeypatch, real_time=True, with_verifier=True)

    assert calls == ["orchestrator", "verifier", "evaluation"]
    phases = [e["chunk"] for e in events if e["type"] == "STATUS"]
    assert phases == ["planning", "generating"]


def test_the_judges_look_at_the_answer_that_is_saved(monkeypatch):
    """With the Verifier, a rejected answer is replaced: the judges look at the correction, the
    answer the turn saves, not at the first one."""
    correction = OrchestratorOutput(status="ok", message="La risposta corretta.", used_document_ids=[])
    judged = []

    async def fake_run_orchestrator(**_):
        return OUTPUT, [], MagicMock(all_messages=lambda: [])

    async def fake_verify_after_answer(*, result, **_):
        return correction, result, {"outcome": "verified", "reason": None}, True

    async def fake_evaluations(*, output, **_):
        judged.append(output)
        return {"response_evaluation": "CLEAR"}

    monkeypatch.setattr(orchestrator, "run_orchestrator", fake_run_orchestrator)
    monkeypatch.setattr(orchestrator, "verify_after_answer", fake_verify_after_answer)
    monkeypatch.setattr(evaluation, "run_evaluations", fake_evaluations)
    store = MagicMock()

    async def collect():
        async for _ in entrypoint.run_turn(
            rag_type="CHAT_RAG",
            search_text="Chi e' il RUP?",
            deps=_deps(enable_real_time_evaluation=True, enable_verifier=True),
            store=store,
            chat_id="c1",
            user_id="u1",
        ):
            pass

    asyncio.run(collect())

    assert judged == [correction]
    assert store.save_turn.call_args.kwargs["response"] == correction.message


def test_when_every_judge_fails_the_answer_still_arrives(monkeypatch):
    model, _ = _judges(fail=("",))  # "" is in every prompt: every judge fails

    events, _, store = _turn(monkeypatch, real_time=True, judges=model)

    types = [e["type"] for e in events]
    assert "START" in types and types[-1] == "END"
    assert "".join(e["chunk"] for e in events if e["type"] == "CHUNK")
    assert set(store.save_turn.call_args.kwargs["evaluation_fields"].values()) == {None}


def test_without_real_time_evaluation_nothing_is_judged(monkeypatch):
    events, calls, store = _turn(monkeypatch, real_time=False)

    assert calls == ["guardrail", "intent", "orchestrator"]
    assert "evaluating" not in [e["chunk"] for e in events if e["type"] == "STATUS"]
    assert store.save_turn.call_args.kwargs["evaluation_fields"] is None


# --------------------------------------------------------------------------- #
# The span of the turn, for the offline evaluation                             #
# --------------------------------------------------------------------------- #
@pytest.fixture
def spans(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(evaluations.trace, "get_tracer", provider.get_tracer)
    return exporter


def test_a_turn_leaves_a_root_span_with_what_the_evaluation_reads(spans):
    deps = _deps()
    deps.discoveries_run = 1

    with evaluations.start_turn(question="Chi e' il RUP?", chat_id="c1", user_id="u1") as span:
        evaluations.record_turn(
            span, question="Chi e' il RUP?", response="Mario Rossi.", deps=deps, used_rag=True
        )

    (span,) = spans.get_finished_spans()
    assert span.name == evaluations.TURN_SPAN_NAME
    assert span.parent is None
    assert json.loads(span.attributes["output.value"]) == {
        "current_query": "Chi e' il RUP?",
        "response": "Mario Rossi.",
        "context": [{"metadata": {"document_id": "d1"}, "page_content": "Il RUP e' Mario Rossi."}],
        "use_rag": True,
    }


# --------------------------------------------------------------------------- #
# The offline evaluation                                                       #
# --------------------------------------------------------------------------- #
def _span(span_id, name=evaluations.TURN_SPAN_NAME, parent_id=None, output=None):
    return {
        "name": name,
        "parent_id": parent_id,
        "context": {"span_id": span_id},
        "attributes": {"output.value": json.dumps(output) if output is not None else None},
    }


TURN = {
    "current_query": "Chi e' il RUP?",
    "response": "Mario Rossi.",
    "context": [{"metadata": {"document_id": "d1"}, "page_content": "Il RUP e' Mario Rossi."}],
    "use_rag": True,
}


def test_the_offline_evaluation_annotates_only_the_turn_spans(monkeypatch):
    model, _ = _judges()
    client = MagicMock(spec=evaluations.Client)  # a method the client lacks fails the test
    client.spans.get_spans.return_value = [
        _span("turn", output=TURN),
        _span("child", parent_id="turn", output=TURN),
        _span("agent", name="orchestrator run", output=None),
    ]
    monkeypatch.setattr(evaluations, "Client", lambda base_url: client)
    monkeypatch.setattr(evaluations, "build_model", lambda configuration: model)

    async def judge_chunks(model, output_type, prompt):
        if output_type is evaluations.RetrieverEvaluationResponseList:
            return evaluations.RetrieverEvaluationResponseList(
                evaluations=[
                    evaluations.RetrieverEvaluationResponse(
                        chunk_id="d1", judgment="RELEVANT", explanation="x", vote=8
                    )
                ]
            )
        return await original_judge(model, output_type, prompt)

    original_judge = evaluations._judge
    monkeypatch.setattr(evaluations, "_judge", judge_chunks)

    evaluated = asyncio.run(
        evaluations.evaluations(
            {}, {}, "project", "http://phoenix", 10, None, None, True, True, True
        )
    )

    assert evaluated == {"turn"}
    annotations = client.spans.add_span_annotation.call_args_list
    assert sorted(call.kwargs["annotation_name"] for call in annotations) == [
        "evaluate_rag_router",
        "evaluate_response",
        "evaluation for chunk d1",
    ]
    assert {call.kwargs["span_id"] for call in annotations} == {"turn"}


def test_a_span_whose_annotations_all_fail_is_not_evaluated(monkeypatch):
    model, _ = _judges()
    client = MagicMock(spec=evaluations.Client)
    client.spans.get_spans.return_value = [_span("turn", output=TURN)]
    client.spans.add_span_annotation.side_effect = RuntimeError("phoenix down")
    monkeypatch.setattr(evaluations, "Client", lambda base_url: client)
    monkeypatch.setattr(evaluations, "build_model", lambda configuration: model)

    evaluated = asyncio.run(
        evaluations.evaluations(
            {}, {}, "project", "http://phoenix", 10, None, None, True, False, True
        )
    )

    assert evaluated == set()
