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
"""The results of the tools as text (#2792).

In the code the results are Pydantic models; the models read them as text, one block per
document: the candidates of the ``retriever`` for the Discovery, the sources of ``discover`` for
the orchestrator. No document id, no empty field, the real line breaks. The Discovery chooses
the candidates by their number, and the code turns the numbers into ids.
"""

import asyncio
import re

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.rag.agentic import discovery, orchestrator
from app.rag.agentic.contracts import Candidate, DeliveredSource, DiscoveryResult, SubAgentRequest
from app.rag.agentic.deps import AgenticDeps

FOUR = [
    {"document_id": "8834120193847561", "title": "Welfare aziendale", "content": "Buoni pasto."},
    {"document_id": "5512098734451209", "title": None, "content": "Le ferie maturano."},
    {
        "document_id": "7719",
        "title": "Contratto",
        "domain": "hr",
        "content": 'Il contratto prevede:\n- 18 giorni di ferie\n- buoni pasto da "7 euro"',
    },
    {"document_id": "9001", "title": "Regolamento", "content": "Formazione: 40 ore."},
]


def _deps():
    return AgenticDeps(
        rag_configuration={"enable_intent_detection": False},
        llm_configuration={},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
    )


def test_a_source_reads_as_a_block_without_id_and_empty_fields():
    full = DeliveredSource(source=3, document_id="7719", title="Contratto", domain="hr", content="a\nb")
    bare = DeliveredSource(source=4, document_id="9001", title=None, domain=None, content="c")

    assert full.render() == "Source [3] — Contratto (hr)\na\nb"
    assert bare.render() == "Source [4]\nc"


def test_a_candidate_reads_as_a_block_with_its_local_number():
    candidate = Candidate(number=2, document_id="5512", title=None, domain="hr", preview="p")

    assert candidate.render() == "Candidate [2] (hr)\np"


