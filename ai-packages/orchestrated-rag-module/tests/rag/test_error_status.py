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

"""Lo stato di errore lo decide il codice, non il modello.

Un guasto vero e' un'eccezione: interrompe la run e arriva al frontend come evento ERROR (vedi
``test_error_events.py``); il modello non la vede mai. Con ``status: "error"`` nel contratto
l'unico effetto di un errore dichiarato dal modello era saltare il Verifier e arrivare al
frontend come risposta normale. Un tool che risponde «limite raggiunto» o «nessun risultato»
non e' un guasto.
"""

import asyncio

import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelResponse, RetryPromptPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.rag.agentic import entrypoint, orchestrator
from app.rag.agentic.contracts import OrchestratorOutput, VerificationOk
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


def test_status_accepts_only_ok_and_unanswerable():
    for status in ("ok", "unanswerable"):
        OrchestratorOutput(status=status, message="m")

    with pytest.raises(ValidationError):
        OrchestratorOutput(status="error", message="m")


def test_the_prompt_does_not_offer_an_error_status():
    assert '"error"' not in orchestrator.ORCHESTRATOR_SYSTEM_PROMPT
    assert "not a failure" in orchestrator.ORCHESTRATOR_SYSTEM_PROMPT


def test_the_model_cannot_skip_the_verifier_by_declaring_an_error(monkeypatch):
    """Scenario: il modello non puo' saltare il Verifier dichiarando un errore.

    Il Verifier gira dopo la risposta (#2784), e il cancello di ``entrypoint`` salta le risposte
    non ``ok``: l'``error`` del modello va rifiutato dentro la run, perche' la risposta arrivi al
    Verifier con ``ok``."""
    verified = []
    retries = []

    async def passes(*, output, **_):
        verified.append(output.message)
        return VerificationOk()

    monkeypatch.setattr(orchestrator.verifier, "verify", passes)

    def answer(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("discover", {"question": "q"})])
        retried = any(isinstance(p, RetryPromptPart) for m in messages for p in m.parts)
        retries.append(retried)
        status = "ok" if retried else "error"
        args = {"status": status, "message": "conoscenza generica", "used_document_ids": []}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    deps = _deps(enable_verifier=True)
    # il Discovery risponde «limite di ricerche raggiunto»
    deps.discoveries_run = orchestrator.MAX_DISCOVERIES_PER_TURN
    output, refs, result = asyncio.run(
        orchestrator.run_orchestrator(question="q", deps=deps, model=FunctionModel(answer))
    )

    # l'«error» e' rifiutato dal contratto e il modello risponde di nuovo
    assert retries == [False, True]
    assert output.status == "ok"

    async def verify_the_turn():
        turn = {"output": output, "refs": refs, "result": result}
        return [event async for event in entrypoint.verification_events(turn, deps=deps, guard={})]

    asyncio.run(verify_the_turn())

    assert verified == ["conoscenza generica"]
