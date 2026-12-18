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

"""Verifier e ciclo di riparazione dell'orchestratore.

Nella sweep S5 il Verifier bocciava risposte corrette perche' vedeva solo i primi 1.500 caratteri
dei documenti citati, mentre l'orchestratore li aveva letti interi; il motivo del rifiuto tornava
come testo libero, e l'orchestratore riscriveva la stessa risposta senza cercare di nuovo; a
riprove esaurite l'utente riceveva un errore. Qui:

- il Verifier giudica sugli stessi documenti consegnati all'orchestratore, interi;
- il rifiuto elenca le affermazioni non supportate con l'azione di riparazione (cercare/togliere);
- il messaggio di riprova dice all'orchestratore come riparare;
- la correzione, dopo la risposta (#2784), e' una sola.
"""

import asyncio

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from app.rag.agentic import citations, discovery, orchestrator, verifier
from app.rag.agentic.contracts import (
    OrchestratorOutput,
    SubAgentRequest,
    UnsupportedClaim,
    VerificationFailed,
)
from app.rag.agentic.deps import AgenticDeps

LONG_TEXT = "Sedi a Roma e Milano. " + "x" * 3000 + " La rete copre 23 citta'."


def _deps(**rag_configuration):
    return AgenticDeps(
        rag_configuration=rag_configuration,
        llm_configuration={},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
    )


def _final(info: AgentInfo, message: str) -> ModelResponse:
    args = {"status": "ok", "message": message, "used_document_ids": ["d1"]}
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])


# --------------------------------------------------------------------------- #
# Cosa vede il Verifier                                                        #
# --------------------------------------------------------------------------- #
def test_discovery_records_the_documents_delivered_to_the_orchestrator():
    deps = _deps()
    deps.retrieve_fn = lambda **_: [
        {"document_id": "d1", "content": LONG_TEXT},
        {"document_id": "d2", "content": "candidato scartato"},
    ]

    def selector(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("retriever", {"question": "sedi"})])
        selection = next(t for t in info.output_tools if "Selection" in t.name)
        return ModelResponse(parts=[ToolCallPart(selection.name, {"candidates": [1]})])

    asyncio.run(
        discovery.run_discovery(
            request=SubAgentRequest(question="sedi"), deps=deps, model=FunctionModel(selector)
        )
    )

    assert deps.delivered_ids == ["d1"]


def test_verifier_sees_the_delivered_documents_in_full():
    deps = _deps()
    deps.discovered = {
        "d1": {"content": LONG_TEXT, "title": "Sedi"},
        "d2": {"content": "candidato scartato", "title": "Altro"},
    }
    deps.delivered_ids = ["d1"]
    citations.deliver(deps, "d1", LONG_TEXT)

    rendered = verifier._render_documents(deps, OrchestratorOutput(status="ok", message="x"))

    assert LONG_TEXT in rendered
    assert "candidato scartato" not in rendered


def test_verifier_runs_at_temperature_zero():
    assert verifier.build_verifier_agent(TestModel()).model_settings["temperature"] == 0


# --------------------------------------------------------------------------- #
# Dal rifiuto alla riparazione                                                 #
# --------------------------------------------------------------------------- #
def test_repair_instructions_say_what_to_do_with_each_claim():
    verdict = VerificationFailed(
        reason="numeri non supportati",
        unsupported_claims=[
            UnsupportedClaim(claim="oltre 30 uffici", action="search"),
            UnsupportedClaim(claim="fondata nel 1990", action="remove"),
        ],
    )

    text = orchestrator.repair_instructions(verdict)

    assert "numeri non supportati" in text
    search_line = next(line for line in text.splitlines() if "oltre 30 uffici" in line)
    remove_line = next(line for line in text.splitlines() if "fondata nel 1990" in line)
    assert "`discover`" in search_line
    assert "remove" in remove_line.lower()


def test_the_correction_prompt_carries_the_repair_instructions():
    """Dopo la risposta (#2784) la correzione e' un nuovo giro dell'orchestratore, che riprende
    la run della risposta con le istruzioni di riparazione."""
    verdict = VerificationFailed(
        reason="non supportata",
        unsupported_claims=[UnsupportedClaim(claim="oltre 30 uffici", action="search")],
    )
    prompts = []

    def answer(messages, info: AgentInfo) -> ModelResponse:
        prompts.append(messages[-1].parts[-1].content)
        return _final(info, "risposta corretta")

    deps = _deps(enable_verifier=True)
    first = asyncio.run(
        orchestrator.run_orchestrator(question="q", deps=deps, model=FunctionModel(answer))
    )[2]
    corrected = asyncio.run(
        orchestrator.correct_answer(
            verdict=verdict, result=first, deps=deps, model=FunctionModel(answer)
        )
    )

    assert corrected.output.message == "risposta corretta"
    assert "oltre 30 uffici" in prompts[-1]
    assert "`discover`" in prompts[-1]
    assert deps.question == "q"


# --------------------------------------------------------------------------- #
# Budget di richieste                                                          #
# --------------------------------------------------------------------------- #
def test_usage_budget_covers_a_repair_with_a_new_discover():
    """La correzione e' una run a se', con il suo tetto: tutte le deleghe, ognuna fino a
    MAX_RETRIEVER_CALLS + 1 richieste del Discovery (ricerche + selezione) e un giro
    dell'orchestratore, poi la risposta con la sua riprova. Il Verifier e' fuori dalla run."""
    limits = orchestrator.build_usage_limits({"max_iterations": 1, "enable_verifier": True})

    per_discovery = discovery.MAX_RETRIEVER_CALLS + 1
    delegations = orchestrator.MAX_DISCOVERIES_PER_TURN
    assert limits.request_limit == delegations * (per_discovery + 1) + 2


def test_the_verifier_runs_only_when_enabled_and_with_retrieval():
    assert orchestrator.verifier_enabled({"enable_verifier": True})
    assert not orchestrator.verifier_enabled({})
    assert not orchestrator.verifier_enabled({"enable_verifier": True, "bypass_rag": True})
