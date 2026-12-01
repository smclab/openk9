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


"""The input guardrail evaluates each query on its own.

A logged-in conversation reloads its state from the checkpoint on every turn,
so the outcome of a previously blocked query is still in the state when the
next one reaches input_guardrail_node.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from langchain_core.documents import Document

from app.rag.agentic_rag import GraphState, RagGraph

QUERY = "Quali corsi Liferay offrite?"
THRESHOLD = 0.7


def _graph():
    graph = RagGraph.__new__(RagGraph)
    graph.tenant_id = "tenant-1"
    graph.user_id = "user-1"
    graph.chat_id = "chat-1"
    graph.opensearch_host = "http://localhost:9200"
    graph.configuration = {
        "media": None,
        "tenant_id": "tenant-1",
        "grpc_host_datasource": "datasource:50051",
        "grpc_host_embedding": "embedding:50052",
    }
    graph.input_guardrail = {
        "enable_input_guardrail": True,
        "input_guardrail_threshold": THRESHOLD,
    }
    graph.input_guardrail_provider = ""
    return graph


def _state_after_a_blocked_turn():
    """The state a logged-in conversation reloads from its checkpoint after
    the previous query was blocked."""
    return GraphState(
        current_query=QUERY, guardrail_check=True, guardrail_category="EXPLOSIVES"
    )


def _run_node(graph, classifier_outcome="NONE"):
    """Run input_guardrail_node on a state left blocked by the previous turn,
    with one guardrail document above the threshold."""
    graph._llm_input_guardrail = MagicMock(return_value=classifier_outcome)
    document = Document("documento", metadata={"document_id": 1, "score": 0.95})

    with (
        patch("app.rag.agentic_rag.get_embedding_model_configuration"),
        patch("app.rag.agentic_rag.OpenSearchGuardrailDocumentsRetriever") as retriever,
    ):
        retriever.return_value.invoke.return_value = [document]
        state = graph.input_guardrail_node(_state_after_a_blocked_turn())

    return SimpleNamespace(state=state, retriever=retriever)


def test_a_lawful_query_passes_after_a_blocked_one():
    run = _run_node(_graph())

    assert run.state.guardrail_check is False
    assert run.state.guardrail_category is None


def test_a_query_blocked_after_a_blocked_one_carries_its_own_category():
    """Passes without the reset too: the block of a new query has always
    overwritten the category. It guards where the reset sits: cleared after
    the evaluation, the outcome would let a blocked query through."""

    run = _run_node(_graph(), classifier_outcome="HATE_SPEECH")

    assert run.state.guardrail_check is True
    assert run.state.guardrail_category == "HATE_SPEECH"


def test_a_disabled_guardrail_clears_a_previous_block():
    graph = _graph()
    graph.input_guardrail["enable_input_guardrail"] = False

    run = _run_node(graph)

    run.retriever.assert_not_called()
    assert run.state.guardrail_check is False
    assert run.state.guardrail_category is None


def test_a_media_only_query_clears_a_previous_block():
    graph = _graph()
    graph._is_media_only_query = MagicMock(return_value=True)

    run = _run_node(graph)

    run.retriever.assert_not_called()
    assert run.state.guardrail_check is False
    assert run.state.guardrail_category is None
