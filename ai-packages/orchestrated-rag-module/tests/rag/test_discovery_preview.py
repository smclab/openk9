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

"""L'anteprima del Discovery mostra il chunk trovato (#2795).

Il Discovery sceglie i candidati dall'anteprima. Con la finestra di chunk il contenuto parte dai
chunk precedenti: i suoi primi 800 caratteri non arrivavano al punto trovato dalla ricerca.
"""

import asyncio
from unittest.mock import patch

from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.rag.agentic import discovery
from app.rag.agentic.contracts import SubAgentRequest
from app.rag.agentic.deps import AgenticDeps

PREVIOUS = "Premessa generale sulle regole aziendali. " * 30


def _hit(number, chunk_text, previous=None, title="Manuale ferie"):
    return {
        "_score": 1.0,
        "_source": {
            "contentId": "manuale-ferie",
            "number": number,
            "chunkText": chunk_text,
            "previous": [{"chunkText": text} for text in previous or []],
            "domain": "hr",
            "documentTypes": ["web"],
            "web": {"title": title},
        },
    }


def _previews(hits, chunk_window=2):
    """Il testo dei candidati che il tool retriever mostra al Discovery, con il retrieval vero su
    questi hit: un blocco per candidato (#2792)."""
    deps = AgenticDeps(
        rag_configuration={"chunk_window": chunk_window, "metadata": {"web": {"title": "title"}}},
        llm_configuration={"context_window": 100000},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
    )
    returned = []  # the text of every retriever result

    def select_after_search(messages, info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts[-1]
        if isinstance(last, ToolReturnPart):
            returned.append(last.content)
            selection = next(t for t in info.output_tools if "Selection" in t.name)
            return ModelResponse(parts=[ToolCallPart(selection.name, {"candidates": [1]})])
        return ModelResponse(parts=[ToolCallPart("retriever", {"question": "giorni di ferie"})])

    with (
        patch("app.rag.agentic.retrieval.query_parser") as query_parser,
        patch("app.rag.agentic.retrieval.get_opensearch_client") as get_client,
    ):
        query_parser.return_value = {"query": "{}", "index_name": ["i"], "query_parameters": {}}
        get_client.return_value.search.return_value = {"hits": {"hits": hits}}
        asyncio.run(
            discovery.run_discovery(
                request=SubAgentRequest(question="giorni di ferie"),
                deps=deps,
                model=FunctionModel(select_after_search),
            )
        )
    return returned


def test_con_la_finestra_di_chunk_il_discovery_vede_il_punto_trovato():
    # Dato chunk_window a 2 e una ricerca che trova il chunk 7 del Manuale ferie
    chunk_7 = "Spettano 26 giorni di ferie all'anno."
    previews = _previews([_hit(7, chunk_7, previous=[PREVIOUS, PREVIOUS])])

    # Allora l'anteprima del Manuale mostra il titolo e il testo del chunk 7
    [preview] = previews
    assert preview.startswith("Candidate [1] — Manuale ferie")
    assert chunk_7 in preview
    assert PREVIOUS not in preview


def test_con_piu_chunk_trovati_l_anteprima_mostra_l_inizio_di_ciascuno():
    chunk_7 = "Spettano 26 giorni di ferie all'anno. " + "x" * 1000
    chunk_9 = "Le ferie non godute scadono dopo 18 mesi. " + "y" * 1000
    # i due chunk stanno nella stessa finestra: un solo candidato
    previews = _previews([_hit(7, chunk_7), _hit(9, chunk_9)])

    [preview] = previews
    assert preview.count("Candidate [") == 1
    assert "Spettano 26 giorni di ferie all'anno." in preview
    assert "Le ferie non godute scadono dopo 18 mesi." in preview


def test_senza_finestra_l_anteprima_e_il_chunk_preceduto_dal_titolo():
    previews = _previews([_hit(7, "Spettano 26 giorni di ferie all'anno.")], chunk_window=0)

    assert previews == ["Candidate [1] — Manuale ferie (hr)\nSpettano 26 giorni di ferie all'anno."]
