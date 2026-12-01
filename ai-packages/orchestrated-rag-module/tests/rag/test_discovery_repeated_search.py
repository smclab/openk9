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

"""Niente ricerche identiche nello stesso turno (#2794).

Nelle registrazioni il Discovery ripeteva la stessa ricerca, nella stessa delega e fra deleghe
diverse, e otteneva gli stessi risultati: una chiamata a OpenSearch e un posto del tetto sprecati.
"""

import asyncio
import time

import pytest

from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.rag.agentic import discovery
from app.rag.agentic.contracts import DiscoveryUnanswerable, SubAgentRequest
from app.rag.agentic.deps import AgenticDeps


def _deps(retrieve_fn):
    deps = AgenticDeps(
        rag_configuration={},
        llm_configuration={},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
        allowed_domains=["hr", "legal"],
    )
    deps.retrieve_fn = retrieve_fn
    return deps


def _scripted(calls: list[dict], tool_returns: list):
    """Modello che chiama il retriever con gli argomenti di ``calls``, uno per passo, e annota
    in ``tool_returns`` cio' che il tool gli restituisce; finiti i passi, si dichiara
    unanswerable."""

    def model(messages, info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts[-1]
        if isinstance(last, ToolReturnPart):
            tool_returns.append(last.content)
        step = sum(
            1 for m in messages if isinstance(m, ModelResponse) for p in m.parts
            if isinstance(p, ToolCallPart)
        )
        if step < len(calls):
            return ModelResponse(parts=[ToolCallPart("retriever", calls[step])])
        unanswerable = next(t for t in info.output_tools if "Unanswerable" in t.name)
        return ModelResponse(parts=[ToolCallPart(unanswerable.name, {"reason": "nulla"})])

    return FunctionModel(model)


def _run(deps, calls, tool_returns):
    return asyncio.run(
        discovery.run_discovery(
            request=SubAgentRequest(question="q"),
            deps=deps,
            model=_scripted(calls, tool_returns),
        )
    )


def test_an_identical_search_is_not_run_again():
    # Scenario: una ricerca identica non si riesegue
    searches = []

    def retrieve(**kwargs):
        searches.append(kwargs["query"])
        return [{"document_id": f"d{len(searches)}", "content": "testo"}]

    tool_returns = []
    calls = [
        {"question": "ferie part-time"},
        {"question": "  Ferie   PART-TIME "},
        {"question": "permessi part-time"},
        {"question": "ferie orario ridotto"},
    ]
    outcome = _run(_deps(retrieve), calls, tool_returns)

    # OpenSearch non viene chiamato per la ripetizione...
    assert searches == ["ferie part-time", "permessi part-time", "ferie orario ridotto"]
    # ...il Discovery riceve l'avviso di cambiare termini...
    assert tool_returns[1] == discovery.SEARCH_ALREADY_DONE
    assert "different" in discovery.SEARCH_ALREADY_DONE
    # ...e ha ancora a disposizione le ricerche che non ha usato
    assert len(searches) == discovery.MAX_RETRIEVER_CALLS
    assert all(r.startswith("Candidate [") for i, r in enumerate(tool_returns) if i != 1)
    assert isinstance(outcome, DiscoveryUnanswerable)


def test_an_identical_search_from_another_delegation_is_not_run_again():
    searches = []

    def retrieve(**kwargs):
        searches.append(kwargs["query"])
        return [{"document_id": "d1", "content": "testo"}]

    deps = _deps(retrieve)
    first, second = [], []
    _run(deps, [{"question": "ferie part-time"}], first)
    _run(deps, [{"question": "Ferie part-time"}], second)

    assert searches == ["ferie part-time"]
    assert second == [discovery.SEARCH_ALREADY_DONE]


def test_the_same_text_with_other_filters_is_a_new_search():
    searches = []

    def retrieve(**kwargs):
        searches.append((kwargs["query"], kwargs["domains"]))
        return [{"document_id": "d1", "content": "testo"}]

    tool_returns = []
    calls = [
        {"question": "ferie part-time", "domains": ["hr"]},
        {"question": "ferie part-time", "domains": ["legal"]},
    ]
    _run(_deps(retrieve), calls, tool_returns)

    assert searches == [("ferie part-time", ["hr"]), ("ferie part-time", ["legal"])]


def test_two_identical_searches_in_the_same_response_run_once():
    # le tool call della stessa risposta girano in parallelo: la seconda copia non deve
    # arrivare a OpenSearch mentre la prima e' ancora in corso
    searches = []

    def retrieve(**kwargs):
        searches.append(kwargs["query"])
        time.sleep(0.05)
        return [{"document_id": "d1", "content": "testo"}]

    def model(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[
                ToolCallPart("retriever", {"question": "ferie part-time"}),
                ToolCallPart("retriever", {"question": "Ferie part-time"}),
            ])
        unanswerable = next(t for t in info.output_tools if "Unanswerable" in t.name)
        return ModelResponse(parts=[ToolCallPart(unanswerable.name, {"reason": "nulla"})])

    asyncio.run(discovery.run_discovery(
        request=SubAgentRequest(question="q"), deps=_deps(retrieve), model=FunctionModel(model),
    ))

    assert searches == ["ferie part-time"]


def test_a_failed_search_can_be_run_again():
    searches = []

    def retrieve(**kwargs):
        searches.append(kwargs["query"])
        if len(searches) == 1:
            raise RuntimeError("opensearch giu'")
        return [{"document_id": "d1", "content": "testo"}]

    deps = _deps(retrieve)
    with pytest.raises(RuntimeError):
        _run(deps, [{"question": "ferie part-time"}], [])
    second = []
    _run(deps, [{"question": "ferie part-time"}], second)

    assert searches == ["ferie part-time", "ferie part-time"]
    assert second[0].startswith("Candidate [")
