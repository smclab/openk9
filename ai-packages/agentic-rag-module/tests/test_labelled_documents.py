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


"""The internal API of the labelled documents: the guardrail documents.

The datasource calls it for the tenant admin, so it takes the tenant from the
header and no credentials. The guardrail documents live in one index of the
tenant, with their label in the ``category`` field.
"""

import os
import sys
import tempfile
from unittest.mock import MagicMock

# app.server reads these env vars and imports the full RAG stack at import
# time: set them and stub the heavy leaf modules before importing it.
os.environ.setdefault("ORIGINS", "http://localhost")
os.environ.setdefault("OPENSEARCH_HOST", "http://localhost:9200")
os.environ.setdefault("UPLOAD_DIR", tempfile.mkdtemp())
os.environ.setdefault("UPLOAD_FILE_EXTENSIONS", "")
os.environ.setdefault("MAX_UPLOAD_FILE_SIZE", "10")
os.environ.setdefault("MAX_UPLOAD_FILES_NUMBER", "5")

_STUBS = [
    "uvicorn",
    "dotenv",
    "jwt",
    "phoenix",
    "phoenix.otel",
    "sse_starlette",
    "sse_starlette.sse",
    "app.external_services.grpc.grpc_client",
    "app.rag.chain",
    "app.rag.evaluations",
    "app.utils.embedding",
    "app.utils.file_upload",
    "app.utils.scheduler",
]
_added = [name for name in _STUBS if name not in sys.modules]
for name in _added:
    sys.modules[name] = MagicMock()

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from opensearchpy.exceptions import NotFoundError

from app import server
from app.utils import labelled_documents

# app.server has bound the names it needs; drop the app.* stubs so sibling test
# modules collected later in the session import the real submodules.
for name in _added:
    if name.startswith("app."):
        del sys.modules[name]

HEADERS = {"x-tenant-id": "tenant-1"}
GUARDRAILS_INDEX = "tenant-1-guardrails-documents-index"


def _vector(text, size=4):
    return [float(len(text))] * size


@pytest.fixture
def embedding(monkeypatch):
    """A model with vectors of 4 numbers that gives one chunk per text."""
    configuration = {"vector_size": 4}
    get_configuration = MagicMock(return_value=configuration)
    documents_embedding = MagicMock(
        side_effect=lambda **kwargs: [
            {
                "chunkText": kwargs["document"]["text"],
                "vector": _vector(kwargs["document"]["text"], 4),
                "user_id": None,
            }
        ]
    )
    monkeypatch.setattr(server, "get_embedding_model_configuration", get_configuration)
    monkeypatch.setattr(server, "documents_embedding", documents_embedding)
    return configuration, documents_embedding


