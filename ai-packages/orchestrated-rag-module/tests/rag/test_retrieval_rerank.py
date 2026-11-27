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
search failed. The reranker is gone: the flag is ignored, and a warning says so.
"""

import logging
from unittest.mock import MagicMock

from app.rag.agentic import retrieval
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


def test_rerank_on_searches_without_a_reranker_and_warns(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="app"):
        document_ids = _retrieve(monkeypatch, _deps({"rerank": True}))

    assert document_ids == ["doc-0", "doc-1", "doc-2"]
    assert len(_rerank_warnings(caplog)) == 1


def test_rerank_off_does_not_warn(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="app"):
        document_ids = _retrieve(monkeypatch, _deps({"rerank": False}))

    assert document_ids == ["doc-0", "doc-1", "doc-2"]
    assert _rerank_warnings(caplog) == []
