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

"""
The labelled documents of a tenant: the guardrail documents, labelled by
category, and the domain documents, labelled by domain.

Each document is a chunk with its text, its vector and, when it has one, its
label. A guardrail document may have no category; whether a label is allowed
is checked by the caller, not here.

The functions take an ``embed`` callable, which turns a text into its chunks
with their vectors, and the vector size of the model behind it.
"""

import time
from enum import Enum

from opensearchpy.helpers import scan

from app.utils.logger import get_logger

logger = get_logger(__name__)

SEARCH_PIPELINE = "nlp-guardrails-documents-search-pipeline"
MAX_LABELS = 1000


class EmptyTextError(ValueError):
    """A text that gives no chunks, so no document: empty, or only spaces."""


class VectorSizeError(ValueError):
    """The index holds vectors of another size than the model of the tenant."""


class DocumentKind(str, Enum):
    """The kinds of labelled documents, as named in the API paths."""

    GUARDRAILS = "guardrails"
    DOMAINS = "domains"

    @property
    def label_field(self) -> str:
        """The field of the document that holds its label."""
        return "category" if self is DocumentKind.GUARDRAILS else "domain"

    def index(self, tenant_id: str) -> str:
        """The index of the tenant that holds this kind of documents."""
        if self is DocumentKind.GUARDRAILS:
            return f"{tenant_id}-guardrails-documents-index"
        return f"{tenant_id}-domain-documents-index"


def ensure_index(client, kind: DocumentKind, index: str, vector_size: int):
    """
    Create the index when missing, with a KNN vector field as wide as the
    vectors of the model and the label as a keyword.

    Without the explicit mapping OpenSearch would create the index on the first
    write with a dynamic mapping, where the vectors are plain lists of numbers
    that no KNN query can search. An index created by the older loaders has no
    label field, which is added as a keyword.

    :raises VectorSizeError: if the index has vectors of another size, as after
        a change of model: the documents have to be reindexed first
    """
    label_field = kind.label_field
    if client.indices.exists(index=index):
        mapping = client.indices.get_mapping(index=index)
        properties = next(iter(mapping.values()))["mappings"].get("properties", {})
        indexed_size = properties.get("vector", {}).get("dimension")
        if indexed_size and vector_size and indexed_size != vector_size:
            raise VectorSizeError(
                f"The documents have vectors of {indexed_size} numbers and the "
                f"model of the tenant gives {vector_size}: reindex them first."
            )
        if label_field not in properties:
            client.indices.put_mapping(
                index=index,
                body={"properties": {label_field: {"type": "keyword"}}},
            )
        return

    client.indices.create(
        index=index,
        body={
            "settings": {"index": {"knn": True}},
            "mappings": {
                "properties": {
                    "timestamp": {"type": "date"},
                    "chunkText": {"type": "text"},
                    label_field: {"type": "keyword"},
                    "vector": {"type": "knn_vector", "dimension": vector_size},
                }
            },
        },
    )
    client.transport.perform_request(
        "PUT",
        f"/_search/pipeline/{SEARCH_PIPELINE}",
        body={
            "description": "Post processor for hybrid search",
            "phase_results_processors": [
                {
                    "normalization-processor": {
                        "normalization": {"technique": "min_max"},
                        "combination": {
                            "technique": "arithmetic_mean",
                            "parameters": {"weights": [0.5, 0.5]},
                        },
                    }
                }
            ],
        },
    )
    client.indices.put_settings(
        index=index,
        body={"index": {"search": {"default_pipeline": SEARCH_PIPELINE}}},
    )


def _unlabelled(label_field: str) -> dict:
    return {"bool": {"must_not": {"exists": {"field": label_field}}}}


def list_documents(
    client,
    kind: DocumentKind,
    index: str,
    label: str | None,
    unlabelled: bool,
    page: int,
    size: int,
) -> dict:
    """
    A page of the documents, newest first and without their vectors, filtered
    by label or limited to the documents without one.
    """
    if not client.indices.exists(index=index):
        return {"total": 0, "documents": []}

    label_field = kind.label_field
    if unlabelled:
        query = _unlabelled(label_field)
    elif label:
        query = {"term": {label_field: label}}
    else:
        query = {"match_all": {}}

    response = client.search(
        index=index,
        body={
            "from": page * size,
            "size": size,
            "track_total_hits": True,
            "query": query,
            "sort": [{"timestamp": {"order": "desc"}}],
            "_source": ["chunkText", label_field],
        },
    )
    return {
        "total": response["hits"]["total"]["value"],
        "documents": [
            {
                "id": hit["_id"],
                "text": hit["_source"].get("chunkText"),
                "label": hit["_source"].get(label_field),
            }
            for hit in response["hits"]["hits"]
        ],
    }


def count_documents(client, kind: DocumentKind, index: str) -> dict:
    """
    The number of documents of each label, of those without one, and of all of
    them. A missing index has no documents.
    """
    if not client.indices.exists(index=index):
        return {"total": 0, "unlabelled": 0, "counts": {}}

    label_field = kind.label_field
    response = client.search(
        index=index,
        body={
            "size": 0,
            "aggs": {"labels": {"terms": {"field": label_field, "size": MAX_LABELS}}},
        },
    )
    unlabelled = client.count(index=index, body={"query": _unlabelled(label_field)})
    return {
        "total": client.count(index=index)["count"],
        "unlabelled": unlabelled["count"],
        "counts": {
            bucket["key"]: bucket["doc_count"]
            for bucket in response["aggregations"]["labels"]["buckets"]
        },
    }


