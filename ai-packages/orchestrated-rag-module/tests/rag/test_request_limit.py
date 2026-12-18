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

"""Tetto di richieste al modello allineato al prompt (#2789).

Il tetto vale per ogni run dell'orchestratore (la risposta e la sua correzione) e si calcola dai
tetti che il codice impone gia': deleghe per richieste per delega, piu' un giro
dell'orchestratore per delega e la risposta finale con le sue riprove. Il Verifier gira fuori
dalla run e non conta. Si passa sempre, anche senza ``max_iterations``. Una correzione che lo
supera lascia la prima risposta, bocciata; una risposta che lo supera fa fallire il turno.
"""

import asyncio
import logging

import pytest
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.rag.agentic import discovery, orchestrator
from app.rag.agentic.deps import AgenticDeps

#: richieste di una delega: le ricerche piu' la selezione
PER_DELEGATION = discovery.MAX_RETRIEVER_CALLS + 1


def _deps(**rag_configuration):
    return AgenticDeps(
        rag_configuration=rag_configuration,
        llm_configuration={},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
    )


def _output(info: AgentInfo, name: str, args: dict) -> ModelResponse:
    tool = next(t for t in info.output_tools if name in t.name)
    return ModelResponse(parts=[ToolCallPart(tool.name, args)])


def _answer(info: AgentInfo, message: str) -> ModelResponse:
    return _output(info, "", {"status": "ok", "message": message, "used_sources": [1]})


def _rejected(info: AgentInfo) -> ModelResponse:
    claim = {"claim": "oltre 30 uffici", "action": "search"}
    return _output(info, "Failed", {"reason": "non supportata", "unsupported_claims": [claim]})


def _ok(info: AgentInfo) -> ModelResponse:
    return _output(info, "Ok", {})


def _discovery(messages, info: AgentInfo, unanswerable: set) -> ModelResponse:
    """Discovery che usa tutte le sue ricerche, poi dichiara la sotto-domanda non trovata (se e'
    in ``unanswerable``) o sceglie ``d1``."""
    responses = sum(isinstance(m, ModelResponse) for m in messages)
    if responses < discovery.MAX_RETRIEVER_CALLS:
        return ModelResponse(parts=[ToolCallPart("retriever", {"question": f"q{responses}"})])
    if messages[0].parts[-1].content in unanswerable:
        return _output(info, "Unanswerable", {"reason": "non trovato"})
    return _output(info, "Selection", {"candidates": [1]})


def _model(orchestrator_step, verdicts, unanswerable=()):
    """Un solo modello per orchestratore, Discovery e Verifier, come nell'entrypoint: risponde
    secondo l'agente che lo chiama. ``orchestrator_step(n, info)`` da' la risposta numero ``n``
    dell'orchestratore nel turno; ``verdicts`` sono i giudizi del Verifier sulle citazioni, in
    ordine; il giudizio di completezza, che gira insieme, approva sempre."""
    verdicts = list(verdicts)

    def model(messages, info: AgentInfo) -> ModelResponse:
        tools = {t.name for t in info.function_tools}
        if "retriever" in tools:
            return _discovery(messages, info, set(unanswerable))
        if "discover" in tools:
            n = sum(isinstance(m, ModelResponse) for m in messages)
            return orchestrator_step(n, info)
        if "Cited sources:" not in messages[0].parts[-1].content:
            return _ok(info)
        return verdicts.pop(0)(info)

    return FunctionModel(model)


def _turn(deps, model):
    """La risposta e il Verifier dopo la risposta, come nell'entrypoint."""
    deps.orchestrator_model = deps.discovery_model = model
    deps.retrieve_fn = lambda **_: [{"document_id": "d1", "content": "La rete conta 23 uffici."}]

    async def passes_guardrail(_message):
        return True

    async def turn():
        output, _, result = await orchestrator.run_orchestrator(
            question="quanti uffici?", deps=deps
        )
        return await orchestrator.verify_after_answer(
            output=output, result=result, deps=deps, passes_guardrail=passes_guardrail
        )

    return asyncio.run(turn())


