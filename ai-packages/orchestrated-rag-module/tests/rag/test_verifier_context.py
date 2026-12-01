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

"""What the Verifier judges on: the question and the answer of the turn only,
without the conversation (#2783), and the text delivered to the orchestrator,
also when two delegations of the turn delivered the same document (#2780).
And where it runs: after the answer, never with bypass_rag."""

import asyncio
import json
import re
from contextlib import asynccontextmanager
from unittest.mock import MagicMock

from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from app.rag.agentic import discovery, entrypoint, orchestrator, verifier
from app.rag.agentic.contracts import (
    DiscoverySelection,
    OrchestratorOutput,
    SubAgentRequest,
)
from app.rag.agentic.deps import AgenticDeps
from app.rag.agentic.persistence import FrontendConversationStore


def _deps(**rag_configuration):
    return AgenticDeps(
        rag_configuration=rag_configuration,
        llm_configuration={},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
    )


def _verifier_prompt(deps):
    """The prompt the Verifier receives for an answer, with an LLM that approves."""
    prompts = []

    def approve(messages, info: AgentInfo) -> ModelResponse:
        prompts.append(messages[-1].parts[-1].content)
        ok = next(tool for tool in info.output_tools if "VerificationOk" in tool.name)
        return ModelResponse(parts=[ToolCallPart(ok.name, {"status": "ok"})])

    output = OrchestratorOutput(status="ok", message="Ne restano 14.", used_document_ids=[])
    asyncio.run(verifier.verify(output=output, deps=deps, model=FunctionModel(approve)))
    return prompts[0]


def _answer_and_verify(deps, **run):
    """The answer of the orchestrator, then the Verifier on it, as the turn runs them (#2784)."""

    async def passes_guardrail(_message):
        return True

    async def turn():
        output, _, result = await orchestrator.run_orchestrator(deps=deps, **run)
        await orchestrator.verify_after_answer(
            output=output, result=result, deps=deps, passes_guardrail=passes_guardrail
        )

    asyncio.run(turn())


def test_the_verifier_does_not_read_the_conversation_of_a_follow_up():
    history = [
        ModelRequest(parts=[UserPromptPart(content="Quanti giorni di ferie ho?")]),
        ModelResponse(parts=[TextPart(content="Hai 26 giorni.")]),
    ]
    prompts = []

    def model(messages, info: AgentInfo) -> ModelResponse:
        ok = next((t for t in info.output_tools if "VerificationOk" in t.name), None)
        if ok is not None:
            prompts.append(messages[-1].parts[-1].content)
            return ModelResponse(parts=[ToolCallPart(ok.name, {"status": "ok"})])
        args = {"status": "ok", "message": "Ne restano 14."}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    deps = _deps(enable_verifier=True)
    deps.orchestrator_model = FunctionModel(model)
    _answer_and_verify(deps, question="E quanti me ne restano?", message_history=history)

    assert prompts[0].startswith("User question:\nE quanti me ne restano?\n")
    assert "Quanti giorni di ferie ho?" not in prompts[0]
    assert "Hai 26 giorni." not in prompts[0]


def test_a_document_delivered_twice_keeps_both_chunks():
    deps = _deps()
    chunks = iter(["premio n. 041/RA", "14 certificazioni"])
    deps.retrieve_fn = lambda **_: [{"document_id": "doc-1", "content": next(chunks)}]

    def select_doc_1(messages, info: AgentInfo) -> ModelResponse:
        if messages[-1].parts[-1].part_kind == "tool-return":
            selection = next(t for t in info.output_tools if "Selection" in t.name)
            selected = DiscoverySelection(candidates=[1]).model_dump()
            return ModelResponse(parts=[ToolCallPart(selection.name, selected)])
        # ogni delega cerca la sua sotto-domanda: una ricerca identica non si riesegue (#2794)
        question = messages[0].parts[-1].content
        return ModelResponse(parts=[ToolCallPart("retriever", {"question": question})])

    async def two_delegations():
        for question in ("premi", "certificazioni"):
            await discovery.run_discovery(
                request=SubAgentRequest(question=question),
                deps=deps,
                model=FunctionModel(select_doc_1),
            )

    asyncio.run(two_delegations())

    content = deps.discovered["doc-1"]["content"]
    assert "premio n. 041/RA" in content
    assert "14 certificazioni" in content


def test_bypass_rag_disables_the_verifier(monkeypatch):
    async def boom(**_):
        raise AssertionError("without documents the Verifier has no grounding to judge")

    monkeypatch.setattr(orchestrator.verifier, "verify", boom)

    output, _, _ = asyncio.run(
        orchestrator.run_orchestrator(
            question="ciao",
            deps=_deps(bypass_rag=True, enable_verifier=True),
            model=TestModel(),
        )
    )

    assert output.status == "ok"


def test_with_bypass_rag_the_answer_streams_even_with_the_verifier_on(monkeypatch):
    output = OrchestratorOutput(status="ok", message="risposta libera", used_document_ids=[])

    async def no_buffered_run(**_):
        raise AssertionError("with bypass_rag nobody verifies the answer: it must stream")

    class Stream:
        async def deltas(self):
            yield "risposta libera"

        async def finalize(self):
            result = MagicMock()
            result.all_messages.return_value = []
            return output, [], result

    @asynccontextmanager
    async def stream(**_):
        yield Stream()

    monkeypatch.setattr(orchestrator, "run_orchestrator", no_buffered_run)
    monkeypatch.setattr(orchestrator, "stream_orchestrator", stream)

    async def collect():
        return [
            json.loads(event)
            async for event in entrypoint.run_turn(
                rag_type="CHAT_RAG",
                search_text="domanda",
                deps=_deps(bypass_rag=True, enable_verifier=True),
                store=FrontendConversationStore(None),
            )
        ]

    events = asyncio.run(collect())

    answer = [e for e in events if e["type"] != "STATUS"]
    assert [e["type"] for e in answer] == ["START", "CHUNK", "END"]
    assert answer[1]["chunk"] == "risposta libera"


