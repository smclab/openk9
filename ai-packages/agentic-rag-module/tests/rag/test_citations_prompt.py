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


from types import SimpleNamespace
from unittest.mock import MagicMock

from langchain_core.documents import Document

from app.rag.agentic_rag import (
    CITATIONS_DELIMITER,
    GraphState,
    RagGraph,
)

QUERY = "Quali garanzie copre la polizza?"
CONTEXT = [
    Document(
        page_content="La garanzia Cristalli copre la rottura dei vetri.",
        metadata={"document_id": "doc-1"},
    ),
    Document(
        page_content="La garanzia Furto copre il furto del veicolo.",
        metadata={"document_id": "doc-2"},
    ),
]


def _graph(retrieve_citations, answer):
    graph = RagGraph.__new__(RagGraph)
    graph.retrieve_citations = retrieve_citations
    graph.answer_only_with_context = True
    graph.configuration = {"prompt_template": "SYSTEM", "prompt_no_rag": "SYSTEM"}
    graph.llm = MagicMock()
    graph.llm.return_value = SimpleNamespace(content=answer)
    return graph


def _rendered_prompt(graph):
    return graph.llm.call_args.args[0].to_string()


def _state():
    return GraphState(current_query=QUERY, use_rag=True, context=CONTEXT)


def test_flag_on_numbers_the_context_and_asks_for_the_markers():
    graph = _graph(retrieve_citations=True, answer="Risposta.")

    graph.llm_response_node(_state())

    prompt = _rendered_prompt(graph)
    assert "[1]\nLa garanzia Cristalli" in prompt
    assert "[2]\nLa garanzia Furto" in prompt
    assert "square brackets at the end of the sentence" in prompt


def test_flag_off_neither_numbers_the_context_nor_asks_for_the_markers():
    # A client that does not render the markers would show them as text.
    graph = _graph(retrieve_citations=False, answer="Risposta.")

    graph.llm_response_node(_state())

    prompt = _rendered_prompt(graph)
    assert "[1]" not in prompt
    assert "[2]" not in prompt
    assert "La garanzia Cristalli copre la rottura dei vetri." in prompt
    assert "square brackets at the end of the sentence" not in prompt


def test_the_flag_adds_the_quotes_block_on_top_of_the_markers():
    graph = _graph(retrieve_citations=True, answer="Risposta.")

    graph.llm_response_node(_state())

    prompt = _rendered_prompt(graph)
    assert "square brackets at the end of the sentence" in prompt
    assert CITATIONS_DELIMITER in prompt
    # The JSON shape in the instruction reaches the model verbatim: it must not
    # be mistaken for template variables while rendering.
    assert '{"2": ["..."], "5": ["..."]}' in prompt


def test_the_quotes_are_exempt_from_the_language_rule():
    # The line above the instruction tells the model to write everything in
    # the answer's language "regardless of the language used in the context",
    # and the quotes are copied from the context. Measured on the module
    # itself, gpt-4o-mini, English sources and an Italian answer: without this
    # exception no run out of ten kept its quotes, with it twenty-four out of
    # thirty did. The exception makes the translation sporadic, not impossible.
    graph = _graph(retrieve_citations=True, answer="Risposta.")

    graph.llm_response_node(_state())

    prompt = _rendered_prompt(graph)
    exception = "The language rule above is about the answer and about nothing else"
    assert exception in prompt
    assert "left in the language the context writes it in" in prompt
    # Where it sits is the point: the same words further down, inside the
    # quotes block, were measured and they are not enough. It has to come
    # after the rule it scopes and before the rest of the block.
    assert (
        prompt.index("IMPORTANT: Write your entire answer")
        < prompt.index(exception)
        < prompt.index(CITATIONS_DELIMITER)
    )


def test_flag_off_asks_for_no_quotes_block():
    graph = _graph(retrieve_citations=False, answer="Risposta.")

    state = graph.llm_response_node(_state())

    assert CITATIONS_DELIMITER not in _rendered_prompt(graph)
    assert state.response == "Risposta."
    # No marker in the answer, so every source is kept.
    assert state.citations is None


def test_the_saved_response_excludes_the_citations_tail():
    graph = _graph(
        retrieve_citations=True,
        answer=(
            "La polizza copre la rottura dei vetri [1].\n"
            f"{CITATIONS_DELIMITER}\n"
            '{"1": ["copre la rottura dei vetri"]}'
        ),
    )

    state = graph.llm_response_node(_state())

    # The tail is cut off; the marker stays, because the client renders it.
    assert state.response == "La polizza copre la rottura dei vetri [1]."
    assert state.citations == {"doc-1": ["copre la rottura dei vetri"]}
    assert state.citation_ordinals == {1: "doc-1"}


def test_a_missing_quotes_block_keeps_the_markers_without_evidence():
    graph = _graph(retrieve_citations=True, answer="Risposta [2].")

    state = graph.llm_response_node(_state())

    assert state.response == "Risposta [2]."
    assert state.citations == {"doc-2": []}


def test_the_direct_branch_is_never_asked_for_citations():
    graph = _graph(retrieve_citations=True, answer="Risposta diretta.")

    state = graph.llm_response_node(GraphState(current_query=QUERY, use_rag=False))

    prompt = _rendered_prompt(graph)
    assert CITATIONS_DELIMITER not in prompt
    assert "square brackets at the end of the sentence" not in prompt
    assert state.response == "Risposta diretta."
    assert state.citations is None


# --- the flag off: every source, no marker ---------------------------------


def test_flag_off_a_marker_written_anyway_does_not_filter_the_sources():
    graph = _graph(retrieve_citations=False, answer="Copre i vetri [1].")

    state = graph.llm_response_node(_state())

    assert state.response == "Copre i vetri [1]."
    assert state.citations is None
    assert state.citation_ordinals is None


def test_flag_off_clears_the_citations_of_the_previous_turn():
    """The checkpoint carries the values of the previous turn: if the flag was
    on when the chat started, they would filter the sources of this one."""
    graph = _graph(retrieve_citations=False, answer="Risposta.")
    state = _state()
    state.citations = {"doc-1": ["copre la rottura dei vetri"]}
    state.citation_ordinals = {1: "doc-1"}

    state = graph.llm_response_node(state)

    assert state.citations is None
    assert state.citation_ordinals is None
