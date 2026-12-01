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

"""Niente documenti ripetuti nello stesso turno (#2793).

Ogni delega del Discovery cerca da capo: senza memoria del turno un chunk gia' consegnato
all'orchestratore torna fra i candidati, viene riconsegnato e il budget del turno lo conta due
volte. Il turno tiene i chunk consegnati e li esclude dalle ricerche successive; quelli visti dal
Discovery senza sceglierli restano cercabili.
"""

import asyncio

from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.rag.agentic import discovery
from app.rag.agentic.contracts import DiscoveryResult, SubAgentRequest
from app.rag.agentic.deps import AgenticDeps

CHUNK_1 = {"document_id": "ferie", "chunk_idx": 1, "content": "Le ferie si chiedono dal portale."}
CHUNK_7 = {"document_id": "ferie", "chunk_idx": 7, "content": "La richiesta va approvata."}
OTHER = {"document_id": "permessi", "chunk_idx": 2, "content": "I permessi brevi."}


def _deps(records, **llm_configuration):
    deps = AgenticDeps(
        rag_configuration={},
        llm_configuration=llm_configuration,
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
    )
    deps.retrieve_fn = lambda **_: [dict(rec) for rec in records]
    return deps


def _previews(text: str) -> list[str]:
    """Le anteprime dei candidati di un ritorno di ``retriever``: ogni blocco senza la riga
    «Candidate [n]»."""
    return [
        block.split("\n", 1)[1] for block in text.split("\n\n") if block.startswith("Candidate [")
    ]


def _delegate(deps, select):
    """Una delega: il Discovery cerca una volta e sceglie i candidati numero ``select``.

    Ritorna l'esito e le anteprime dei candidati che il Discovery ha visto."""
    seen = []

    def model(messages, info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts[-1]
        if isinstance(last, ToolReturnPart):
            seen.extend(_previews(last.content))
            selection = next(t for t in info.output_tools if "Selection" in t.name)
            return ModelResponse(
                parts=[ToolCallPart(selection.name, {"candidates": select})]
            )
        return ModelResponse(parts=[ToolCallPart("retriever", {"question": "ferie"})])

    outcome = asyncio.run(
        discovery.run_discovery(
            request=SubAgentRequest(question="ferie"), deps=deps, model=FunctionModel(model)
        )
    )
    return outcome, seen


def test_a_second_delegation_finds_new_text():
    deps = _deps([CHUNK_1])
    _delegate(deps, [1])

    deps.retrieve_fn = lambda **_: [dict(CHUNK_1), dict(CHUNK_7)]
    outcome, candidates = _delegate(deps, [1])

    assert CHUNK_1["content"] not in candidates
    assert CHUNK_7["content"] in candidates
    assert isinstance(outcome, DiscoveryResult)
    assert outcome.documents[0].content == CHUNK_7["content"]


def test_chunks_seen_but_not_chosen_stay_searchable():
    deps = _deps([CHUNK_1, OTHER])
    _delegate(deps, [1])

    _, candidates = _delegate(deps, [1])

    assert candidates == [OTHER["content"]]


def test_the_turn_budget_does_not_count_the_same_text_twice():
    deps = _deps([CHUNK_1], context_window=100_000)
    _delegate(deps, [1])
    after_first = deps.delivered_tokens

    deps.retrieve_fn = lambda **_: [dict(CHUNK_1), dict(CHUNK_7)]
    _delegate(deps, [1])

    added = deps.delivered_tokens - after_first
    assert added == len(CHUNK_7["content"]) / discovery.retrieval.TOKEN_SIZE


def test_a_text_search_excludes_the_delivered_text():
    # la ricerca testuale non ha chunk_idx: il record e' il testo intero del documento
    document = {"document_id": "ferie", "content": "Manuale ferie, testo intero."}
    deps = _deps([document])
    _delegate(deps, [1])

    _, candidates = _delegate(deps, [1])

    assert candidates == []
