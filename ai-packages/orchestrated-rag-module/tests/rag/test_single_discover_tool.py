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

"""Un solo tool di ricerca (#2788): ``discover``, che il modello puo' chiamare piu' volte nella
stessa risposta.

Le ricerche contemporanee hanno un tetto nel codice: ``max_parallel_subtasks`` con
``parallel_discovery``, una alla volta senza. Il flag sceglie le istruzioni di delega con il
segnaposto del prompt, e il parallel tool calling resta acceso. Un guasto della ricerca esce
dalla run come errore, anche con piu' ricerche nella stessa risposta.
"""

import asyncio

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from app.rag.agentic import discovery, orchestrator
from app.rag.agentic.contracts import DiscoveredDocument, DiscoveryResult
from app.rag.agentic.deps import AgenticDeps


def _deps(**rag_configuration):
    return AgenticDeps(
        rag_configuration=rag_configuration,
        llm_configuration={},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
    )


def _result(document_id):
    return DiscoveryResult(
        documents=[DiscoveredDocument(document_id=document_id, content=f"testo {document_id}")]
    )


def _final(info: AgentInfo, status="ok", message="confronto") -> ModelResponse:
    args = {"status": status, "message": message, "used_document_ids": []}
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])


def _many_discovers(questions):
    """Orchestratore che chiede un ``discover`` per sotto-domanda, tutti nella stessa risposta, e
    poi risponde. Ritorna il modello e la lista dei risultati dei tool, per le asserzioni."""
    returned = []

    def model(messages, info: AgentInfo) -> ModelResponse:
        returns = [
            part
            for message in messages
            for part in message.parts
            if isinstance(part, ToolReturnPart) and part.tool_name == "discover"
        ]
        if not returns:
            calls = [
                ToolCallPart("discover", {"question": q}, tool_call_id=f"c{i}")
                for i, q in enumerate(questions)
            ]
            return ModelResponse(parts=calls)
        returned.extend(part.content for part in returns)
        return _final(info)

    return FunctionModel(model), returned


def _run(deps, model):
    return asyncio.run(orchestrator.run_orchestrator(question="confronta", deps=deps, model=model))


def _peak_of_concurrent_discoveries(monkeypatch, deps, questions):
    running, peak, searched = [0], [0], []

    async def fake_discovery(*, request, deps, usage=None, model=None):
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        await asyncio.sleep(0.01)
        running[0] -= 1
        searched.append(request.question)
        return _result(request.question)

    monkeypatch.setattr(discovery, "run_discovery", fake_discovery)
    model, _ = _many_discovers(questions)
    _run(deps, model)
    return peak[0], sorted(searched)


# --------------------------------------------------------------------------- #
# Un solo tool, parallel tool calling acceso                                   #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("parallel_discovery", [False, True])
def test_discover_is_the_only_search_tool(parallel_discovery):
    agent = orchestrator.build_orchestrator(TestModel(), parallel_discovery=parallel_discovery)

    assert set(agent._function_toolset.tools) == {"discover"}


@pytest.mark.parametrize("parallel_discovery", [False, True])
def test_parallel_tool_calls_stay_available(parallel_discovery):
    agent = orchestrator.build_orchestrator(TestModel(), parallel_discovery=parallel_discovery)

    assert (agent.model_settings or {}).get("parallel_tool_calls") is not False


# --------------------------------------------------------------------------- #
# Il prompt                                                                    #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "parallel_discovery, instruction",
    [
        (False, orchestrator.SINGLE_DISCOVER_INSTRUCTION),
        (True, orchestrator.PARALLEL_DISCOVER_INSTRUCTION),
    ],
)
def test_the_flag_fills_the_placeholder_of_the_prompt(parallel_discovery, instruction):
    prompt = orchestrator._build_system_prompt(
        bypass_rag=False, prompt_no_rag=None, parallel_discovery=parallel_discovery
    )

    assert prompt.startswith(
        orchestrator.ORCHESTRATOR_PROMPT_TEMPLATE.format(discovery_mode=instruction)
    )
    assert "discover_many" not in prompt


def test_the_parallel_instruction_does_not_forbid_the_fan_out():
    prompt = orchestrator._build_system_prompt(
        bypass_rag=False, prompt_no_rag=None, parallel_discovery=True
    )

    assert "do not fan out" not in prompt
    assert "same response" in prompt


