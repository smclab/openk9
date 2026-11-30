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

"""Domain detection is skipped when there is nothing to detect.

The intent detection runs only when the tenant enables it, has domains of its
own and has labelled documents in its domain index. Otherwise
``input_domain_node`` returns before embedding the query or asking the LLM,
and clears the domain the turn carries: the NEW_QUESTION marker of query
analysis or the domain of a previous turn, which the retriever would read back
as a domain filter.
"""

from unittest.mock import MagicMock, patch

import pytest
from langchain_core.documents import Document

from app.rag.agentic_rag import Domain, GraphState, RagGraph

INTENT_DOMAINS = [{"name": "insurance", "description": "Policies and claims"}]


def _graph(**configuration):
    """Bare RagGraph carrying only what input_domain_node reaches for."""
    graph = RagGraph.__new__(RagGraph)
    graph.tenant_id = None
    graph.user_id = None
    graph.chat_id = None
    graph.opensearch_host = "http://localhost:9200"
    graph.utility_llm = MagicMock()
    graph.configuration = {
        "grpc_host_datasource": "localhost:50051",
        "grpc_host_embedding": "localhost:50052",
        "tenant_id": "tenant-1",
        "domain_threshold": 0.7,
        "enable_intent_detection": True,
        "intent_domains": INTENT_DOMAINS,
        **configuration,
    }
    return graph


def _domain_document(domain, score):
    return Document("chunk", metadata={"domain": domain, "score": score})


def _run_node(graph, state, indexed_domains, documents=()):
    with (
        patch(
            "app.rag.agentic_rag.get_embedding_model_configuration", return_value={}
        ) as mock_configuration,
        patch("app.rag.agentic_rag.OpenSearchDomainDocumentsRetriever") as mock_class,
    ):
        retriever = mock_class.return_value
        retriever.get_domains.return_value = indexed_domains
        retriever.invoke.return_value = list(documents)

        result = graph.input_domain_node(state)

    return result, mock_configuration, mock_class


@pytest.mark.parametrize(
    "configuration",
    [
        {"enable_intent_detection": False},
        {"enable_intent_detection": None},
        {"intent_domains": []},
        {"intent_domains": None},
    ],
    ids=["disabled", "flag missing", "no domain", "domains missing"],
)
def test_disabled_or_unconfigured_detection_touches_nothing(configuration):
    # Neither the embedding configuration nor the domain index is read.
    graph = _graph(**configuration)
    state = GraphState(current_query="Che copertura ho?", domain=["insurance"])

    result, mock_configuration, mock_class = _run_node(
        graph, state, ["insurance"], [_domain_document("insurance", 0.9)]
    )

    mock_configuration.assert_not_called()
    mock_class.assert_not_called()
    graph.utility_llm.assert_not_called()
    assert result.domain is None


def test_an_empty_domain_index_skips_retrieval_and_llm():
    graph = _graph()
    state = GraphState(current_query="Che copertura ho?")

    result, _, mock_class = _run_node(graph, state, [])

    retriever = mock_class.return_value
    retriever.get_domains.assert_called_once_with()
    retriever.invoke.assert_not_called()
    graph.utility_llm.assert_not_called()
    assert result.domain is None


@pytest.mark.parametrize(
    "configuration, indexed_domains",
    [
        ({"enable_intent_detection": False}, ["insurance"]),
        ({"intent_domains": []}, ["insurance"]),
        ({}, []),
    ],
    ids=["disabled", "no domain", "empty index"],
)
def test_a_skipped_detection_clears_the_intent_marker(configuration, indexed_domains):
    # analyze_and_rewrite_query_node parks NEW_QUESTION in the same field, and
    # opensearch_retriever_node reads it back as a domain filter: leaving it in
    # place would filter retrieval on a domain that does not exist.
    graph = _graph(**configuration)
    state = GraphState(current_query="Che copertura ho?", domain=["NEW_QUESTION"])

    result, _, _ = _run_node(graph, state, indexed_domains)

    assert result.domain is None


def test_domain_configured_runs_detection():
    graph = _graph()
    state = GraphState(current_query="Che copertura ho?", domain=["NEW_QUESTION"])

    result, _, mock_class = _run_node(
        graph, state, ["insurance"], [_domain_document("insurance", 0.9)]
    )

    mock_class.return_value.invoke.assert_called_once_with("Che copertura ho?")
    graph.utility_llm.assert_not_called()
    assert result.domain == ["insurance"]


def test_below_threshold_fallback_offers_the_domains_of_the_tenant():
    graph = _graph()
    state = GraphState(current_query="Che copertura ho?")

    with patch.object(
        RagGraph, "_llm_input_domain", return_value=Domain(domain=["insurance"])
    ) as mock_llm_domain:
        result, _, _ = _run_node(
            graph, state, ["insurance"], [_domain_document("insurance", 0.1)]
        )

    mock_llm_domain.assert_called_once_with("Che copertura ho?", INTENT_DOMAINS)
    assert result.domain == ["insurance"]