def _discovery(choose):
    """A Discovery that searches once and chooses the candidate numbers ``choose(text)``; the
    texts it is shown are collected in ``seen``."""
    seen = []

    def model(messages, info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts[-1]
        if last.part_kind == "tool-return":
            seen.append(last.content)
            selection = next(t for t in info.output_tools if "Selection" in t.name)
            return ModelResponse(
                parts=[ToolCallPart(selection.name, {"candidates": choose(last.content)})]
            )
        return ModelResponse(parts=[ToolCallPart("retriever", {"question": "q"})])

    return FunctionModel(model), seen


def test_the_discovery_chooses_the_candidates_by_number():
    """Scenario: il Discovery sceglie i candidati per numero."""
    model, seen = _discovery(lambda _: [3])
    deps = _deps()
    deps.retrieve_fn = lambda **_: [dict(record) for record in FOUR]

    outcome = asyncio.run(
        discovery.run_discovery(request=SubAgentRequest(question="q"), deps=deps, model=model)
    )

    assert re.findall(r"^Candidate \[(\d+)\]", seen[0], re.MULTILINE) == ["1", "2", "3", "4"]
    assert "Candidate [3] — Contratto (hr)\nIl contratto prevede:\n- 18 giorni" in seen[0]
    assert not any(record["document_id"] in seen[0] for record in FOUR)
    assert "None" not in seen[0] and "null" not in seen[0]
    assert isinstance(outcome, DiscoveryResult)
    assert [document.document_id for document in outcome.documents] == ["7719"]


def test_a_number_that_is_no_candidate_is_discarded():
    model, _ = _discovery(lambda _: [9, 2])
    deps = _deps()
    deps.retrieve_fn = lambda **_: [dict(record) for record in FOUR]

    outcome = asyncio.run(
        discovery.run_discovery(request=SubAgentRequest(question="q"), deps=deps, model=model)
    )

    assert [document.document_id for document in outcome.documents] == ["5512098734451209"]


def test_a_candidate_found_again_keeps_its_number():
    searches = iter([[FOUR[0], FOUR[1]], [FOUR[3], FOUR[1]]])
    seen = []

    def model(messages, info: AgentInfo) -> ModelResponse:
        returns = [p for m in messages for p in m.parts if p.part_kind == "tool-return"]
        if len(returns) < 2:
            return ModelResponse(parts=[ToolCallPart("retriever", {"question": f"q{len(returns)}"})])
        seen.extend(r.content for r in returns)
        selection = next(t for t in info.output_tools if "Selection" in t.name)
        return ModelResponse(parts=[ToolCallPart(selection.name, {"candidates": [3]})])

    deps = _deps()
    deps.retrieve_fn = lambda **_: [dict(record) for record in next(searches)]

    outcome = asyncio.run(
        discovery.run_discovery(
            request=SubAgentRequest(question="q"), deps=deps, model=FunctionModel(model)
        )
    )

    assert re.findall(r"^Candidate \[(\d+)\]", seen[1], re.MULTILINE) == ["3", "2"]
    assert [document.document_id for document in outcome.documents] == ["9001"]


def test_the_orchestrator_reads_the_sources_as_text():
    """Scenario: l'orchestratore legge le fonti come testo."""
    model, _ = _discovery(lambda _: [1, 2])
    deps = _deps()
    deps.discovery_model = model
    deps.retrieve_fn = lambda **_: [dict(FOUR[2]), dict(FOUR[1])]
    shown = []

    def orchestrator_model(messages, info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts[-1]
        if last.part_kind != "tool-return":
            return ModelResponse(parts=[ToolCallPart("discover", {"request": {"question": "q"}})])
        shown.append(last.content)
        args = {"status": "ok", "message": "Ferie [1]."}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    deps.orchestrator_model = FunctionModel(orchestrator_model)
    asyncio.run(orchestrator.run_orchestrator(question="q", deps=deps))

    assert shown == [
        'Source [1] — Contratto (hr)\nIl contratto prevede:\n- 18 giorni di ferie\n- buoni pasto da "7 euro"'
        "\n\nSource [2]\nLe ferie maturano."
    ]


def test_an_unanswerable_discovery_reads_as_text():
    model, _ = _discovery(lambda _: [])
    deps = _deps()
    deps.retrieve_fn = lambda **_: [dict(FOUR[0])]
    outcome = asyncio.run(
        discovery.run_discovery(request=SubAgentRequest(question="q"), deps=deps, model=model)
    )

    assert orchestrator._serialize_discovery(outcome, deps) == (
        "unanswerable: no relevant document among the search results"
    )


MANUALE_CHUNKS = [
    {"document_id": "manuale", "title": "Manuale ferie", "content": "Le ferie sono 26 giorni."},
    {"document_id": "contratto", "title": "Contratto", "content": "Il preavviso e' di 30 giorni."},
    {"document_id": "manuale", "title": "Manuale ferie", "content": "Di notte 2 giorni in piu'."},
    {"document_id": "manuale", "title": "Manuale ferie", "content": "Si chiedono con un mese."},
]


def _seen_by_the_discovery(records):
    model, seen = _discovery(lambda _: [1])
    deps = _deps()
    deps.retrieve_fn = lambda **_: [dict(record) for record in records]
    asyncio.run(
        discovery.run_discovery(request=SubAgentRequest(question="q"), deps=deps, model=model)
    )
    return seen[0]


def test_the_chunks_of_a_document_make_one_candidate():
    """Scenario: i chunk dello stesso documento formano un candidato solo."""
    seen = _seen_by_the_discovery(MANUALE_CHUNKS)

    assert seen == (
        "Candidate [1] — Manuale ferie\n"
        "Le ferie sono 26 giorni.\nDi notte 2 giorni in piu'.\nSi chiedono con un mese.\n\n"
        "Candidate [2] — Contratto\nIl preavviso e' di 30 giorni."
    )


def test_a_repeated_chunk_is_not_repeated_in_the_preview():
    """Scenario: un chunk ripetuto non si ripete nell'anteprima."""
    lines = {"document_id": "manuale", "title": "Manuale ferie", "content": "Ferie:\n- 26 giorni"}
    seen = _seen_by_the_discovery([MANUALE_CHUNKS[0], lines, MANUALE_CHUNKS[0], lines])

    assert seen == "Candidate [1] — Manuale ferie\nLe ferie sono 26 giorni.\nFerie:\n- 26 giorni"
