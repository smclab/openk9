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

"""Domain detection of the user query.

input_domain_node keeps the domains of the documents scoring above
domain_threshold in the domain index; when none clears it, _llm_input_domain
asks the utility LLM to pick one among the first llm_candidates domains of the
tenant, by score. Only the domains of the tenant count, on both levels. The
detected domain is what the retriever later filters on, and what intent
detection reads to skip a second detection.
"""

from unittest.mock import MagicMock, patch

import pytest
from langchain_core.documents import Document
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.runnables import RunnableLambda

from app.rag.agentic_rag import (
    Domain,
    GraphState,
    RagGraph,
    _llm_domain_candidates,
)

QUERY = "Che copertura ho per la grandine?"


def _intent_domain(name, description=""):
    return {"name": name, "description": description}


def _graph(utility_llm=None, **configuration):
    graph = RagGraph.__new__(RagGraph)
    graph.tenant_id = "tenant-1"
    graph.user_id = None
    graph.chat_id = None
    graph.rag_type = "AGENTIC"
    graph.opensearch_host = "http://localhost:9200"
    graph.utility_llm = utility_llm
    graph.configuration = {
        "grpc_host_datasource": "localhost:50051",
        "grpc_host_embedding": "localhost:50052",
        "tenant_id": "tenant-1",
        "domain_threshold": 0.7,
        "enable_intent_detection": True,
        "intent_domains": [],
        **configuration,
    }
    return graph


def _run_node(graph, retrieved_docs, configured_domains):
    """The configured domains are the ones of the tenant, and the labels the
    domain index carries."""
    graph.configuration["intent_domains"] = graph.configuration["intent_domains"] or [
        _intent_domain(name) for name in configured_domains
    ]
    with patch(
        "app.rag.agentic_rag.get_embedding_model_configuration", return_value={}
    ), patch("app.rag.agentic_rag.OpenSearchDomainDocumentsRetriever") as mock_class:
        retriever = mock_class.return_value
        retriever.get_domains.return_value = configured_domains
        retriever.invoke.return_value = retrieved_docs

        return graph.input_domain_node(GraphState(current_query=QUERY))


def _domain_document(domain, score):
    return Document("chunk", metadata={"domain": domain, "score": score})


def test_the_domain_index_is_searched_with_the_query():
    graph = _graph(intent_domains=[_intent_domain("insurance")])
    embedding_configuration = {"model": "embedder"}

    with patch(
        "app.rag.agentic_rag.get_embedding_model_configuration",
        return_value=embedding_configuration,
    ) as mock_configuration, patch(
        "app.rag.agentic_rag.OpenSearchDomainDocumentsRetriever"
    ) as mock_class:
        retriever = mock_class.return_value
        retriever.get_domains.return_value = ["insurance"]
        retriever.invoke.return_value = [_domain_document("insurance", 0.9)]

        graph.input_domain_node(GraphState(current_query=QUERY))

    mock_configuration.assert_called_once_with(
        grpc_host="localhost:50051", tenant_id="tenant-1"
    )
    mock_class.assert_called_once_with(
        opensearch_host="http://localhost:9200",
        grpc_host_embedding="localhost:50052",
        embedding_model_configuration=embedding_configuration,
        uploaded_documents_index="tenant-1-domain-documents-index",
        retrieve_type="KNN",
        search_text=QUERY,
    )
    retriever.invoke.assert_called_once_with(QUERY)


def test_only_domains_above_threshold_are_kept():
    graph = _graph()

    state = _run_node(
        graph,
        [
            _domain_document("insurance", 0.9),
            _domain_document("insurance", 0.8),
            _domain_document("claims", 0.75),
            _domain_document("hr", 0.2),
        ],
        configured_domains=["insurance", "claims", "hr"],
    )

    assert sorted(state.domain) == ["claims", "insurance"]


def test_score_equal_to_threshold_counts_as_a_match():
    graph = _graph()

    state = _run_node(
        graph, [_domain_document("insurance", 0.7)], configured_domains=["insurance"]
    )

    assert state.domain == ["insurance"]


def test_detected_domain_lets_intent_detection_skip_a_new_detection():
    graph = _graph()

    state = _run_node(
        graph, [_domain_document("insurance", 0.9)], configured_domains=["insurance"]
    )

    assert graph.intent_detection_decision(state) == "rag_router"


def test_above_threshold_every_domain_is_kept_without_the_llm():
    graph = _graph(utility_llm=MagicMock())

    state = _run_node(
        graph,
        [_domain_document("billing", 0.9), _domain_document("how-to", 0.8)],
        configured_domains=["billing", "how-to"],
    )

    assert state.domain == ["billing", "how-to"]
    graph.utility_llm.assert_not_called()


def test_a_domain_document_outside_the_tenant_is_ignored():
    graph = _graph(intent_domains=[_intent_domain("billing"), _intent_domain("how-to")])

    with patch.object(
        RagGraph, "_llm_input_domain", return_value=Domain(domain=None)
    ) as mock_llm_domain:
        state = _run_node(
            graph,
            [_domain_document("shipping", 0.95)],
            configured_domains=["shipping"],
        )

    assert state.domain is None
    # "shipping" is not offered to the LLM either.
    offered = [d["name"] for d in mock_llm_domain.call_args.args[1]]
    assert offered == ["billing", "how-to"]


