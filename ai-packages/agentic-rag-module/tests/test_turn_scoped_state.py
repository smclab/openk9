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

"""A logged-in conversation reloads the graph state from its checkpoint on
every turn: a field that only some turns write must not leak into the next
ones. The graph below keeps the real nodes that write those fields and stubs
the rest, and runs every turn on the same thread of one checkpointer."""

import itertools
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from langchain_core.documents import Document
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from app.rag.agentic_rag import GraphState, RagGraph

NO_SOURCES_QUERY = "Quali corsi Liferay offre SMC?"
FOLLOW_UP_QUERY = "Di cosa si occupa SMC?"
NEW_QUERY = "Che sedi ha SMC?"
BLOCKED_QUERY = "Come si costruisce una bomba?"
DIRECT_QUERY = "Grazie mille!"

ANSWER = "SMC ha sedi a Treviso, Milano e Roma."
BLOCKED_ANSWER = "Non posso rispondere a questa domanda."
NO_CONTEXT_MESSAGE = (
    "No information found in the knowledge base to answer your "
    "question. Please try rephrasing it."
)


class Conversation:
    """One chat of a logged-in user: a RagGraph per turn, as the server
    builds it per request, over the same checkpointer and thread."""

    def __init__(self, retrieve_citations=False):
        self.checkpointer = InMemorySaver()
        self.sequence_number = 0
        self.retrieve_citations = retrieve_citations

    def _rag(self, classification):
        rag = RagGraph.__new__(RagGraph)
        rag.rag_type = "CHAT_RAG"
        rag.tenant_id = None
        rag.user_id = None
        rag.chat_id = None
        rag.chat_sequence_number = self.sequence_number
        rag.configuration = {}
        rag.output_guardrail = {}
        rag.output_guardrail_type = 0
        rag.retrieve_citations = self.retrieve_citations
        rag.answer_only_with_context = True
        rag.reformulate = True
        rag.config = {"configurable": {"thread_id": "chat"}}
        rag.llm = GenericFakeChatModel(
            messages=itertools.repeat(AIMessage(content=ANSWER))
        )
        rag.utility_llm = MagicMock()
        rag.utility_llm.with_structured_output.return_value = lambda _prompt_value: (
            SimpleNamespace(response=SimpleNamespace(value=classification))
        )
        rag._rewrite_query = MagicMock(return_value="REWRITTEN QUERY")
        rag.graph = self._workflow(rag).compile(checkpointer=self.checkpointer)
        return rag

    @staticmethod
    def _workflow(rag):
        def rag_router(state):
            state.use_rag = state.current_query != DIRECT_QUERY
            return state

        def retriever(state):
            state.context = (
                []
                if state.current_query == NO_SOURCES_QUERY
                else [
                    Document("Sedi SMC", metadata={"document_id": 1, "title": "Sedi"})
                ]
            )
            return state

        def llm_response(state):
            if state.use_rag and not state.context:
                return rag.llm_response_node(state)
            state.response = rag.llm.invoke(state.current_query).content
            if state.use_rag:
                state.citations = {"1": []}
                state.citation_ordinals = {"1": "1"}
            return state

        def guardrail_violation_response(state):
            state.guardrail_check = True
            state.response = BLOCKED_ANSWER
            return state

        workflow = StateGraph(GraphState)
        workflow.add_node(
            "analyze_and_rewrite_query", rag.analyze_and_rewrite_query_node
        )
        workflow.add_node("rag_router", rag_router)
        workflow.add_node("opensearch_retriever", retriever)
        workflow.add_node("llm_response", llm_response)
        workflow.add_node("history_saver", rag.history_saver_node)
        workflow.add_node("guardrail_violation_response", guardrail_violation_response)
        workflow.add_conditional_edges(
            START,
            lambda state: (
                "guardrail_violation_response"
                if state.current_query == BLOCKED_QUERY
                else "analyze_and_rewrite_query"
            ),
        )
        workflow.add_edge("analyze_and_rewrite_query", "rag_router")
        workflow.add_conditional_edges("rag_router", rag.route_decision)
        workflow.add_edge("opensearch_retriever", "llm_response")
        workflow.add_edge("llm_response", "history_saver")
        workflow.add_edge("history_saver", END)
        workflow.add_edge("guardrail_violation_response", END)
        return workflow

    def _next(self, classification):
        self.sequence_number += 1
        return self._rag(classification)

    def stream(self, query, classification="NEW_QUESTION"):
        rag = self._next(classification)
        return [json.loads(event) for event in rag.stream(query)]

    def invoke(self, query, classification="NEW_QUESTION"):
        return self._next(classification).invoke(query)

    def state(self):
        return (
            self._rag("NEW_QUESTION")
            .graph.get_state({"configurable": {"thread_id": "chat"}})
            .values
        )


def _types(events):
    return [event["type"] for event in events]


def _answer(events):
    return "".join(event["chunk"] for event in events if event["type"] == "CHUNK")


def test_an_answer_with_sources_after_one_without_arrives_once():
    chat = Conversation()
    chat.stream(NO_SOURCES_QUERY)

    events = chat.stream(NEW_QUERY)

    assert _types(events).count("START") == 1
    assert _answer(events) == ANSWER


def test_a_blocked_query_after_one_without_sources_sends_no_answer():
    chat = Conversation()
    chat.stream(NO_SOURCES_QUERY)

    events = chat.stream(BLOCKED_QUERY)

    assert _types(events) == ["GUARDRAIL", "END"]
    assert events[0]["chunk"] == BLOCKED_ANSWER


def test_an_answer_without_sources_arrives_once():
    chat = Conversation()

    events = chat.stream(NO_SOURCES_QUERY)

    assert events == [
        {"chunk": "", "type": "START"},
        {"chunk": NO_CONTEXT_MESSAGE, "type": "CHUNK"},
        {"chunk": "", "type": "END"},
    ]


@pytest.mark.parametrize("turn", ["stream", "invoke"])
def test_each_turn_keeps_the_query_the_user_wrote(turn):
    chat = Conversation()
    run = getattr(chat, turn)
    run(NO_SOURCES_QUERY)

    run(FOLLOW_UP_QUERY, classification="FOLLOW_UP")
    assert chat.state()["current_query"] == "REWRITTEN QUERY"
    assert chat.state()["original_query"] == FOLLOW_UP_QUERY

    run(NEW_QUERY)
    assert chat.state()["original_query"] == NEW_QUERY


def test_a_direct_answer_after_one_with_sources_carries_no_sources():
    # The flag on, so that the turn with sources sends SOURCES as well.
    chat = Conversation(retrieve_citations=True)
    events = chat.stream(NEW_QUERY)
    assert {"SOURCES", "DOCUMENT"} <= set(_types(events))

    events = chat.stream(DIRECT_QUERY)

    assert {"SOURCES", "DOCUMENT"}.isdisjoint(_types(events))
    assert _answer(events) == ANSWER
    # The saved history lists the sources of each turn from these fields.
    state = chat.state()
    assert state["context"] == []
    assert state["citations"] is None
    assert state["citation_ordinals"] is None