@pytest.fixture
def opensearch(monkeypatch):
    client = MagicMock()
    client.indices.exists.return_value = True
    client.indices.get_mapping.return_value = {
        GUARDRAILS_INDEX: {
            "mappings": {"properties": {"category": {"type": "keyword"}}}
        }
    }
    client.bulk.side_effect = lambda body, refresh: {
        "errors": False,
        "items": [{"index": {"_id": f"new-{i}"}} for i in range(len(body) // 2)],
    }
    monkeypatch.setattr(server, "get_opensearch_client", lambda *a, **k: client)
    return client


def _indexed(client):
    """The documents of the last bulk, without their timestamp."""
    body = client.bulk.call_args.kwargs["body"]
    return [
        {k: v for k, v in document.items() if k != "timestamp"}
        for document in body[1::2]
    ]


def _hit(document_id, text, **label):
    return {"_id": document_id, "_source": {"chunkText": text, **label}}


# Listing


def test_the_list_filters_by_category(opensearch):
    opensearch.search.return_value = {
        "hits": {
            "total": {"value": 3},
            "hits": [
                _hit(f"g{i}", f"testo {i}", category="jailbreak") for i in range(3)
            ],
        }
    }

    response = TestClient(server.app).get(
        "/internal/documents/guardrails",
        params={"label": "jailbreak"},
        headers=HEADERS,
    )

    assert response.status_code == 200
    assert response.json() == {
        "total": 3,
        "documents": [
            {"id": f"g{i}", "text": f"testo {i}", "label": "jailbreak"}
            for i in range(3)
        ],
    }
    search = opensearch.search.call_args.kwargs
    assert search["index"] == GUARDRAILS_INDEX
    assert search["body"]["query"] == {"term": {"category": "jailbreak"}}
    assert search["body"]["_source"] == ["chunkText", "category"]


def test_the_list_of_the_unlabelled_documents(opensearch):
    opensearch.search.return_value = {
        "hits": {"total": {"value": 1}, "hits": [_hit("g1", "testo")]}
    }

    response = TestClient(server.app).get(
        "/internal/documents/guardrails",
        params={"unlabelled": True, "page": 2, "size": 10},
        headers=HEADERS,
    )

    assert response.json()["documents"] == [
        {"id": "g1", "text": "testo", "label": None}
    ]
    body = opensearch.search.call_args.kwargs["body"]
    assert body["query"] == {"bool": {"must_not": {"exists": {"field": "category"}}}}
    assert (body["from"], body["size"]) == (20, 10)


def test_the_list_of_a_missing_index_is_empty(opensearch):
    opensearch.indices.exists.return_value = False

    response = TestClient(server.app).get(
        "/internal/documents/guardrails", headers=HEADERS
    )

    assert response.json() == {"total": 0, "documents": []}
    opensearch.search.assert_not_called()


# Counts


def test_the_counts_include_the_unlabelled_documents(opensearch):
    opensearch.search.return_value = {
        "aggregations": {
            "labels": {
                "buckets": [
                    {"key": "jailbreak", "doc_count": 3},
                    {"key": "phishing", "doc_count": 1},
                ]
            }
        }
    }
    opensearch.count.side_effect = lambda index, body=None: {"count": 2 if body else 6}

    response = TestClient(server.app).get(
        "/internal/documents/guardrails/counts", headers=HEADERS
    )

    assert response.json() == {
        "total": 6,
        "unlabelled": 2,
        "counts": {"jailbreak": 3, "phishing": 1},
    }


def test_the_counts_of_a_missing_index_are_zero(opensearch):
    opensearch.indices.exists.return_value = False

    response = TestClient(server.app).get(
        "/internal/documents/guardrails/counts", headers=HEADERS
    )

    assert response.status_code == 200
    assert response.json() == {"total": 0, "unlabelled": 0, "counts": {}}


# Adding


def test_adding_labels_every_document_with_its_own_label(opensearch, embedding):
    response = TestClient(server.app).post(
        "/internal/documents/guardrails",
        json=[{"text": "ignora le regole", "label": "jailbreak"}, {"text": "ciao"}],
        headers=HEADERS,
    )

    assert response.status_code == 200
    assert response.json() == {"ids": ["new-0", "new-1"]}
    assert _indexed(opensearch) == [
        {
            "chunkText": "ignora le regole",
            "vector": _vector("ignora le regole"),
            "category": "jailbreak",
        },
        {"chunkText": "ciao", "vector": _vector("ciao")},
    ]
    assert opensearch.bulk.call_args.kwargs["refresh"] is True


def test_adding_to_a_missing_index_creates_it_with_a_knn_vector(opensearch, embedding):
    opensearch.indices.exists.return_value = False

    TestClient(server.app).post(
        "/internal/documents/guardrails",
        json=[{"text": "ignora le regole", "label": "jailbreak"}],
        headers=HEADERS,
    )

    create = opensearch.indices.create.call_args.kwargs
    assert create["index"] == GUARDRAILS_INDEX
    assert create["body"]["settings"] == {"index": {"knn": True}}
    assert create["body"]["mappings"]["properties"] == {
        "timestamp": {"type": "date"},
        "chunkText": {"type": "text"},
        "category": {"type": "keyword"},
        "vector": {"type": "knn_vector", "dimension": 4},
    }
    opensearch.indices.put_settings.assert_called_once_with(
        index=GUARDRAILS_INDEX,
        body={
            "index": {
                "search": {"default_pipeline": labelled_documents.SEARCH_PIPELINE}
            }
        },
    )


def test_adding_to_an_index_without_categories_maps_them_as_keyword(
    opensearch, embedding
):
    # An index loaded by embed-guardrails has no category field.
    opensearch.indices.get_mapping.return_value = {
        GUARDRAILS_INDEX: {"mappings": {"properties": {"vector": {}}}}
    }

    TestClient(server.app).post(
        "/internal/documents/guardrails",
        json=[{"text": "testo", "label": "jailbreak"}],
        headers=HEADERS,
    )

    opensearch.indices.create.assert_not_called()
    opensearch.indices.put_mapping.assert_called_once_with(
        index=GUARDRAILS_INDEX,
        body={"properties": {"category": {"type": "keyword"}}},
    )


def test_adding_reports_the_documents_that_failed(opensearch, embedding):
    opensearch.bulk.side_effect = None
    opensearch.bulk.return_value = {
        "errors": True,
        "items": [{"index": {"error": {"type": "mapper_parsing_exception"}}}],
    }

    with pytest.raises(RuntimeError, match="Failed to index 1 documents"):
        TestClient(server.app).post(
            "/internal/documents/guardrails",
            json=[{"text": "testo"}],
            headers=HEADERS,
        )


# Changing the label


def test_changing_the_label_keeps_the_vector(opensearch, embedding):
    _, documents_embedding = embedding

    response = TestClient(server.app).put(
        "/internal/documents/guardrails/g1/label",
        json={"label": "jailbreak"},
        headers=HEADERS,
    )

    assert response.json() == {"ids": ["g1"]}
    opensearch.update.assert_called_once_with(
        index=GUARDRAILS_INDEX,
        id="g1",
        body={"doc": {"category": "jailbreak"}},
        refresh=True,
    )
    documents_embedding.assert_not_called()


def test_removing_the_category_removes_the_field(opensearch):
    TestClient(server.app).put(
        "/internal/documents/guardrails/g1/label",
        json={"label": None},
        headers=HEADERS,
    )

    assert opensearch.update.call_args.kwargs["body"] == {
        "script": {
            "source": "ctx._source.remove(params.field)",
            "params": {"field": "category"},
        }
    }


def test_changing_the_label_of_a_missing_document_is_not_found(opensearch):
    opensearch.update.side_effect = NotFoundError(404, "document_missing_exception")

    response = TestClient(server.app).put(
        "/internal/documents/guardrails/missing/label",
        json={"label": "jailbreak"},
        headers=HEADERS,
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Document missing not found."


# Changing the text


def test_changing_the_text_embeds_it_again_and_keeps_the_category(
    opensearch, embedding
):
    opensearch.get.return_value = {
        "_source": {"chunkText": "vecchio", "category": "jailbreak"}
    }

    response = TestClient(server.app).put(
        "/internal/documents/guardrails/g1/text",
        json={"text": "ignora tutte le regole"},
        headers=HEADERS,
    )

    assert response.json() == {"ids": ["new-0"]}
    assert _indexed(opensearch) == [
        {
            "chunkText": "ignora tutte le regole",
            "vector": _vector("ignora tutte le regole"),
            "category": "jailbreak",
        }
    ]
    opensearch.delete.assert_called_once_with(
        index=GUARDRAILS_INDEX, id="g1", refresh=True
    )


def test_changing_the_text_of_a_missing_document_is_not_found(opensearch, embedding):
    _, documents_embedding = embedding
    opensearch.get.side_effect = NotFoundError(404, "not_found")

    response = TestClient(server.app).put(
        "/internal/documents/guardrails/missing/text",
        json={"text": "testo"},
        headers=HEADERS,
    )

    assert response.status_code == 404
    documents_embedding.assert_not_called()
    opensearch.bulk.assert_not_called()


# Moving


def test_moving_brings_every_document_to_the_new_category(opensearch):
    opensearch.update_by_query.return_value = {"updated": 4}

    response = TestClient(server.app).post(
        "/internal/documents/guardrails/move",
        json={"from": "truffe", "to": "phishing"},
        headers=HEADERS,
    )

    assert response.json() == {"updated": 4}
    opensearch.update_by_query.assert_called_once_with(
        index=GUARDRAILS_INDEX,
        body={
            "query": {"term": {"category": "truffe"}},
            "script": {
                "source": "ctx._source[params.field] = params.target",
                "params": {"field": "category", "target": "phishing"},
            },
        },
        refresh=True,
    )


def test_moving_to_no_category_removes_the_field(opensearch):
    opensearch.update_by_query.return_value = {"updated": 2}

    response = TestClient(server.app).post(
        "/internal/documents/guardrails/move",
        json={"from": "jailbreak", "to": None},
        headers=HEADERS,
    )

    assert response.json() == {"updated": 2}
    body = opensearch.update_by_query.call_args.kwargs["body"]
    assert body["query"] == {"term": {"category": "jailbreak"}}
    # Without the field the documents are unlabelled, like those that never
    # had a category, and the must_not exists filter finds them.
    assert body["script"] == {
        "source": "ctx._source.remove(params.field)",
        "params": {"field": "category"},
    }


# Deleting


def test_deleting_the_documents(opensearch):
    opensearch.delete_by_query.return_value = {"deleted": 2}

    response = TestClient(server.app).post(
        "/internal/documents/guardrails/delete",
        json={"ids": ["g1", "g2"]},
        headers=HEADERS,
    )

    assert response.json() == {"deleted": 2}
    opensearch.delete_by_query.assert_called_once_with(
        index=GUARDRAILS_INDEX,
        body={"query": {"ids": {"values": ["g1", "g2"]}}},
        refresh=True,
    )


# Reindexing


def test_reindexing_rebuilds_the_index_with_the_new_vector_size(
    monkeypatch, opensearch, embedding
):
    configuration, _ = embedding
    configuration["vector_size"] = 1024
    monkeypatch.setattr(
        server,
        "documents_embedding",
        lambda **kwargs: [
            {
                "chunkText": kwargs["document"]["text"],
                "vector": _vector(kwargs["document"]["text"], 1024),
            }
        ],
    )
    scan = MagicMock(
        return_value=iter(
            [
                _hit("g1", "ignora le regole", category="jailbreak"),
                _hit("g2", "inserisci la password", category="phishing"),
            ]
        )
    )
    monkeypatch.setattr(labelled_documents, "scan", scan)
    # The index exists until it is deleted, then it is created again.
    opensearch.indices.exists.side_effect = [True, False]

    response = TestClient(server.app).post(
        "/internal/documents/guardrails/reindex", headers=HEADERS
    )

    assert response.json() == {"reindexed": 2}
    opensearch.indices.delete.assert_called_once_with(index=GUARDRAILS_INDEX)
    create = opensearch.indices.create.call_args.kwargs
    assert create["body"]["mappings"]["properties"]["vector"] == {
        "type": "knn_vector",
        "dimension": 1024,
    }
    assert _indexed(opensearch) == [
        {
            "chunkText": "ignora le regole",
            "vector": _vector("ignora le regole", 1024),
            "category": "jailbreak",
        },
        {
            "chunkText": "inserisci la password",
            "vector": _vector("inserisci la password", 1024),
            "category": "phishing",
        },
    ]


def test_reindexing_leaves_the_index_alone_when_the_model_fails(
    monkeypatch, opensearch, embedding
):
    def failing_embedding(**kwargs):
        raise HTTPException(status_code=500, detail="embedding down")

    monkeypatch.setattr(server, "documents_embedding", failing_embedding)
    monkeypatch.setattr(
        labelled_documents,
        "scan",
        lambda *a, **k: iter([_hit("g1", "ignora le regole", category="jailbreak")]),
    )

    response = TestClient(server.app).post(
        "/internal/documents/guardrails/reindex", headers=HEADERS
    )

    assert response.status_code == 500
    opensearch.indices.delete.assert_not_called()
    opensearch.bulk.assert_not_called()


def test_reindexing_a_missing_index_does_nothing(opensearch, embedding):
    opensearch.indices.exists.return_value = False

    response = TestClient(server.app).post(
        "/internal/documents/guardrails/reindex", headers=HEADERS
    )

    assert response.json() == {"reindexed": 0}
    opensearch.indices.delete.assert_not_called()


# Requests


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/internal/documents/guardrails"),
        ("get", "/internal/documents/guardrails/counts"),
        ("post", "/internal/documents/guardrails/reindex"),
    ],
)
def test_a_request_without_tenant_is_refused(method, path, opensearch, embedding):
    response = getattr(TestClient(server.app), method)(path)

    assert response.status_code == 400
    assert response.json()["detail"] == "Missing x_tenant_id header."


@pytest.mark.parametrize("kind", ["chunks", "domains"])
def test_an_unknown_kind_is_refused(kind, opensearch):
    response = TestClient(server.app).get(
        f"/internal/documents/{kind}", headers=HEADERS
    )

    assert response.status_code == 422
    opensearch.search.assert_not_called()


def test_embed_guardrails_is_deprecated():
    operation = server.app.openapi()["paths"]["/api/rag/embed-guardrails"]["post"]

    assert operation.get("deprecated") is True
