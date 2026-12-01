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
"""What retrieve_citations turns on in the stream: the SOURCES event ahead of
the answer, and DOCUMENT events only for the sources the answer marks.

With the flag off the stream is the one a client without marker rendering
expects: no SOURCES, and one DOCUMENT per retrieved source, with no ordinal.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from langchain_core.documents import Document

from app.rag.agentic_rag import RagGraph

CONTEXT = [
    Document("chunk A", metadata={"document_id": "doc-1", "title": "Uno"}),
    Document("chunk B", metadata={"document_id": "doc-2", "title": "Due"}),
]


def _graph(retrieve_citations, answer, state_values):
    """RagGraph stub on the plain stream branch, whose graph streams the given
    answer and ends in the given state."""
    graph = RagGraph.__new__(RagGraph)
    graph.retrieve_citations = retrieve_citations
    graph.output_guardrail = {}
    graph.output_guardrail_type = 0
    graph.config = {}
    graph.chat_sequence_number = 2
    graph.tenant_id = None
    graph.user_id = None
    graph.chat_id = None
    graph.rag_type = "CHAT_RAG"

    graph.graph = MagicMock()
    graph.graph.stream.return_value = [
        (SimpleNamespace(content=answer), {"langgraph_node": "llm_response"})
    ]
    graph.graph.get_state.return_value = SimpleNamespace(
        values={"context": CONTEXT, **state_values}
    )
    return graph


def _events(graph):
    return [json.loads(event) for event in graph.stream("Domanda?")]


def test_flag_off_sends_every_source_and_no_sources_map():
    events = _events(
        _graph(
            False,
            "Risposta.",
            {"citations": None, "citation_ordinals": None},
        )
    )

    assert [event["type"] for event in events] == [
        "START",
        "CHUNK",
        "DOCUMENT",
        "DOCUMENT",
        "END",
    ]
    assert [event["chunk"] for event in events if event["type"] == "DOCUMENT"] == [
        {"citations": [], "title": "Uno"},
        {"citations": [], "title": "Due"},
    ]


def test_flag_on_sends_the_sources_map_first_and_only_the_marked_sources():
    events = _events(
        _graph(
            True,
            "Risposta [2].",
            {"citations": {"doc-2": ["chunk B"]}, "citation_ordinals": {"2": "doc-2"}},
        )
    )

    assert [event["type"] for event in events] == [
        "SOURCES",
        "START",
        "CHUNK",
        "DOCUMENT",
        "END",
    ]
    assert [event["chunk"] for event in events if event["type"] == "DOCUMENT"] == [
        {"ordinal": 2, "citations": [{"quote": "chunk B"}], "title": "Due"},
    ]
