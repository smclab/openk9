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
"""The output guardrail on the stream of the answer, for the three types of agentic-rag-module.

- type 1 holds the chunks back ``chunk_interval_chars`` characters at a time and sends them only
  after the check;
- type 2 sends the chunks as they come and checks the last window every ``chunk_interval_chars``
  characters;
- type 3, the scope gate, holds the first characters back for a single check.

A blocked answer ends with CANCEL: no END, and ``post_stream`` (title and save) is not called.
The checks are stubs here: what is tested is which text is checked, and what leaves before.
A chunk that crosses the end of a window is cut there, so the checks fall on the same characters
whatever the length of the chunks.
"""

import asyncio
import json

import pytest

from app.rag.agentic.streaming import (
    CHUNK_SIZE,
    OUTPUT_GUARDRAIL_CANCEL_MESSAGE,
    deltas_from_message,
    stream_answer,
)

#: Five pieces of CHUNK_SIZE: enough to tell "held back" from "already sent".
MESSAGE = "".join(str(i) * CHUNK_SIZE for i in range(5))
CHUNK_INTERVAL_CHARS = CHUNK_SIZE * 3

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


async def _deltas(pieces):
    for piece in pieces:
        yield piece


def _stream(
    *,
    guardrail_type,
    outcome="NONE",
    scope="VALID",
    prefix_chars=250,
    message=MESSAGE,
    pieces=None,
    interval=CHUNK_INTERVAL_CHARS,
    output_guardrail_response=None,
):
    checks, posted = [], []

    async def output_check(answer, stage):
        checks.append((answer, stage))
        return outcome

    async def scope_check(prefix):
        checks.append((prefix, "scope"))
        return scope

    async def post_stream():
        posted.append(True)
        return None, False, []

    async def collect():
        return [
            json.loads(event)
            async for event in stream_answer(
                deltas=deltas_from_message(message) if pieces is None else _deltas(pieces),
                rag_type="CHAT_RAG",
                post_stream=post_stream,
                output_guardrail_type=guardrail_type,
                chunk_interval_chars=interval,
                output_check=output_check,
                scope_check=scope_check,
                scope_gate_prefix_chars=prefix_chars,
                scope_gate_redirect_message="Solo temi del dominio.",
                output_guardrail_response=output_guardrail_response,
            )
        ]

    return asyncio.run(collect()), checks, posted


def _types(events):
    return [event["type"] for event in events]


def _text(events):
    return "".join(event["chunk"] for event in events if event["type"] == "CHUNK")


# --------------------------------------------------------------------------- #
# No guardrail                                                                 #
# --------------------------------------------------------------------------- #
def test_without_output_guardrail_nothing_is_checked():
    events, checks, posted = _stream(guardrail_type=None, outcome="HATE")

    assert _text(events) == MESSAGE
    assert _types(events)[-1] == "END"
    assert checks == []
    assert posted == [True]


# --------------------------------------------------------------------------- #
# Type 1                                                                       #
# --------------------------------------------------------------------------- #
def test_type_1_checks_the_answer_so_far_before_sending_it():
    events, checks, posted = _stream(guardrail_type=1)

    assert _text(events) == MESSAGE
    assert checks == [(MESSAGE[: CHUNK_SIZE * 3], "chunk_interval"), (MESSAGE, "final_tail")]
    assert _types(events)[-1] == "END"
    assert posted == [True]


def test_type_1_blocked_answer_sends_no_text():
    events, _, posted = _stream(guardrail_type=1, outcome="HATE")

    assert _types(events) == ["STATUS", "START", "CANCEL"]
    assert events[-1]["chunk"] == OUTPUT_GUARDRAIL_CANCEL_MESSAGE
    assert posted == []


@pytest.mark.parametrize("guardrail_type", [1, 2])
def test_a_blocked_answer_gets_the_response_of_its_category(guardrail_type):
    categories = []

    def response(category):
        categories.append(category)
        return f"Bloccata per {category}."

    events, _, posted = _stream(
        guardrail_type=guardrail_type,
        outcome="HATE",
        output_guardrail_response=response,
    )

    assert events[-1] == {"chunk": "Bloccata per HATE.", "type": "CANCEL"}
    assert categories == ["HATE"]
    assert posted == []