def _documents(kind: DocumentKind, chunks: list, label: str | None) -> list:
    """The chunks as documents to index: their text, vector and label."""
    documents = []
    for chunk in chunks:
        document = {
            "timestamp": int(time.time() * 1000),
            "chunkText": chunk["chunkText"],
            "vector": chunk["vector"],
        }
        if label:
            document[kind.label_field] = label
        documents.append(document)
    return documents


def _bulk_index(client, index: str, documents: list) -> list:
    """Index the documents, visible on return, and give back their ids."""
    if not documents:
        return []
    actions = []
    for document in documents:
        actions.append({"index": {"_index": index}})
        actions.append(document)
    response = client.bulk(body=actions, refresh=True)
    if response.get("errors"):
        errors = [
            item["index"]["error"]
            for item in response["items"]
            if "error" in item["index"]
        ]
        raise RuntimeError(f"Failed to index {len(errors)} documents: {errors}")
    return [item["index"]["_id"] for item in response["items"]]


def add_documents(
    client,
    kind: DocumentKind,
    index: str,
    texts: list,
    embed,
    vector_size: int,
) -> list:
    """
    Embed and index the texts, each a ``(text, label)`` pair. A text may give
    more chunks, so more documents: the ids of all of them are returned.

    :raises EmptyTextError: if a text gives no chunks; nothing is indexed
    :raises VectorSizeError: if the index has vectors of another size; nothing
        is indexed
    """
    documents = []
    for text, label in texts:
        chunks = embed(text)
        if not chunks:
            raise EmptyTextError("The text of a document cannot be empty.")
        documents.extend(_documents(kind, chunks, label))
    ensure_index(client, kind, index, vector_size)
    return _bulk_index(client, index, documents)


def update_label(
    client, kind: DocumentKind, index: str, document_id: str, label: str | None
) -> list:
    """
    Change the label of a document, or remove it, without a new embedding.

    :raises opensearchpy.exceptions.NotFoundError: if the document is missing
    """
    if label:
        body = {"doc": {kind.label_field: label}}
    else:
        body = {
            "script": {
                "source": "ctx._source.remove(params.field)",
                "params": {"field": kind.label_field},
            }
        }
    client.update(index=index, id=document_id, body=body, refresh=True)
    return [document_id]


def update_text(
    client,
    kind: DocumentKind,
    index: str,
    document_id: str,
    text: str,
    embed,
    vector_size: int,
) -> list:
    """
    Replace a document with the chunks of a new text, which keep its label.
    The new documents have new ids.

    :raises opensearchpy.exceptions.NotFoundError: if the document is missing
    :raises EmptyTextError: if the new text gives no chunks; the document stays
    :raises VectorSizeError: if the index has vectors of another size; the
        document stays
    """
    source = client.get(index=index, id=document_id)["_source"]
    ids = add_documents(
        client,
        kind,
        index,
        [(text, source.get(kind.label_field))],
        embed,
        vector_size,
    )
    client.delete(index=index, id=document_id, refresh=True)
    return ids


def move_documents(
    client, kind: DocumentKind, index: str, source_label: str, target_label: str | None
) -> int:
    """
    Move every document of a label to another one, or to none, and return how
    many moved. A document moved to no label has no label field, like one that
    never had a label.
    """
    if not client.indices.exists(index=index):
        return 0
    if target_label:
        script = {
            "source": "ctx._source[params.field] = params.target",
            "params": {"field": kind.label_field, "target": target_label},
        }
    else:
        script = {
            "source": "ctx._source.remove(params.field)",
            "params": {"field": kind.label_field},
        }
    response = client.update_by_query(
        index=index,
        body={"query": {"term": {kind.label_field: source_label}}, "script": script},
        refresh=True,
    )
    return response["updated"]


def delete_documents(client, index: str, document_ids: list) -> int:
    """Delete the documents and return how many were deleted."""
    if not client.indices.exists(index=index):
        return 0
    response = client.delete_by_query(
        index=index,
        body={"query": {"ids": {"values": document_ids}}},
        refresh=True,
    )
    return response["deleted"]


def reindex_documents(
    client, kind: DocumentKind, index: str, embed, vector_size: int
) -> int:
    """
    Embed again every document with the current model and rebuild the index
    with its vector size, keeping texts and labels.

    All the texts are embedded before the index is touched: if the model fails,
    the index stays as it was. Returns the number of documents indexed.
    """
    if not client.indices.exists(index=index):
        return 0

    label_field = kind.label_field
    hits = scan(
        client,
        index=index,
        query={"_source": ["chunkText", label_field]},
    )
    documents = []
    for hit in hits:
        source = hit["_source"]
        documents.extend(
            _documents(kind, embed(source["chunkText"]), source.get(label_field))
        )

    logger.info(f"Rebuilding {index} with {len(documents)} documents")
    client.indices.delete(index=index)
    ensure_index(client, kind, index, vector_size)
    return len(_bulk_index(client, index, documents))