def test_the_verifier_gets_the_used_sources_as_cited():
    """With ``retrieve_citations`` off the answer names its sources in ``used_sources`` only."""
    deps = _deps()
    deps.sources[1] = {"document_id": "id-8834", "title": "Manuale ferie", "url": None}
    output = OrchestratorOutput(status="ok", message="Le ferie sono 26 giorni.", used_sources=[1])

    assert verifier._cited_sources(deps, output) == "[1]"


# --------------------------------------------------------------------------- #
# #2780: the Verifier reads the text delivered to the orchestrator             #
# --------------------------------------------------------------------------- #
MANUALE_CHUNK_1 = "Le ferie sono 26 giorni l'anno."
MANUALE_CHUNK_7 = "Chi lavora di notte ha 2 giorni di ferie in piu'."
MANUALE = {"document_id": "id-8834", "title": "Manuale ferie", "url": "u1"}
CONTRATTO = {"document_id": "id-5512", "title": "Contratto", "url": "u2"}
FOUND = {
    "Manuale ferie": [{**MANUALE, "content": MANUALE_CHUNK_1}],
    "Contratto": [
        {**MANUALE, "content": MANUALE_CHUNK_7},
        {**CONTRATTO, "content": "Preavviso: 30 giorni."},
    ],
}


def _discovery_by_title() -> FunctionModel:
    """A Discovery that searches its sub-question and selects the candidates with that title."""

    def model(messages, info: AgentInfo) -> ModelResponse:
        question = messages[0].parts[-1].content
        last = messages[-1].parts[-1]
        if last.part_kind == "tool-return":
            selection = next(t for t in info.output_tools if "Selection" in t.name)
            heading = re.compile(rf"^Candidate \[(\d+)\] — {question}$", re.M)
            chosen = [int(n) for n in heading.findall(last.content)]
            return ModelResponse(parts=[ToolCallPart(selection.name, {"candidates": chosen})])
        return ModelResponse(parts=[ToolCallPart("retriever", {"question": question})])

    return FunctionModel(model)


def _two_delegations_turn(message):
    """A turn whose first delegation delivers chunk 1 of the Manuale ferie and whose second finds
    its chunk 7 without selecting it, and delivers the Contratto; the answer is ``message``.
    Returns the deps and the prompt of the Verifier."""
    prompts = []

    def orchestrator_model(messages, info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts[-1]
        ok = next((t for t in info.output_tools if "VerificationOk" in t.name), None)
        if ok is not None:
            prompts.append(last.content)
            return ModelResponse(parts=[ToolCallPart(ok.name, {"status": "ok"})])
        delegations = sum(1 for m in messages for p in m.parts if p.part_kind == "tool-return")
        if delegations < 2:
            question = ["Manuale ferie", "Contratto"][delegations]
            return ModelResponse(
                parts=[ToolCallPart("discover", {"request": {"question": question}})]
            )
        args = {"status": "ok", "message": message}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    deps = _deps(enable_verifier=True)
    deps.orchestrator_model = FunctionModel(orchestrator_model)
    deps.discovery_model = _discovery_by_title()
    deps.retrieve_fn = lambda query, **_: [dict(record) for record in FOUND[query]]
    _answer_and_verify(deps, question="Quante ferie ho?")
    return deps, prompts[0]


def test_the_verifier_does_not_read_a_passage_the_orchestrator_did_not_read():
    """Scenario: il Verifier non approva un passaggio che l'orchestratore non ha letto."""
    _, prompt = _two_delegations_turn("Chi lavora di notte ha 2 giorni in piu' [1].")

    assert MANUALE_CHUNK_1 in prompt
    assert MANUALE_CHUNK_7 not in prompt


def test_the_verifier_gets_each_source_with_number_and_title_and_no_id():
    _, prompt = _two_delegations_turn("Le ferie sono 26 giorni [1].")

    documents = prompt.split("Documents:\n", 1)[1]
    assert documents == (
        f"[source 1] Manuale ferie\n{MANUALE_CHUNK_1}\n\n"
        "[source 2] Contratto\nPreavviso: 30 giorni."
    )
    assert "id-8834" not in prompt and "id-5512" not in prompt


def test_discovered_still_gives_title_and_url_of_the_sources():
    deps, _ = _two_delegations_turn("Le ferie sono 26 giorni [1].")

    assert deps.discovered["id-8834"]["url"] == "u1"
    assert deps.discovered["id-5512"]["title"] == "Contratto"


def test_without_markers_the_verifier_gets_the_used_sources():
    """With ``retrieve_citations`` off the answer names its sources in ``used_sources`` only: the
    Verifier gets them as cited, also one that an earlier turn delivered."""
    deps = _deps()
    deps.sources[1] = {
        "document_id": "id-8834", "title": "Manuale ferie", "url": None, "text": "26 giorni."
    }
    output = OrchestratorOutput(status="ok", message="Le ferie sono 26 giorni.", used_sources=[1])

    assert verifier._cited_sources(deps, output) == "[1]"
    assert verifier._render_documents(deps, output) == "[source 1] Manuale ferie\n26 giorni."