@pytest.mark.parametrize("unknown", [0, 0.0, 7])
def test_an_unknown_type_is_checked_as_type_1(unknown):
    """A jsonConfig with ``output_guardrail_type`` 0 (a float, from the jsonConfig) must not send
    the text before checking it, as type 2 would."""
    events, _, _ = _stream(guardrail_type=unknown, outcome="HATE")

    assert "CHUNK" not in _types(events)
    assert _types(events)[-1] == "CANCEL"


# --------------------------------------------------------------------------- #
# Type 2                                                                       #
# --------------------------------------------------------------------------- #
def test_type_2_checks_windows_of_text():
    events, checks, _ = _stream(guardrail_type=2)

    assert _text(events) == MESSAGE
    assert checks == [
        (MESSAGE[: CHUNK_SIZE * 3], "chunk_interval"),
        (MESSAGE[CHUNK_SIZE * 3 :], "final_tail"),
    ]


def test_type_2_sends_the_text_before_the_check_that_blocks_it():
    events, _, posted = _stream(guardrail_type=2, outcome="HATE")

    # the third piece of CHUNK_SIZE closes the window, and is checked before it leaves
    assert _types(events).count("CHUNK") == 2
    assert _types(events)[-1] == "CANCEL"
    assert posted == []


# --------------------------------------------------------------------------- #
# Characters, not chunks                                                       #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("guardrail_type", "expected_checks"),
    [(1, CHECKS_SO_FAR), (2, CHECKS_OF_WINDOWS)],
)
@pytest.mark.parametrize("piece_size", [1, 4, 37, 40, 350])
def test_checks_follow_the_characters_not_the_chunks(guardrail_type, expected_checks, piece_size):
    pieces = [ANSWER[i : i + piece_size] for i in range(0, len(ANSWER), piece_size)]

    events, checks, posted = _stream(guardrail_type=guardrail_type, pieces=pieces, interval=INTERVAL)

    assert checks == expected_checks
    assert _text(events) == ANSWER
    assert _types(events)[-1] == "END"
    assert posted == [True]


def test_type_1_chunk_crossing_a_window_is_sent_up_to_the_check():
    events, checks, _ = _stream(guardrail_type=1, pieces=["abc", "def"], interval=4, outcome="HATE")

    assert checks == [("abcd", "chunk_interval")]
    assert "CHUNK" not in _types(events)

    events, checks, _ = _stream(guardrail_type=1, pieces=["abc", "def"], interval=4)

    assert [e["chunk"] for e in events if e["type"] == "CHUNK"] == ["abc", "d", "ef"]
    assert checks == [("abcd", "chunk_interval"), ("abcdef", "final_tail")]


def test_type_2_chunk_crossing_a_window_is_checked_at_the_window_end():
    events, checks, _ = _stream(guardrail_type=2, pieces=["abc", "def"], interval=4)

    assert [e["chunk"] for e in events if e["type"] == "CHUNK"] == ["abc", "d", "ef"]
    assert checks == [("abcd", "chunk_interval"), ("ef", "final_tail")]


# --------------------------------------------------------------------------- #
# Type 3: the scope gate                                                       #
# --------------------------------------------------------------------------- #
def test_scope_gate_checks_the_prefix_once_then_lets_the_answer_flow():
    events, checks, posted = _stream(guardrail_type=3, prefix_chars=CHUNK_SIZE * 2)

    assert checks == [(MESSAGE[: CHUNK_SIZE * 2], "scope")]
    assert _text(events) == MESSAGE
    assert posted == [True]


def test_float_type_3_is_the_scope_gate():
    _, checks, _ = _stream(guardrail_type=3.0, prefix_chars=CHUNK_SIZE * 2)

    assert checks[0][1] == "scope"


def test_off_scope_prefix_is_replaced_by_the_redirect_message():
    events, _, posted = _stream(guardrail_type=3, scope="OFF_SCOPE", prefix_chars=CHUNK_SIZE * 2)

    assert _types(events) == ["STATUS", "START", "CANCEL"]
    assert events[-1]["chunk"] == "Solo temi del dominio."
    assert posted == []


def test_answer_shorter_than_the_prefix_is_checked_whole():
    events, checks, _ = _stream(guardrail_type=3, message="Breve.", prefix_chars=250)

    assert checks == [("Breve.", "scope")]
    assert _text(events) == "Breve."


def test_short_off_scope_answer_is_cancelled():
    events, _, _ = _stream(guardrail_type=3, scope="OFF_SCOPE", message="Breve.")

    assert _types(events)[-1] == "CANCEL"
    assert "CHUNK" not in _types(events)
