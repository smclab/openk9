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

"""An answer in plain text is a valid answer (#2796).

Ollama has no ``tool_choice``: in the bench of #2193 a local model answered in text first in 91%
of the turns. PydanticAI asked it to retry, generating the answer twice, and when the model
answered in text again the turn ended in "Unexpected error". The text is now the answer, with
status "ok": its sources come from the ``[n]`` markers alone, and the Verifier judges it as any
other answer.
"""

import asyncio
import json
import logging

import pytest
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from app.rag import evaluations
from app.rag.agentic import citations, entrypoint, orchestrator
from app.rag.agentic.contracts import VerificationOk
from app.rag.agentic.deps import AgenticDeps
from tests.rag.test_evaluation import spans  # noqa: F401 (fixture)

ANSWER = "Hai 26 giorni di ferie [1]."
_ANSWER_ARGS = json.dumps({"status": "ok", "message": ANSWER, "used_document_ids": []})


def _deps(llm_configuration=None, **rag_configuration):
    deps = AgenticDeps(
        rag_configuration=rag_configuration,
        llm_configuration=llm_configuration or {},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
    )
    deps.discovered["ferie"] = {"content": "Le ferie sono 26 giorni.", "title": "Ferie"}
    citations.source_number(deps, "ferie")
    return deps


def _text_model(*texts):
    """A model that answers in text, one text per request, the last one repeated."""
    calls = []

    def model(messages, info: AgentInfo) -> ModelResponse:
        calls.append(info)
        return ModelResponse(parts=[TextPart(texts[min(len(calls), len(texts)) - 1])])

    return FunctionModel(model), calls


def _streamed_text_model(*pieces):
    """A model that streams a text answer in ``pieces``; ``calls`` counts its requests."""
    calls = []

    async def stream_function(messages, info: AgentInfo):
        calls.append(info)
        for piece in pieces:
            yield piece

    return FunctionModel(stream_function=stream_function), calls


def _run(deps, model):
    return asyncio.run(
        orchestrator.run_orchestrator(question="Quanti giorni di ferie ho?", deps=deps, model=model)
    )


def _stream(deps, model):
    async def scenario():
        async with orchestrator.stream_orchestrator(
            question="Quanti giorni di ferie ho?", deps=deps, model=model
        ) as stream:
            deltas = [delta async for delta in stream.deltas()]
            output, refs, _ = await stream.finalize()
            return deltas, output, refs

    return asyncio.run(scenario())


# --------------------------------------------------------------------------- #
# Scenario: una risposta in testo è una risposta valida                        #
# --------------------------------------------------------------------------- #
def test_a_text_answer_is_the_answer():
    model, calls = _text_model(ANSWER)

    output, refs, _ = _run(_deps({"retrieve_citations": True}), model)

    assert (output.status, output.message) == ("ok", ANSWER)
    assert [(r.document_id, r.ordinal) for r in refs] == [("ferie", 1)]
    assert len(calls) == 1  # no retry: the answer is generated once


def test_a_streamed_text_answer_is_the_answer():
    """Every turn streams after #2784: the text is the answer there too, sent once it is whole."""
    model, calls = _streamed_text_model("Hai 26 giorni ", "di ferie [1].")

    deltas, output, refs = _stream(_deps({"retrieve_citations": True}), model)

    assert "".join(deltas) == ANSWER
    assert (output.status, output.message) == ("ok", ANSWER)
    assert [(r.document_id, r.ordinal) for r in refs] == [("ferie", 1)]
    assert len(calls) == 1  # no retry: the answer is generated once


def test_a_structured_answer_still_reaches_the_user_while_it_is_written():
    head, tail = _ANSWER_ARGS[:40], _ANSWER_ARGS[40:]

    async def stream_function(messages, info: AgentInfo):
        name = info.output_tools[0].name
        yield {0: DeltaToolCall(name=name, json_args=head)}
        yield {0: DeltaToolCall(json_args=tail)}

    deltas, output, _ = _stream(_deps(), FunctionModel(stream_function=stream_function))

    assert len(deltas) > 1
    assert "".join(deltas) == output.message == ANSWER


def test_without_quotes_a_text_answer_has_no_sources():
    """Senza ``retrieve_citations`` il prompt non chiede i marcatori e ``cited_refs`` non li
    legge: una risposta in testo non ha ``used_document_ids``, quindi nessuna fonte (#2779)."""
    model, _ = _text_model(ANSWER)

    output, refs, _ = _run(_deps(), model)

    assert (output.status, output.message) == ("ok", ANSWER)
    assert refs == []


PREAMBLE = "Cerco nei documenti le informazioni richieste."


