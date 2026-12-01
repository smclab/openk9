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

"""Correzioni mirate (#2786).

Quando il Verifier chiede di cercare una frase, la delega di correzione la porta al Discovery dal
codice, negli ``hints``, non solo nella riformulazione del modello; la ricerca di correzione non
ritrova i chunk gia' consegnati nel turno (#2793).
"""

import asyncio

from pydantic_ai.messages import (
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.rag.agentic import orchestrator
from app.rag.agentic.contracts import UnsupportedClaim, VerificationFailed, VerificationOk
from app.rag.agentic.deps import AgenticDeps

CLAIM = "vanno chieste con 15 giorni di anticipo [2]"
CHUNK_1 = {
    "document_id": "manuale-ferie",
    "chunk_idx": 1,
    "content": "Le ferie si chiedono dal portale HR.",
}
CHUNK_7 = {
    "document_id": "manuale-ferie",
    "chunk_idx": 7,
    "content": "Le ferie vanno chieste con 15 giorni di anticipo.",
}


def _previews(text: str) -> list[str]:
    """Le anteprime dei candidati di un ritorno di ``retriever``: ogni blocco senza la riga
    «Candidate [n]»."""
    return [
        block.split("\n", 1)[1] for block in text.split("\n\n") if block.startswith("Candidate [")
    ]


class _Turn:
    """Un turno con il Verifier dopo la risposta (#2784): prima delega, risposta, giudizio del
    Verifier in ``verdicts`` (una risposta bocciata, poi la promuove), una delega nella correzione.

    L'orchestratore delega sempre la stessa sotto-domanda vaga, senza hints. La prima ricerca
    trova il chunk 1 del manuale, le successive anche il chunk 7; il Discovery sceglie il manuale.
    Registra, per ogni delega, il prompt ricevuto dal Discovery e le anteprime dei candidati."""

    def __init__(self, monkeypatch, verdicts, *, parallel=False):
        self.prompts, self.candidates, self.verdicts = [], [], list(verdicts)
        self.parallel = parallel
        self.deps = AgenticDeps(
            rag_configuration={
                "enable_verifier": True,
                "max_iterations": 2,
                "parallel_discovery": parallel,
            },
            llm_configuration={},
            opensearch_host="http://os",
            grpc_host_datasource="ds:9000",
            grpc_host_embedding="em:9000",
            tenant_id="t1",
            discovery_model=FunctionModel(self._discovery),
            orchestrator_model=FunctionModel(self._orchestrator),
        )
        self.deps.retrieve_fn = lambda **_: [
            dict(rec) for rec in ([CHUNK_1] if len(self.prompts) < 2 else [CHUNK_1, CHUNK_7])
        ]
        monkeypatch.setattr(orchestrator.verifier, "verify", self._verify)

    async def _verify(self, **_):
        if self.verdicts:
            return VerificationFailed(
                reason="non supportata", unsupported_claims=self.verdicts.pop(0)
            )
        return VerificationOk()

    def _discovery(self, messages, info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts[-1]
        if isinstance(last, ToolReturnPart):
            self.candidates.append(_previews(last.content))
            selection = next(t for t in info.output_tools if "Selection" in t.name)
            return ModelResponse(
                parts=[ToolCallPart(selection.name, {"candidates": [1]})]
            )
        self.prompts.append(
            next(p.content for p in messages[0].parts if isinstance(p, UserPromptPart))
        )
        return ModelResponse(parts=[ToolCallPart("retriever", {"question": "ferie"})])

    def _orchestrator(self, messages, info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts[-1]
        if isinstance(last, UserPromptPart):
            sub = {"question": "ferie", "hints": ""}
            if self.parallel:
                return ModelResponse(parts=[ToolCallPart("discover_many", {"requests": [sub]})])
            return ModelResponse(parts=[ToolCallPart("discover", {"request": sub})])
        args = {
            "status": "ok",
            "message": f"Le ferie {CLAIM}.",
            "used_document_ids": ["manuale-ferie"],
        }
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    def run(self):
        async def passes_guardrail(_message):
            return True

        async def turn():
            output, _, result = await orchestrator.run_orchestrator(
                question="come chiedo le ferie?", deps=self.deps
            )
            output, *_ = await orchestrator.verify_after_answer(
                output=output, result=result, deps=self.deps, passes_guardrail=passes_guardrail
            )
            return output

        return asyncio.run(turn())


def test_the_repair_finds_the_missing_passage(monkeypatch):
    turn = _Turn(monkeypatch, [[UnsupportedClaim(claim=CLAIM, action="search")]])

    output = turn.run()

    first, repair = turn.prompts
    assert CLAIM not in first
    assert CLAIM in repair
    # il chunk 1, gia' consegnato, non torna fra i candidati della correzione; il chunk 7 si'
    assert turn.candidates[1] == [CHUNK_7["content"]]
    assert ("manuale-ferie", CHUNK_7["content"]) in turn.deps.delivered_chunks
    assert output.status == "ok"


def test_claims_to_remove_do_not_become_hints(monkeypatch):
    turn = _Turn(
        monkeypatch,
        [
            [
                UnsupportedClaim(claim=CLAIM, action="search"),
                UnsupportedClaim(claim="fondata nel 1990", action="remove"),
            ]
        ],
    )

    turn.run()

    assert CLAIM in turn.prompts[1]
    assert "fondata nel 1990" not in turn.prompts[1]


def test_a_delegation_before_any_rejection_has_no_repair_hints(monkeypatch):
    turn = _Turn(monkeypatch, [])

    turn.run()

    assert turn.prompts == ["ferie"]


def test_the_parallel_repair_delegation_receives_the_claim_too(monkeypatch):
    turn = _Turn(monkeypatch, [[UnsupportedClaim(claim=CLAIM, action="search")]], parallel=True)

    turn.run()

    assert CLAIM not in turn.prompts[0]
    assert CLAIM in turn.prompts[1]