# --------------------------------------------------------------------------- #
# Il calcolo                                                                   #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "configuration, answers",
    [
        ({}, 2),
        ({"max_iterations": 1}, 2),
        ({"max_iterations": 1, "enable_verifier": True}, 2),
        ({"max_iterations": 3, "enable_verifier": True}, 4),
    ],
)
def test_the_limit_comes_from_the_caps_of_the_code(configuration, answers):
    limits = orchestrator.build_usage_limits(configuration)

    # ogni delega: le sue richieste e il giro dell'orchestratore che la chiede;
    # poi la risposta finale con le sue riprove; il Verifier e' fuori dalla run
    delegations = orchestrator.MAX_DISCOVERIES_PER_TURN
    assert limits.request_limit == delegations * (PER_DELEGATION + 1) + answers


def test_the_limit_is_explicit_also_without_max_iterations():
    limits = orchestrator.build_usage_limits({})

    assert limits is not None
    assert limits.request_limit < 50  # il default implicito di PydanticAI


def test_the_limit_does_not_depend_on_the_parallel_searches():
    base = {"max_iterations": 1}

    assert (
        orchestrator.build_usage_limits(base).request_limit
        == orchestrator.build_usage_limits(
            {**base, "parallel_discovery": True, "max_parallel_subtasks": 4}
        ).request_limit
    )


# --------------------------------------------------------------------------- #
# Scenario: una strada prevista dal prompt non supera il tetto                 #
# --------------------------------------------------------------------------- #
def test_a_path_allowed_by_the_prompt_stays_within_the_limit():
    """``max_iterations`` a 1 e il Verifier acceso: l'orchestratore riformula dopo un «non
    trovato», il Verifier boccia, la correzione cerca di nuovo. 21 richieste: 5
    dell'orchestratore, 12 di tre deleghe, 4 del Verifier (due giudizi per verifica)."""

    def steps(n, info):
        if n == 0:
            return ModelResponse(parts=[ToolCallPart("discover", {"question": "uffici"})])
        if n == 1:
            return ModelResponse(parts=[ToolCallPart("discover", {"question": "sedi"})])
        if n == 2:
            return _answer(info, "risposta 1")
        if n == 3:
            return ModelResponse(parts=[ToolCallPart("discover", {"question": "30 uffici"})])
        return _answer(info, "risposta 2")

    deps = _deps(max_iterations=1, enable_verifier=True)

    output, _, verification, replaced = _turn(
        deps, _model(steps, [_rejected, _ok], unanswerable={"uffici"})
    )

    assert (output.message, verification["outcome"], replaced) == ("risposta 2", "verified", True)
    assert deps.discoveries_run == 3
    assert deps.usage.requests == 21


# --------------------------------------------------------------------------- #
# Scenario: superare il tetto                                                  #
# --------------------------------------------------------------------------- #
def _correction_over_the_limit(deps):
    """L'orchestratore risponde, il Verifier boccia, e la correzione non smette di delegare."""

    def steps(n, info):
        if n == 0:
            return _answer(info, "prima risposta")
        return ModelResponse(parts=[ToolCallPart("discover", {"question": f"q{n}"})])

    return _turn(deps, _model(steps, [_rejected]))


def test_a_correction_over_the_limit_leaves_the_first_answer_rejected(caplog):
    deps = _deps(max_iterations=1, enable_verifier=True)

    with caplog.at_level(logging.WARNING, logger="app"):
        output, result, verification, replaced = _correction_over_the_limit(deps)

    assert output.message == "prima risposta"
    assert result.output.message == "prima risposta"
    assert verification == {"outcome": "rejected", "reason": "non supportata"}
    assert replaced is False
    assert any("resta la risposta bocciata" in r.getMessage() for r in caplog.records)


def test_the_correction_stops_at_its_own_limit():
    deps = _deps(max_iterations=1, enable_verifier=True)

    _correction_over_the_limit(deps)

    limit = orchestrator.build_usage_limits(deps.rag_configuration).request_limit
    # la risposta, i due giudizi del Verifier, poi la correzione fino al suo tetto
    assert deps.usage.requests == 1 + 2 + limit


def test_an_answer_over_the_limit_still_fails_the_turn():
    def steps(n, info):
        return ModelResponse(parts=[ToolCallPart("discover", {"question": f"q{n}"})])

    with pytest.raises(UsageLimitExceeded):
        _turn(_deps(), _model(steps, []))