def test_llm_fallback_domain_is_stored_in_the_state():
    graph = _graph()

    with patch.object(
        RagGraph, "_llm_input_domain", return_value=Domain(domain=["claims"])
    ):
        state = _run_node(
            graph, [_domain_document("insurance", 0.1)], configured_domains=["claims"]
        )

    assert state.domain == ["claims"]


@pytest.mark.parametrize(
    "answer, expected",
    [(["shipping"], None), (["claims", "shipping"], ["claims"])],
)
def test_an_llm_domain_outside_the_tenant_counts_as_none(answer, expected):
    graph = _graph()

    with patch.object(
        RagGraph, "_llm_input_domain", return_value=Domain(domain=answer)
    ):
        state = _run_node(
            graph, [_domain_document("claims", 0.1)], configured_domains=["claims"]
        )

    assert state.domain == expected


def test_the_llm_gets_the_first_candidates_by_score_with_descriptions():
    prompts = []

    def llm(prompt_value):
        prompts.append(prompt_value.to_string())
        return AIMessage(content='{"domain": "claims"}')

    graph = _graph(
        RunnableLambda(llm),
        llm_candidates=2,
        intent_domains=[
            _intent_domain("billing", "Invoices and payments"),
            _intent_domain("claims", "Damage claims"),
            _intent_domain("how-to", "Guides"),
            _intent_domain("hr", "People"),
            _intent_domain("news", "Company news"),
        ],
    )

    state = _run_node(
        graph,
        [
            _domain_document("hr", 0.3),
            _domain_document("claims", 0.6),
            _domain_document("billing", 0.2),
            _domain_document("hr", 0.5),
        ],
        configured_domains=["billing", "claims", "hr"],
    )

    assert state.domain == ["claims"]
    assert "- claims: Damage claims" in prompts[0]
    assert "- hr: People" in prompts[0]
    for name in ("billing", "how-to", "news"):
        assert f"- {name}" not in prompts[0]


def test_no_llm_candidates_means_no_llm_call():
    graph = _graph(utility_llm=MagicMock(), llm_candidates=0)

    state = _run_node(
        graph, [_domain_document("claims", 0.1)], configured_domains=["claims"]
    )

    assert state.domain is None
    graph.utility_llm.assert_not_called()


def test_candidates_by_best_score_then_in_the_order_of_the_tenant():
    domains = [_intent_domain(name) for name in ("a", "b", "c", "d", "e")]
    documents = [
        _domain_document("d", 0.3),
        _domain_document("b", 0.6),
        _domain_document("d", 0.7),
    ]

    def names(limit):
        return [d["name"] for d in _llm_domain_candidates(domains, documents, limit)]

    assert names(None) == ["d", "b", "a", "c", "e"]
    assert names(3) == ["d", "b", "a"]
    assert names(1) == ["d"]
    assert names(10) == ["d", "b", "a", "c", "e"]


def test_llm_fallback_without_a_match_leaves_the_domain_empty():
    graph = _graph()

    with patch.object(RagGraph, "_llm_input_domain", return_value=Domain(domain="")):
        state = _run_node(
            graph, [_domain_document("insurance", 0.1)], configured_domains=["claims"]
        )

    assert state.domain is None


def test_llm_input_domain_parses_the_model_output():
    graph = _graph(FakeListChatModel(responses=['{"domain": ["insurance"]}']))

    result = graph._llm_input_domain(
        QUERY, [_intent_domain("insurance"), _intent_domain("claims")]
    )

    assert result.domain == ["insurance"]


def test_llm_input_domain_wraps_a_single_domain_in_a_list():
    graph = _graph(FakeListChatModel(responses=['{"domain": "insurance"}']))

    result = graph._llm_input_domain(QUERY, [_intent_domain("insurance")])

    assert result.domain == ["insurance"]


def test_llm_input_domain_maps_an_empty_domain_to_none():
    graph = _graph(FakeListChatModel(responses=['{"domain": ""}']))

    result = graph._llm_input_domain(QUERY, [_intent_domain("insurance")])

    assert result.domain is None


def test_llm_input_domain_reads_list_shaped_content():
    # Some providers return the content as a list of typed parts.
    graph = _graph(
        RunnableLambda(
            lambda _prompt: AIMessage(
                content=[{"type": "text", "text": '{"domain": ["claims"]}'}]
            )
        )
    )

    result = graph._llm_input_domain(QUERY, [_intent_domain("claims", "Damage claims")])

    assert result.domain == ["claims"]


def test_llm_input_domain_offers_the_candidates_to_the_model():
    prompts = []

    def llm(prompt_value):
        prompts.append(prompt_value.to_string())
        return AIMessage(content='{"domain": ["claims"]}')

    graph = _graph(RunnableLambda(llm))

    graph._llm_input_domain(QUERY, [_intent_domain("claims", "Damage claims")])

    assert "- claims: Damage claims" in prompts[0]
    assert QUERY in prompts[0]
    # The model is told the JSON shape the parser expects back.
    format_instructions = PydanticOutputParser(
        pydantic_object=Domain
    ).get_format_instructions()
    assert format_instructions in prompts[0]