def test_in_streaming_a_preamble_before_a_tool_call_is_not_the_answer():
    """Only at the end of a response is a text known to be the answer: ``run_stream`` closes the
    turn at the first text, and a preamble written before a tool call would become the answer."""

    async def stream_function(messages, info: AgentInfo):
        yield PREAMBLE
        yield {0: DeltaToolCall(name=info.output_tools[0].name, json_args=_ANSWER_ARGS)}

    deltas, output, _ = _stream(_deps(), FunctionModel(stream_function=stream_function))

    assert (output.status, output.message) == ("ok", ANSWER)
    assert PREAMBLE not in "".join(deltas)


def test_a_preamble_before_a_tool_call_is_not_the_answer():
    def model(messages, info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[TextPart(PREAMBLE), ToolCallPart(info.output_tools[0].name, _ANSWER_ARGS)]
        )

    output, _, _ = _run(_deps(), FunctionModel(model))

    assert (output.status, output.message) == ("ok", ANSWER)


# --------------------------------------------------------------------------- #
# Altri criteri di accettazione                                                #
# --------------------------------------------------------------------------- #
FORMAT_JSON = json.dumps(
    {"status": "unanswerable", "message": "I documenti non lo dicono.", "used_document_ids": []}
)


def test_a_text_that_is_the_json_of_the_format_is_a_structured_answer():
    model, _ = _text_model(FORMAT_JSON)

    output, _, _ = _run(_deps(), model)

    assert (output.status, output.message) == ("unanswerable", "I documenti non lo dicono.")


def test_a_streamed_json_of_the_format_does_not_reach_the_user_as_json():
    model, _ = _streamed_text_model(FORMAT_JSON[:40], FORMAT_JSON[40:])

    deltas, output, _ = _stream(_deps(), model)

    assert "".join(deltas) == "I documenti non lo dicono."
    assert output.status == "unanswerable"


def test_an_empty_text_is_an_error():
    model, calls = _text_model("   ")

    with pytest.raises(UnexpectedModelBehavior):
        _run(_deps(), model)
    assert len(calls) == 2  # asked to retry once, as with the default retries


def test_a_text_answer_is_logged_and_left_on_the_span_of_the_turn(caplog, spans):  # noqa: F811
    deps = _deps()
    model, _ = _text_model(ANSWER)

    with caplog.at_level(logging.INFO):
        _run(deps, model)
    with evaluations.start_turn(question="q", chat_id="c1", user_id="u1") as span:
        evaluations.record_turn(span, question="q", response=ANSWER, deps=deps, used_rag=True)

    assert any("testo libero" in record.getMessage() for record in caplog.records)
    # the quotes are not lost: with the flag off none were asked for
    assert not any("citazioni testuali" in record.getMessage() for record in caplog.records)
    (span,) = spans.get_finished_spans()
    assert span.attributes["orchestrator.text_answer"] is True


def test_a_structured_answer_leaves_no_text_flag_on_the_span(spans):  # noqa: F811
    with evaluations.start_turn(question="q", chat_id="c1", user_id="u1") as span:
        evaluations.record_turn(span, question="q", response="r", deps=_deps(), used_rag=True)

    (span,) = spans.get_finished_spans()
    assert span.attributes["orchestrator.text_answer"] is False


def test_with_quotes_on_the_log_says_they_are_lost(caplog):
    model, _ = _text_model(ANSWER)

    with caplog.at_level(logging.INFO):
        _run(_deps(llm_configuration={"retrieve_citations": True}), model)

    lost = [r for r in caplog.records if "retrieve_citations" in r.getMessage()]
    assert lost and lost[0].levelno == logging.WARNING


def test_the_prompt_asks_for_the_format_when_the_quotes_are_wanted():
    plain = orchestrator._build_system_prompt(bypass_rag=False, prompt_no_rag=None)
    quoted = orchestrator._build_system_prompt(
        bypass_rag=False, prompt_no_rag=None, retrieve_citations=True
    )

    assert "`final_result`" in quoted
    assert "`final_result`" not in plain


def test_the_verifier_judges_a_text_answer(monkeypatch):
    judged = []

    async def verify(*, output, **_):
        judged.append(output)
        return VerificationOk()

    monkeypatch.setattr(orchestrator.verifier, "verify", verify)
    model, _ = _text_model(ANSWER)
    deps = _deps(enable_verifier=True)

    output, refs, result = _run(deps, model)

    # il Verifier gira dopo la risposta (#2784), dal cancello di entrypoint
    async def verify_the_turn():
        turn = {"output": output, "refs": refs, "result": result}
        return [event async for event in entrypoint.verification_events(turn, deps=deps, guard={})]

    asyncio.run(verify_the_turn())

    assert [o.message for o in judged] == [ANSWER]
    assert output.message == ANSWER
