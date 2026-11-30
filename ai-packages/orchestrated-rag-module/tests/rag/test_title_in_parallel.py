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
Il titolo della chat in parallelo alla risposta (#2798).

Al primo turno di un utente loggato la chiamata del titolo parte subito dopo il guardrail
d'ingresso, dalla sola domanda: a risposta finita TITLE, DOCUMENT ed END non aspettano una
chiamata al modello partita dopo l'ultima parola. Se la chiamata fallisce il titolo e' la
domanda e il turno si salva; se il turno fallisce o il client se ne va, il task si annulla.
"""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from app.rag.agentic import entrypoint, orchestrator
from app.rag.agentic.contracts import OrchestratorOutput
from app.rag.agentic.deps import AgenticDeps
from app.rag.agentic.streaming import CHUNK_SIZE

QUESTION = "Quali sono gli orari della biblioteca?"
ANSWER = "La biblioteca apre alle 9."
# oltre questo tempo un passo che dovrebbe essere gia' avvenuto non avverra' piu'
WAIT = 2


def _deps(title_function):
    return AgenticDeps(
        rag_configuration={"enable_intent_detection": False},
        llm_configuration={},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
        orchestrator_model=FunctionModel(title_function),
        user_id="user-1",
        chat_id="chat-1",
    )


def _fake_orchestrator(monkeypatch, deltas):
    """L'orchestratore in streaming, con i delta della risposta dati dal test."""

    @asynccontextmanager
    async def fake_stream_orchestrator(*, question, deps, message_history):
        result = MagicMock()
        result.all_messages.return_value = []

        async def finalize():
            return OrchestratorOutput(status="ok", message=ANSWER, used_document_ids=[]), [], result

        yield SimpleNamespace(deltas=deltas, finalize=finalize)

    monkeypatch.setattr(orchestrator, "stream_orchestrator", fake_stream_orchestrator)


def _turn(deps, store):
    return entrypoint.run_turn(
        rag_type="CHAT_RAG",
        search_text=QUESTION,
        deps=deps,
        store=store,
        chat_id="chat-1",
        user_id="user-1",
        chat_sequence_number=1,
        retrieve_from_uploaded_documents=False,
        enable_conversation_title=True,
    )


def test_the_title_is_generated_while_the_answer_is_written(monkeypatch):
    """Scenario: le fonti non aspettano il titolo. La risposta non finisce finche' la chiamata
    del titolo non e' partita: se il titolo partisse a risposta finita il turno resterebbe
    fermo."""
    title_started = asyncio.Event()
    title_prompts = []

    async def title_function(messages, info):
        title_started.set()
        title_prompts.append(messages[-1].parts[-1].content)
        return ModelResponse(parts=[TextPart("Orari biblioteca")])

    async def deltas():
        await asyncio.wait_for(title_started.wait(), WAIT)
        yield ANSWER

    _fake_orchestrator(monkeypatch, deltas)
    store = MagicMock()

    async def collect():
        return [json.loads(event) async for event in _turn(_deps(title_function), store)]

    events = asyncio.run(collect())

    types = [event["type"] for event in events]
    assert types[-2:] == ["TITLE", "END"]
    assert events[-2]["chunk"] == "Orari biblioteca"
    # dalla sola domanda: la risposta non c'e' ancora quando il titolo parte
    assert QUESTION in title_prompts[0]
    assert ANSWER not in title_prompts[0]
    assert store.save_turn.call_args.kwargs["conversation_title"] == "Orari biblioteca"


def test_a_failed_title_falls_back_to_the_question_and_the_turn_is_saved(monkeypatch):
    """Scenario: un titolo fallito non fa perdere il turno."""

    async def title_function(messages, info):
        raise RuntimeError("provider down")

    async def deltas():
        yield ANSWER

    _fake_orchestrator(monkeypatch, deltas)
    store = MagicMock()

    async def collect():
        return [json.loads(event) async for event in _turn(_deps(title_function), store)]

    events = asyncio.run(collect())

    types = [event["type"] for event in events]
    assert "ERROR" not in types
    assert "TITLE" not in types
    assert types[-1] == "END"
    store.save_turn.assert_called_once()
    assert store.save_turn.call_args.kwargs["conversation_title"] == QUESTION


def _slow_title(title_started, cancelled):
    async def title_function(messages, info):
        title_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    return title_function


def test_a_failed_turn_cancels_the_title(monkeypatch):
    title_started = asyncio.Event()
    cancelled = []

    async def deltas():
        await asyncio.wait_for(title_started.wait(), WAIT)
        raise RuntimeError("orchestrator down")
        yield  # pragma: no cover

    _fake_orchestrator(monkeypatch, deltas)

    async def scenario():
        with pytest.raises(RuntimeError, match="orchestrator down"):
            async for _ in _turn(_deps(_slow_title(title_started, cancelled)), MagicMock()):
                pass
        await asyncio.sleep(0)

    asyncio.run(scenario())

    assert cancelled == [True]


def test_a_client_that_goes_away_cancels_the_title(monkeypatch):
    """Il turno e' un generator di streaming: chiuso a meta', non lascia il titolo orfano."""
    title_started = asyncio.Event()
    cancelled = []

    async def deltas():
        await asyncio.wait_for(title_started.wait(), WAIT)
        yield "x" * CHUNK_SIZE  # un CHUNK intero, che esce senza aspettare altri delta
        await asyncio.Event().wait()

    _fake_orchestrator(monkeypatch, deltas)
    store = MagicMock()

    async def scenario():
        turn = _turn(_deps(_slow_title(title_started, cancelled)), store)
        async for event in turn:
            if json.loads(event)["type"] == "CHUNK":
                break
        await turn.aclose()
        await asyncio.sleep(0)

    asyncio.run(scenario())

    assert cancelled == [True]
    store.save_turn.assert_not_called()
