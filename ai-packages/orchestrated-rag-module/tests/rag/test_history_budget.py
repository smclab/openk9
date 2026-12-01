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

"""Il budget di contesto del turno conta anche la history e il prompt.

L'orchestratore rilegge a ogni richiesta la history, che per un utente loggato porta domande e
risposte intere dei turni prima. Un budget che riparte da zero a ogni turno lasciava arrivare
al modello una richiesta oltre la sua finestra.
"""

import asyncio
import json
import re

from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from app.rag.agentic import orchestrator, retrieval
from app.rag.agentic.contracts import DiscoverySelection
from app.rag.agentic.deps import AgenticDeps
from app.rag.agentic.persistence import deserialize_messages, serialize_messages

CONTEXT_WINDOW = 32_000


def _chars(tokens: int) -> int:
    return int(tokens * retrieval.TOKEN_SIZE)


def _deps(documents: list[dict]) -> AgenticDeps:
    def select_all(messages, info: AgentInfo) -> ModelResponse:
        if messages[-1].parts[-1].part_kind == "tool-return":
            selection = next(t for t in info.output_tools if "Selection" in t.name)
            numbers = list(range(1, len(documents) + 1))
            selected = DiscoverySelection(candidates=numbers).model_dump()
            return ModelResponse(parts=[ToolCallPart(selection.name, selected)])
        return ModelResponse(parts=[ToolCallPart("retriever", {"question": "cerca"})])

    return AgenticDeps(
        rag_configuration={},
        llm_configuration={"context_window": CONTEXT_WINDOW},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
        discovery_model=FunctionModel(select_all),
        retrieve_fn=lambda **_: [dict(d) for d in documents],
    )


def _request_tokens(messages) -> float:
    """Token stimati della richiesta che arriva al modello: istruzioni e testo di ogni parte."""
    chars = 0
    for message in messages:
        if isinstance(message, ModelRequest):
            chars += len(message.instructions or "")
        for part in message.parts:
            if isinstance(part, ToolReturnPart):
                chars += len(part.model_response_str())
            elif isinstance(part, ToolCallPart):
                chars += len(part.args_as_json_str())
            else:
                chars += len(str(getattr(part, "content", "")))
    return chars / retrieval.TOKEN_SIZE


def _turn(question: str, documents: list[dict], history=None, answer: str = "risposta"):
    """Un turno in cui l'orchestratore delega una ricerca e poi risponde. Ritorna le richieste
    arrivate al modello, gli esiti del Discovery e la history da salvare."""
    requests, outcomes = [], []

    def orchestrate(messages, info: AgentInfo) -> ModelResponse:
        requests.append(list(messages))
        last = messages[-1].parts[-1]
        if isinstance(last, ToolReturnPart):
            outcomes.append(last.content)
            final = {"message": answer, "used_document_ids": [], "status": "ok"}
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])
        return ModelResponse(parts=[ToolCallPart("discover", {"question": question})])

    _, _, result = asyncio.run(
        orchestrator.run_orchestrator(
            question=question,
            deps=_deps(documents),
            message_history=history,
            model=FunctionModel(orchestrate),
        )
    )
    # come lo store degli utenti loggati: salvata e riletta al turno dopo
    saved = deserialize_messages(json.loads(json.dumps(serialize_messages(result.all_messages()))))
    return requests, outcomes, saved


def _delivered(outcome: str) -> int:
    """Documenti consegnati nel risultato di ``discover``: un blocco «Source [n]» ciascuno."""
    return len(re.findall(r"^Source \[\d+\]", outcome, re.MULTILINE))


def _first_turn():
    first = [{"document_id": "doc-1", "content": "a" * _chars(20_000)}]
    # la history salvata tiene dei documenti solo numero e titolo: la riempie una risposta lunga
    _, outcomes, history = _turn("Quali sono le ferie?", first, answer="a" * _chars(20_000))
    assert _delivered(outcomes[0]) == 1  # 20.000 token stanno nel primo turno
    return history


def test_a_follow_up_does_not_exceed_the_model_window():
    history = _first_turn()

    second = [{"document_id": "doc-2", "content": "b" * _chars(20_000)}]
    requests, outcomes, _ = _turn("E i permessi?", second, history)

    assert all(_request_tokens(r) <= CONTEXT_WINDOW for r in requests)
    assert outcomes[0] == "unanswerable: context budget of this turn exhausted"


def test_with_little_room_left_fewer_documents_are_delivered():
    history = _first_turn()

    second = [{"document_id": f"doc-{n}", "content": "c" * _chars(1_500)} for n in range(2, 6)]
    requests, outcomes, _ = _turn("E i permessi?", second, history)

    assert all(_request_tokens(r) <= CONTEXT_WINDOW for r in requests)
    assert 0 < _delivered(outcomes[0]) < len(second)


def test_without_history_the_documents_fill_the_turn_budget_as_before():
    documents = [{"document_id": f"doc-{n}", "content": "c" * _chars(1_500)} for n in range(4)]
    _, outcomes, _ = _turn("Quali sono le ferie?", documents)

    assert _delivered(outcomes[0]) == len(documents)


def test_the_streaming_path_counts_the_history_too():
    history = _first_turn()
    outcomes = []

    async def stream_function(messages, info: AgentInfo):
        last = messages[-1].parts[-1]
        if isinstance(last, ToolReturnPart):
            outcomes.append(last.content)
            final = {"message": "risposta", "used_document_ids": [], "status": "ok"}
            yield {0: DeltaToolCall(name=info.output_tools[0].name, json_args=json.dumps(final))}
        else:
            yield {0: DeltaToolCall(name="discover", json_args='{"question": "E i permessi?"}')}

    second = [{"document_id": "doc-2", "content": "b" * _chars(20_000)}]

    async def run():
        async with orchestrator.stream_orchestrator(
            question="E i permessi?",
            deps=_deps(second),
            message_history=history,
            model=FunctionModel(stream_function=stream_function),
        ) as stream:
            async for _ in stream.deltas():
                pass
            return await stream.finalize()

    asyncio.run(run())

    assert outcomes[0] == "unanswerable: context budget of this turn exhausted"
