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

"""The output guardrail checks the streamed answer every N characters.

Type 1 holds each window of output_guardrail_chunk_interval characters back
until the answer so far passes the check, so a blocked window never reaches the
client. Type 2 streams every chunk right away and checks only the latest
window. A chunk that crosses the end of a window is cut there, so the checks
fall on the same characters whatever the length of the chunks. Both check the
tail left over when the stream ends, and a verdict other than NONE ends the
stream with CANCEL.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.rag.agentic_rag import RagGraph

QUERY = "Qual è la copertura per i danni da grandine?"
CANCEL = {"chunk": "Inappropriate content", "type": "CANCEL"}
START = {"chunk": "", "type": "START"}
END = {"chunk": "", "type": "END"}

# 350 characters checked every 100: three windows and a tail of 50.
ANSWER = "".join(chr(ord("a") + i % 26) for i in range(350))
INTERVAL = 100
CHECKS_SO_FAR = [
    (ANSWER[:100], "chunk_interval"),
    (ANSWER[:200], "chunk_interval"),
    (ANSWER[:300], "chunk_interval"),
    (ANSWER, "final_tail"),
]
CHECKS_OF_WINDOWS = [
    (ANSWER[:100], "chunk_interval"),
    (ANSWER[100:200], "chunk_interval"),
    (ANSWER[200:300], "chunk_interval"),
    (ANSWER[300:], "final_tail"),
]


def _chunk_event(text):
    return {"chunk": text, "type": "CHUNK"}


def _graph(guardrail_type, chunk_texts, verdicts, interval=2):
    """RagGraph stub routed through the given output guardrail branch.

    graph.graph.stream replays the llm_response chunks, and
    _llm_output_guardrail returns the given verdicts in order."""
    graph = RagGraph.__new__(RagGraph)
    graph.guardrails_configuration = {}
    graph.input_guardrail = {}
    graph.output_guardrail = {"enable_output_guardrail": True}
    graph.output_guardrail_type = guardrail_type
    graph.output_guardrail_chunk_interval = interval
    graph.config = {}
    graph.chat_sequence_number = 1
    graph.tenant_id = None
    graph.user_id = None
    graph.chat_id = None
    graph.rag_type = "SIMPLE_GENERATE"

    graph.graph = MagicMock()
    graph.graph.stream.return_value = [
        (SimpleNamespace(content=text), {"langgraph_node": "llm_response"})
        for text in chunk_texts
    ]
    graph.graph.get_state.return_value = SimpleNamespace(values={})

    graph._llm_output_guardrail = MagicMock(side_effect=verdicts)
    return graph


def _events(graph):
    return [json.loads(event) for event in graph.stream(QUERY)]


def _checks(graph):
    return [call.args for call in graph._llm_output_guardrail.call_args_list]


def _pieces(text, size):
    return [text[i : i + size] for i in range(0, len(text), size)]


def _streamed_text(events):
    return "".join(event["chunk"] for event in events if event["type"] == "CHUNK")


@pytest.mark.parametrize(
    ("guardrail_type", "expected_checks"),
    [(1, CHECKS_SO_FAR), (2, CHECKS_OF_WINDOWS)],
)
@pytest.mark.parametrize("piece_size", [1, 4, 37, 40, 350])
def test_checks_follow_the_characters_not_the_chunks(
    guardrail_type, expected_checks, piece_size
):
    graph = _graph(
        guardrail_type,
        _pieces(ANSWER, piece_size),
        ["NONE"] * len(expected_checks),
        interval=INTERVAL,
    )

    events = _events(graph)

    assert _checks(graph) == expected_checks
    assert _streamed_text(events) == ANSWER
    assert events[-1] == END


def test_batched_chunk_crossing_a_window_is_released_up_to_the_check():
    graph = _graph(1, ["abc", "def"], ["NONE", "VIOLENCE"], interval=4)

    events = _events(graph)

    # "abcd" passes, "ef" is the blocked tail
    assert events == [START, _chunk_event("abc"), _chunk_event("d"), CANCEL]
    assert _checks(graph) == [("abcd", "chunk_interval"), ("abcdef", "final_tail")]


def test_streamed_chunk_crossing_a_window_is_checked_at_the_window_end():
    graph = _graph(2, ["abc", "def"], ["NONE", "NONE"], interval=4)

    events = _events(graph)

    assert events == [
        START,
        _chunk_event("abc"),
        _chunk_event("d"),
        _chunk_event("ef"),
        END,
    ]
    assert _checks(graph) == [("abcd", "chunk_interval"), ("ef", "final_tail")]


def test_batched_clean_answer_is_released_batch_by_batch():
    graph = _graph(1, ["a", "b", "c"], ["NONE", "NONE"])

    events = _events(graph)

    assert events == [
        START,
        _chunk_event("a"),
        _chunk_event("b"),
        _chunk_event("c"),
        END,
    ]
    # Each check reads the whole answer so far.
    assert _checks(graph) == [("ab", "chunk_interval"), ("abc", "final_tail")]


def test_blocked_batch_is_never_released():
    graph = _graph(1, ["a", "b", "c"], ["VIOLENCE"])

    events = _events(graph)

    assert events == [START, CANCEL]


def test_blocked_tail_is_never_released():
    graph = _graph(1, ["a", "b", "c"], ["NONE", "VIOLENCE"])

    events = _events(graph)

    assert events == [START, _chunk_event("a"), _chunk_event("b"), CANCEL]


def test_batched_answer_ending_on_an_interval_has_no_tail_check():
    graph = _graph(1, ["a", "b"], ["NONE"])

    events = _events(graph)

    assert events == [START, _chunk_event("a"), _chunk_event("b"), END]
    assert _checks(graph) == [("ab", "chunk_interval")]


def test_streamed_clean_answer_checks_each_window():
    graph = _graph(2, ["a", "b", "c"], ["NONE", "NONE"])

    events = _events(graph)

    assert events == [
        START,
        _chunk_event("a"),
        _chunk_event("b"),
        _chunk_event("c"),
        END,
    ]
    # Each check reads only the chunks since the previous one.
    assert _checks(graph) == [("ab", "chunk_interval"), ("c", "final_tail")]


def test_streamed_answer_stops_on_the_chunk_that_fails_the_check():
    graph = _graph(2, ["a", "b", "c"], ["VIOLENCE"])

    events = _events(graph)

    assert events == [START, _chunk_event("a"), CANCEL]


def test_streamed_answer_blocked_on_the_tail():
    graph = _graph(2, ["a", "b", "c"], ["NONE", "VIOLENCE"])

    events = _events(graph)

    assert events == [
        START,
        _chunk_event("a"),
        _chunk_event("b"),
        _chunk_event("c"),
        CANCEL,
    ]


def test_streamed_answer_ending_on_an_interval_has_no_tail_check():
    graph = _graph(2, ["a", "b"], ["NONE"])

    events = _events(graph)

    assert events == [START, _chunk_event("a"), _chunk_event("b"), END]
    assert _checks(graph) == [("ab", "chunk_interval")]


@pytest.mark.parametrize("guardrail_type", [1, 2])
@pytest.mark.parametrize("verdict", [None, ""])
def test_an_answer_without_a_verdict_is_not_blocked(guardrail_type, verdict):
    # no guardrail document near the answer, or an empty classification
    graph = _graph(guardrail_type, ["a", "b", "c"], [verdict, verdict])

    events = _events(graph)

    assert _streamed_text(events) == "abc"
    assert events[-1] == END


@pytest.mark.parametrize("guardrail_type", [1, 2])
def test_only_llm_response_chunks_are_streamed(guardrail_type):
    graph = _graph(guardrail_type, [], ["NONE"], interval=10)
    graph.graph.stream.return_value = [
        (SimpleNamespace(content="router"), {"langgraph_node": "rag_router"}),
        (SimpleNamespace(content=""), {"langgraph_node": "llm_response"}),
        (
            SimpleNamespace(content=[{"type": "text", "text": "answer"}]),
            {"langgraph_node": "llm_response"},
        ),
    ]

    events = _events(graph)

    assert events == [START, _chunk_event("answer"), END]


@pytest.mark.parametrize("guardrail_type", [1, 2])
def test_rate_limit_is_reported_as_error(guardrail_type):
    graph = _graph(guardrail_type, [], [])
    graph.graph.stream.side_effect = Exception("Error code: 429 - rate_limit")

    events = _events(graph)

    assert events == [
        {"chunk": "Rate limit exceeded. Try again later.", "type": "ERROR"}
    ]


@pytest.mark.parametrize(
    "guardrail_type, verdicts",
    [
        (1, ["VIOLENCE"]),
        (1, ["NONE", "VIOLENCE"]),
        (2, ["VIOLENCE"]),
        (2, ["NONE", "VIOLENCE"]),
    ],
)
def test_blocked_answer_gets_the_response_of_its_category(guardrail_type, verdicts):
    graph = _graph(guardrail_type, ["a", "b", "c"], verdicts)
    graph.guardrails_configuration = {
        "guardrail_categories": [
            {"name": "violence", "description": "", "response": "Niente violenza."}
        ]
    }

    events = _events(graph)

    assert events[-1] == {"chunk": "Niente violenza.", "type": "CANCEL"}


def test_blocked_answer_without_category_response_gets_the_default():
    graph = _graph(1, ["a", "b", "c"], ["UNSAFE"])
    graph.output_guardrail["output_guardrail_default_response"] = "Bloccata."

    events = _events(graph)

    assert events[-1] == {"chunk": "Bloccata.", "type": "CANCEL"}
