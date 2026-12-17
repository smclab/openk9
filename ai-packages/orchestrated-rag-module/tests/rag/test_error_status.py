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

Lo schema offre al modello solo ``ok`` e ``unanswerable``. Un ``"error"`` scritto lo stesso
diventa ``ok`` e va al Verifier: in streaming PydanticAI non chiede al modello di correggere un
output non valido, quindi rifiutarlo farebbe fallire il turno.
"""

import asyncio
import json

import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from app.rag.agentic import entrypoint, orchestrator
from app.rag.agentic.contracts import (
    MarkedOrchestratorOutput,
    OrchestratorOutput,
    VerificationOk,
)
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


@pytest.mark.parametrize("output_type", [OrchestratorOutput, MarkedOrchestratorOutput])
def test_status_is_only_ok_or_unanswerable(output_type):
    for status in ("ok", "unanswerable"):
        assert output_type(status=status, message="m").status == status

    assert output_type.model_json_schema()["properties"]["status"]["enum"] == ["ok", "unanswerable"]
    # un «error» del modello e' una risposta come le altre
    assert output_type(status="error", message="m").status == "ok"

    with pytest.raises(ValidationError):
        output_type(status="failed", message="m")


def test_the_prompt_does_not_offer_an_error_status():
    assert '"error"' not in orchestrator.ORCHESTRATOR_SYSTEM_PROMPT
    assert "not a failure" in orchestrator.ORCHESTRATOR_SYSTEM_PROMPT


def _answer_with_an_error(messages, info: AgentInfo) -> ModelResponse:
    """L'orchestratore delega una volta, poi dichiara un errore, e lo ridichiara se ritentato."""
    if len(messages) == 1:
        return ModelResponse(parts=[ToolCallPart("discover", {"question": "q"})])
    args = {"status": "error", "message": "conoscenza generica", "used_document_ids": []}
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])


async def _stream_with_an_error(messages, info: AgentInfo):
    """``_answer_with_an_error``, in streaming."""
    part = _answer_with_an_error(messages, info).parts[0]
    yield {0: DeltaToolCall(name=part.tool_name, json_args=json.dumps(part.args))}


def _verified_messages(monkeypatch):
    verified = []

    async def passes(*, output, **_):
        verified.append(output.message)
        return VerificationOk()

    monkeypatch.setattr(orchestrator.verifier, "verify", passes)
    return verified


def _deps_with_the_search_limit_reached():
    deps = _deps(enable_verifier=True)
    # il Discovery risponde «limite di ricerche raggiunto»
    deps.discoveries_run = orchestrator.MAX_DISCOVERIES_PER_TURN
    return deps


def _verify(output, refs, result, deps):
    """Il cancello del Verifier dopo la risposta (#2784), che salta le risposte non ``ok``."""

    async def collect():
        turn = {"output": output, "refs": refs, "result": result}
        return [event async for event in entrypoint.verification_events(turn, deps=deps, guard={})]

    return asyncio.run(collect())


def test_the_model_cannot_skip_the_verifier_by_declaring_an_error(monkeypatch):
    """Scenario: il modello non puo' saltare il Verifier dichiarando un errore."""
    verified = _verified_messages(monkeypatch)
    deps = _deps_with_the_search_limit_reached()

    output, refs, result = asyncio.run(
        orchestrator.run_orchestrator(
            question="q", deps=deps, model=FunctionModel(_answer_with_an_error)
        )
    )
    _verify(output, refs, result, deps)

    assert output.status == "ok"
    assert verified == ["conoscenza generica"]


def test_a_streamed_error_reaches_the_verifier_instead_of_failing_the_turn(monkeypatch):
    """Ogni turno passa da ``run_stream``, che non ritenta un output non valido: un «error»
    rifiutato dal contratto farebbe fallire il turno con un evento ERROR."""
    verified = _verified_messages(monkeypatch)
    deps = _deps_with_the_search_limit_reached()
    model = FunctionModel(_answer_with_an_error, stream_function=_stream_with_an_error)

    async def stream():
        async with orchestrator.stream_orchestrator(question="q", deps=deps, model=model) as s:
            text = "".join([delta async for delta in s.deltas()])
            return text, *await s.finalize()

    text, output, refs, result = asyncio.run(stream())
    _verify(output, refs, result, deps)

    assert text == "conoscenza generica"
    assert output.status == "ok"
    assert verified == ["conoscenza generica"]
