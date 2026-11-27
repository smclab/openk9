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

"""The rerank flag of the RAG configuration (#2770).

The URL of the reranker never reached the module, so with the flag on the
search failed. The reranker is gone: the flag is ignored, and a warning says so
once per turn, not once per search.
"""

import asyncio
import json
import logging
from unittest.mock import MagicMock

from app.rag.agentic import entrypoint, retrieval
from app.rag.agentic.deps import AgenticDeps

QUERY = "zephyr"


def _deps(rag_configuration):
    return AgenticDeps(
        rag_configuration=rag_configuration,
        llm_configuration={"context_window": 100_000, "retrieve_type": "TEXT"},
        opensearch_host="http://localhost:9200",
        grpc_host_datasource="localhost:50051",
        grpc_host_embedding="localhost:50052",
        tenant_id="tenant-1",
    )


def _retrieve(monkeypatch, deps):
    client = MagicMock()
    client.search.return_value = {
        "hits": {
            "hits": [
                {
                    "_source": {
                        "contentId": f"doc-{index}",
                        "rawContent": f"content {index}",
                    },
                    "_score": 10 - index,
                }
                for index in range(3)
            ]
        }
    }
    monkeypatch.setattr(retrieval, "get_opensearch_client", lambda *_, **__: client)
    monkeypatch.setattr(
        retrieval,
        "query_parser",
        lambda **_: {"query": b"{}", "index_name": ["test-index"], "query_parameters": {}},
    )

    documents = retrieval.retrieve_documents(
        query=QUERY,
        search_text=QUERY,
        tenant_id=deps.tenant_id,
        opensearch_host=deps.opensearch_host,
        grpc_host=deps.grpc_host_datasource,
        **deps.retrieve_top_k_args(),
    )
    return [document["document_id"] for document in documents]


def _rerank_warnings(caplog):
    return [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING and "rerank" in record.getMessage()
    ]


def test_rerank_on_searches_without_a_reranker(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="app"):
        document_ids = _retrieve(monkeypatch, _deps({"rerank": True}))

    assert document_ids == ["doc-0", "doc-1", "doc-2"]
    # the search itself says nothing: the warning is the turn's, once
    assert _rerank_warnings(caplog) == []


def _turn(monkeypatch, rag_configuration, searches=3):
    """A turn of ``get_agentic_rag`` whose orchestrator searches ``searches`` times."""

    async def fake_run_turn(*, deps, **_):
        for _ in range(searches):
            deps.retrieve_top_k_args()
        yield json.dumps({"chunk": "", "type": "END"})

    monkeypatch.setattr(entrypoint, "run_turn", fake_run_turn)
    monkeypatch.setattr(entrypoint, "build_model", lambda _: MagicMock())

    async def drive():
        async for _ in entrypoint.get_agentic_rag(
            rag_type="CHAT_RAG_TOOL",
            search_query=None,
            datasource_ids=None,
            after_key=None,
            suggest_keyword=None,
            suggestion_category_id=None,
            jwt=None,
            extra=None,
            sort=None,
            sort_after_key=None,
            language=None,
            search_text=QUERY,
            chat_id=None,
            user_id=None,
            tenant_id="tenant-1",
            retrieve_from_uploaded_documents=False,
            chat_history=None,
            timestamp=None,
            chat_sequence_number=1,
            rag_configuration=rag_configuration,
            llm_configuration={},
            guardrails_configuration={},
            opensearch_host="http://os",
            grpc_host_embedding="em:9000",
            grpc_host_datasource="ds:9000",
        ):
            pass

    asyncio.run(drive())


def test_rerank_on_warns_once_per_turn(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="app"):
        _turn(monkeypatch, {"rerank": True})

    warnings = _rerank_warnings(caplog)
    assert len(warnings) == 1
    assert "tenant-1" in warnings[0].getMessage()


def test_rerank_off_does_not_warn(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="app"):
        _turn(monkeypatch, {"rerank": False})

    assert _rerank_warnings(caplog) == []
