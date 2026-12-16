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

"""The Verifier after the answer (#2784), and its verdict up to the client and the saved turn
(#2785).

The answer streams as with the Verifier off, through the output guardrail; the Verifier judges it
once it is complete, and its verdict reaches the client as a VERIFICATION event. A rejected answer
gets at most one correction, delivered as a REPLACE event after passing the output guardrail; a
correction the guardrail blocks leaves the first answer, marked as not verified. Title, save and
DOCUMENT events come after the verdict.
"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from unittest.mock import MagicMock

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from app.rag.agentic import entrypoint, guardrails, orchestrator
from app.rag.agentic.contracts import (
    DocumentRef,
    OrchestratorOutput,
    UnsupportedClaim,
    VerificationFailed,
    VerificationOk,
)
from app.rag.agentic.deps import AgenticDeps
from app.rag.agentic.persistence import FrontendConversationStore

FIRST = "Le sedi sono 23."
CORRECTED = "Le sedi sono a Roma e Milano."
GUARDED = {"output_guardrail": {"enable_output_guardrail": True, "output_guardrail_type": 1}}
REJECTED = VerificationFailed(
    reason="numero non supportato",
    unsupported_claims=[UnsupportedClaim(claim="23", action="remove")],
)


def _deps(**rag_configuration):
    return AgenticDeps(
        rag_configuration={"enable_verifier": True, **rag_configuration},
        llm_configuration={},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
    )


def _corrector(seen_prompts, message=CORRECTED):
    """The orchestrator of the correction: it answers ``message`` to the repair instructions."""

    def answer(messages, info: AgentInfo) -> ModelResponse:
        seen_prompts.append(messages[-1].parts[-1].content)
        args = {"status": "ok", "message": message, "used_document_ids": []}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    return FunctionModel(answer)


def _turn(
    monkeypatch,
    *,
    verdicts,
    guardrails_configuration=None,
    blocked=(),
    correction=CORRECTED,
    **rag_configuration,
):
    """A turn whose first answer streams from a fake stream, with the Verifier returning
    ``verdicts`` in order (an exception is raised) and the output guardrail blocking the texts in
    ``blocked``; the correction answers ``correction``."""
    calls = {"verified": [], "guarded": [], "corrections": [], "order": []}

    class Stream:
        async def deltas(self):
            calls["order"].append("streamed")
            yield FIRST

        async def finalize(self):
            result = MagicMock()
            result.all_messages.return_value = []
            output = OrchestratorOutput(status="ok", message=FIRST, used_document_ids=[])
            return output, [DocumentRef(document_id="d1")], result

    @asynccontextmanager
    async def stream(**_):
        yield Stream()

    async def no_buffered_run(**_):
        raise AssertionError("with the Verifier on the answer must stream")

    async def fake_verify(*, output, **_):
        calls["order"].append("verified")
        calls["verified"].append(output.message)
        verdict = verdicts.pop(0)
        if isinstance(verdict, Exception):
            raise verdict
        return verdict

    async def fake_output_guardrail(*, answer, **_):
        calls["guarded"].append(answer)
        return "HATE" if answer in blocked else guardrails.SAFE

    monkeypatch.setattr(orchestrator, "stream_orchestrator", stream)
    monkeypatch.setattr(orchestrator, "run_orchestrator", no_buffered_run)
    monkeypatch.setattr(orchestrator.verifier, "verify", fake_verify)
    monkeypatch.setattr(guardrails, "output_guardrail", fake_output_guardrail)
    deps = _deps(**rag_configuration)
    deps.orchestrator_model = _corrector(calls["corrections"], correction)
    store = MagicMock()

    async def collect():
        return [
            json.loads(event)
            async for event in entrypoint.run_turn(
                rag_type="CHAT_RAG",
                search_text="Quante sono le sedi?",
                deps=deps,
                store=store,
                chat_id="c1",
                user_id="u1",
                enable_conversation_title=True,
                guardrails_configuration=guardrails_configuration,
            )
        ]

    async def fake_title(*_, **__):
        return "Sedi"

    monkeypatch.setattr(entrypoint, "generate_title", fake_title)
    return asyncio.run(collect()), calls, store


def _types(events):
    return [e["type"] for e in events if e["type"] != "STATUS"]


# --------------------------------------------------------------------------- #
# Scenario: con il Verifier acceso la risposta arriva subito                   #
# --------------------------------------------------------------------------- #
def test_with_the_verifier_on_the_answer_streams_before_the_verdict(monkeypatch):
    events, calls, _ = _turn(monkeypatch, verdicts=[VerificationOk()])

    assert calls["order"] == ["streamed", "verified"]
    types = _types(events)
    assert types.index("CHUNK") < types.index("VERIFICATION")
    verdict = next(e for e in events if e["type"] == "VERIFICATION")
    assert verdict["chunk"]["outcome"] == "verified"


def test_with_the_verifier_on_the_provider_streams_the_answer(monkeypatch):
    """The real streaming path, not a buffered run: the orchestrator writes through run_stream."""

    async def no_buffered_run(**_):
        raise AssertionError("with the Verifier on the answer must stream")

    async def approve(**_):
        return VerificationOk()

    monkeypatch.setattr(orchestrator, "run_orchestrator", no_buffered_run)
    monkeypatch.setattr(orchestrator.verifier, "verify", approve)
    deps = _deps()
    deps.orchestrator_model = TestModel()
    deps.discovery_model = TestModel()
    deps.retrieve_fn = lambda **_: [{"document_id": "doc-1", "content": "testo"}]

    async def collect():
        return [
            json.loads(event)
            async for event in entrypoint.run_turn(
                rag_type="CHAT_RAG",
                search_text="chi e' il RUP?",
                deps=deps,
                store=FrontendConversationStore(None),
            )
        ]

    types = _types(asyncio.run(collect()))

    assert types[:2] == ["START", "CHUNK"]
    assert types[-2:] == ["VERIFICATION", "END"]
    assert deps.question == "chi e' il RUP?"


def test_title_save_and_sources_come_after_the_verdict(monkeypatch):
    events, _, store = _turn(monkeypatch, verdicts=[VerificationOk()])

    types = _types(events)
    assert types[types.index("VERIFICATION") :] == ["VERIFICATION", "TITLE", "DOCUMENT", "END"]
    store.save_turn.assert_called_once()
    assert store.save_turn.call_args.kwargs["response"] == FIRST


def test_the_verifier_runs_on_the_answer_not_inside_the_orchestrator(monkeypatch):
    """The buffered run (real-time evaluation) no longer retries inside the orchestrator."""
    judged = []

    async def fake_verify(**_):
        judged.append("verify")
        return REJECTED

    monkeypatch.setattr(orchestrator.verifier, "verify", fake_verify)

    def answer(messages, info: AgentInfo) -> ModelResponse:
        args = {"status": "ok", "message": FIRST, "used_document_ids": []}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    output, _, _ = asyncio.run(
        orchestrator.run_orchestrator(
            question="q", deps=_deps(max_iterations=2), model=FunctionModel(answer)
        )
    )

    assert output.message == FIRST
    assert judged == []


# --------------------------------------------------------------------------- #
# Risposta bocciata: una correzione, come risposta sostitutiva                  #
# --------------------------------------------------------------------------- #
def test_a_rejected_answer_gets_one_correction_as_a_replacement(monkeypatch):
    events, calls, store = _turn(monkeypatch, verdicts=[REJECTED, VerificationOk()])

    assert len(calls["corrections"]) == 1
    assert "numero non supportato" in calls["corrections"][0]
    assert calls["verified"] == [FIRST, CORRECTED]
    types = _types(events)
    assert types.index("CHUNK") < types.index("REPLACE") < types.index("VERIFICATION")
    assert next(e for e in events if e["type"] == "REPLACE")["chunk"] == CORRECTED
    verdict = next(e for e in events if e["type"] == "VERIFICATION")
    assert verdict["chunk"]["outcome"] == "verified"
    assert store.save_turn.call_args.kwargs["response"] == CORRECTED


def test_at_most_one_correction(monkeypatch):
    events, calls, store = _turn(
        monkeypatch, verdicts=[REJECTED, REJECTED], max_iterations=3
    )

    assert len(calls["corrections"]) == 1
    assert calls["verified"] == [FIRST, CORRECTED]
    verdict = next(e for e in events if e["type"] == "VERIFICATION")
    assert verdict["chunk"]["outcome"] == "rejected"


def test_an_unanswerable_answer_is_not_verified(monkeypatch):
    class Stream:
        async def deltas(self):
            yield "Non ho trovato."

        async def finalize(self):
            result = MagicMock()
            result.all_messages.return_value = []
            output = OrchestratorOutput(status="unanswerable", message="Non ho trovato.")
            return output, [], result

    @asynccontextmanager
    async def stream(**_):
        yield Stream()

    async def no_verify(**_):
        raise AssertionError("an unanswerable answer has no claims to verify")

    monkeypatch.setattr(orchestrator, "stream_orchestrator", stream)
    monkeypatch.setattr(orchestrator.verifier, "verify", no_verify)

    async def collect():
        return [
            json.loads(event)
            async for event in entrypoint.run_turn(
                rag_type="CHAT_RAG",
                search_text="domanda",
                deps=_deps(),
                store=FrontendConversationStore(None),
            )
        ]

    assert _types(asyncio.run(collect())) == ["START", "CHUNK", "END"]


# --------------------------------------------------------------------------- #
# Guardrail d'uscita                                                            #
# --------------------------------------------------------------------------- #
def test_an_answer_blocked_by_the_output_guardrail_is_not_verified(monkeypatch):
    events, calls, store = _turn(
        monkeypatch, verdicts=[VerificationOk()], guardrails_configuration=GUARDED, blocked=(FIRST,)
    )

    assert events[-1]["type"] == "CANCEL"
    assert calls["verified"] == []
    store.save_turn.assert_not_called()


def test_the_replacement_passes_through_the_output_guardrail(monkeypatch):
    """Scenario: la risposta sostitutiva passa dal guardrail."""
    events, calls, store = _turn(
        monkeypatch, verdicts=[REJECTED, VerificationOk()], guardrails_configuration=GUARDED
    )

    assert calls["guarded"] == [FIRST, CORRECTED]
    assert next(e for e in events if e["type"] == "REPLACE")["chunk"] == CORRECTED
    assert store.save_turn.call_args.kwargs["response"] == CORRECTED


def test_a_replacement_blocked_by_the_guardrail_leaves_the_first_answer(monkeypatch):
    """Scenario: una sostitutiva bloccata dal guardrail lascia la prima."""
    events, calls, store = _turn(
        monkeypatch,
        verdicts=[REJECTED],
        guardrails_configuration=GUARDED,
        blocked=(CORRECTED,),
    )

    types = _types(events)
    assert "REPLACE" not in types and "CANCEL" not in types
    assert calls["verified"] == [FIRST]
    verdict = next(e for e in events if e["type"] == "VERIFICATION")
    assert verdict["chunk"]["outcome"] == "rejected"
    assert types[-1] == "END"
    assert store.save_turn.call_args.kwargs["response"] == FIRST


# --------------------------------------------------------------------------- #
# Il verdetto fino al client e nel turno salvato (#2785)                        #
# --------------------------------------------------------------------------- #
def _verdict(events):
    return next(e for e in events if e["type"] == "VERIFICATION")["chunk"]


def test_a_rejected_answer_arrives_marked_as_not_verified(monkeypatch):
    """Scenario: una risposta bocciata arriva segnata come non verificata."""
    events, calls, store = _turn(monkeypatch, verdicts=[REJECTED, REJECTED], correction=FIRST)

    assert calls["verified"] == [FIRST, FIRST]
    expected = {"outcome": "rejected", "reason": "numero non supportato"}
    assert _verdict(events) == expected
    assert store.save_turn.call_args.kwargs["verification"] == expected


def test_an_approved_answer_is_saved_as_verified(monkeypatch):
    events, _, store = _turn(monkeypatch, verdicts=[VerificationOk()])

    assert _verdict(events) == {"outcome": "verified", "reason": None}
    assert store.save_turn.call_args.kwargs["verification"] == {
        "outcome": "verified",
        "reason": None,
    }


def test_a_blocked_replacement_keeps_the_reason_of_the_first_answer(monkeypatch):
    events, _, store = _turn(
        monkeypatch, verdicts=[REJECTED], guardrails_configuration=GUARDED, blocked=(CORRECTED,)
    )

    expected = {"outcome": "rejected", "reason": "numero non supportato"}
    assert _verdict(events) == expected
    assert store.save_turn.call_args.kwargs["verification"] == expected


def test_a_failed_verifier_delivers_the_answer_as_not_verified(monkeypatch):
    events, calls, store = _turn(monkeypatch, verdicts=[RuntimeError("verifier down")])

    types = _types(events)
    assert "ERROR" not in types and "REPLACE" not in types
    assert types[-1] == "END"
    assert calls["corrections"] == []
    expected = {"outcome": "verifier_error", "reason": None}
    assert _verdict(events) == expected
    assert store.save_turn.call_args.kwargs["response"] == FIRST
    assert store.save_turn.call_args.kwargs["verification"] == expected


def test_a_verifier_failing_on_the_correction_leaves_it_not_verified(monkeypatch):
    events, _, store = _turn(monkeypatch, verdicts=[REJECTED, RuntimeError("verifier down")])

    assert next(e for e in events if e["type"] == "REPLACE")["chunk"] == CORRECTED
    assert _verdict(events) == {"outcome": "verifier_error", "reason": None}
    assert store.save_turn.call_args.kwargs["response"] == CORRECTED


def _verdict_or_error(monkeypatch, verify):
    monkeypatch.setattr(orchestrator.verifier, "verify", verify)
    output = OrchestratorOutput(status="ok", message=FIRST, used_document_ids=[])
    return asyncio.run(orchestrator._verdict_or_error(output, _deps(enable_verifier=True)))


def test_a_failed_verifier_logs_the_stack_trace(monkeypatch, caplog):
    async def times_out(**_):
        raise TimeoutError("verifier timeout")

    with caplog.at_level(logging.WARNING, logger="app"):
        assert _verdict_or_error(monkeypatch, times_out) is None

    warning = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert warning.exc_info and isinstance(warning.exc_info[1], TimeoutError)


def test_a_cancelled_request_still_stops_the_turn(monkeypatch):
    async def cancelled(**_):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        _verdict_or_error(monkeypatch, cancelled)