# --------------------------------------------------------------------------- #
# Tetto alle ricerche contemporanee                                            #
# --------------------------------------------------------------------------- #
def test_with_the_flag_the_discovers_of_a_response_run_at_most_max_parallel_subtasks(
    monkeypatch,
):
    deps = _deps(parallel_discovery=True, max_parallel_subtasks=2)

    peak, searched = _peak_of_concurrent_discoveries(monkeypatch, deps, ["A", "B", "C", "D"])

    assert peak == 2
    assert searched == ["A", "B", "C", "D"]


def test_without_the_flag_the_discovers_of_a_response_run_one_at_a_time(monkeypatch):
    peak, searched = _peak_of_concurrent_discoveries(monkeypatch, _deps(), ["A", "B", "C"])

    assert peak == 1
    assert searched == ["A", "B", "C"]


def test_the_turn_budget_counts_the_discovers_of_one_response(monkeypatch):
    async def fake_discovery(*, request, deps, usage=None, model=None):
        return _result(request.question)

    monkeypatch.setattr(discovery, "run_discovery", fake_discovery)
    model, returned = _many_discovers(["A", "B", "C"])
    deps = _deps(parallel_discovery=True, max_parallel_subtasks=4)
    deps.discoveries_run = orchestrator.MAX_DISCOVERIES_PER_TURN - 1

    _run(deps, model)

    assert deps.discoveries_run == orchestrator.MAX_DISCOVERIES_PER_TURN
    assert sum(r == orchestrator.DISCOVERY_LIMIT_REACHED for r in returned) == 2


def test_parallel_discovers_publish_the_discovering_phase_once(monkeypatch):
    async def fake_discovery(*, request, deps, usage=None, model=None):
        return _result(request.question)

    monkeypatch.setattr(discovery, "run_discovery", fake_discovery)
    model, _ = _many_discovers(["A", "B"])
    deps = _deps(parallel_discovery=True)
    phases = []
    deps.status_sink = phases.append

    _run(deps, model)

    assert phases == ["discovering"]


def test_parallel_discovers_stay_within_the_request_limit():
    """Con ``max_iterations`` a 1 il tetto di richieste regge quattro deleghe nella stessa
    risposta: ogni Discovery fa le sue ricerche e la selezione, sull'``usage`` condiviso."""
    model, returned = _many_discovers(["A", "B", "C", "D"])
    deps = _deps(parallel_discovery=True, max_parallel_subtasks=4, max_iterations=1)
    deps.retrieve_fn = lambda **_: [{"document_id": "d1", "content": "testo"}]

    def selector(messages, info: AgentInfo) -> ModelResponse:
        searches = sum(
            isinstance(part, ToolReturnPart) for message in messages for part in message.parts
        )
        if searches < discovery.MAX_RETRIEVER_CALLS:
            return ModelResponse(parts=[ToolCallPart("retriever", {"question": "q"})])
        selection = next(t for t in info.output_tools if "Selection" in t.name)
        return ModelResponse(parts=[ToolCallPart(selection.name, {"candidates": [1]})])

    deps.discovery_model = FunctionModel(selector)

    output, _, _ = _run(deps, model)

    assert output.status == "ok"
    assert len(returned) == 4


# --------------------------------------------------------------------------- #
# Scenario: un guasto della ricerca arriva come errore                         #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("parallel_discovery", [False, True])
def test_a_search_failure_arrives_as_an_error(parallel_discovery):
    """OpenSearch irraggiungibile, l'orchestratore cerca due cose nello stesso giro: la run
    fallisce con il guasto (l'entrypoint lo manda come evento ERROR), invece di una risposta che
    dice che i documenti non ne parlano. Il modello usa i tool di ricerca che trova."""

    def unreachable(**_):
        raise ConnectionError("OpenSearch unreachable")

    def orchestrator_model(messages, info: AgentInfo) -> ModelResponse:
        if any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts):
            return _final(info, "unanswerable", "I documenti non ne parlano.")
        questions = ["ferie", "permessi"]
        if any(t.name == "discover_many" for t in info.function_tools):
            requests = [{"question": q} for q in questions]
            return ModelResponse(parts=[ToolCallPart("discover_many", {"requests": requests})])
        return ModelResponse(
            parts=[
                ToolCallPart("discover", {"question": q}, tool_call_id=f"c{i}")
                for i, q in enumerate(questions)
            ]
        )

    def searches(messages, info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart("retriever", {"question": "q"})])

    deps = _deps(parallel_discovery=parallel_discovery)
    deps.retrieve_fn = unreachable
    deps.discovery_model = FunctionModel(searches)

    with pytest.raises(ConnectionError):
        _run(deps, FunctionModel(orchestrator_model))
