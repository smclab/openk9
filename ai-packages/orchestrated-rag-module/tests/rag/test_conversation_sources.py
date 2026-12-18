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
"""The source list of a conversation (#2777): a document keeps its number for the whole chat.

The list (number, document id, title, url) is saved with every turn and reloaded with the
history; a chat saved before the list existed rebuilds it from the search results in its history,
and an anonymous user's from the sources of the ``chatHistory`` the client sends. A follow-up
answered without a search cites the sources of the list, with their title and link (#2778).
The sources come only from the ``[n]`` markers: the client and the Verifier get the cited ones,
and the model never sees a document id (#2779).

The turns run in process: the real orchestrator and Discovery with a scripted model, a stub
retrieval and a fake OpenSearch for the saved chat.
"""

import asyncio
import json
import logging
import re

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from app.rag.agentic import entrypoint
from app.rag.agentic.deps import AgenticDeps
from app.rag.agentic.persistence import FrontendConversationStore
from tests.rag.test_chat_compatibility import FakeOpenSearch, _store

DOCUMENTS = {
    "manuale": {
        "document_id": "manuale",
        "title": "Manuale ferie",
        "url": "https://intranet/manuale-ferie",
        "content": "Le ferie sono 26 giorni l'anno.",
    },
    "contratto": {
        "document_id": "contratto",
        "title": "Contratto",
        "url": "https://intranet/contratto",
        "content": "Il preavviso di dimissioni e' di 30 giorni.",
    },
    "regolamento": {
        "document_id": "regolamento",
        "title": "Regolamento formazione",
        "url": "https://intranet/regolamento-formazione",
        "content": "La formazione obbligatoria e' di 40 ore.",
    },
}


def discovery_model() -> FunctionModel:
    """A Discovery that searches once and selects every candidate it is shown."""

    def model(messages, info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts[-1]
        if last.part_kind == "tool-return":
            selection = next(t for t in info.output_tools if "Selection" in t.name)
            chosen = [int(n) for n in re.findall(r"^Candidate \[(\d+)\]", last.content, re.M)]
            return ModelResponse(parts=[ToolCallPart(selection.name, {"candidates": chosen})])
        return ModelResponse(parts=[ToolCallPart("retriever", {"question": "domanda"})])

    return FunctionModel(model)


def orchestrator_model(
    message: str,
    *,
    search: bool = True,
    seen: list = None,
    verifier_prompts: list = None,
    used_sources: list = None,
) -> FunctionModel:
    """An orchestrator that calls ``discover`` once (unless ``search`` is off) and answers
    ``message``, with ``used_sources`` when given. ``seen`` collects the results of ``discover``
    the model is shown. The same model judges as Verifier, when it is on: it approves, and
    ``verifier_prompts`` collects what it was asked."""

    def decide(messages, info: AgentInfo):
        last = messages[-1].parts[-1]
        approve = next((t for t in info.output_tools if "VerificationOk" in t.name), None)
        if approve is not None:
            if verifier_prompts is not None:
                verifier_prompts.append(last.content)
            return approve.name, {"status": "ok"}
        if last.part_kind == "tool-return" and seen is not None:
            seen.append(last.content)
        # a correction of the Verifier answers with the documents already found
        correction = str(last.content).startswith("The verifier rejected")
        if search and last.part_kind != "tool-return" and not correction:
            return "discover", {"request": {"question": "domanda"}}
        answer = {"status": "ok", "message": message}
        if used_sources is not None:
            answer["used_sources"] = used_sources
        return info.output_tools[0].name, answer

    def function(messages, info):
        name, args = decide(messages, info)
        return ModelResponse(parts=[ToolCallPart(name, args)])

    async def stream_function(messages, info):
        name, args = decide(messages, info)
        yield {0: DeltaToolCall(name=name, json_args=json.dumps(args))}

    return FunctionModel(function, stream_function=stream_function)


def deps_for(
    found,
    message,
    *,
    search=True,
    seen=None,
    verifier_prompts=None,
    used_sources=None,
    **rag_configuration,
):
    """The deps of a turn whose search finds the documents ``found``."""
    return AgenticDeps(
        rag_configuration={"enable_intent_detection": False, **rag_configuration},
        llm_configuration={"retrieve_citations": True},
        opensearch_host="http://os",
        grpc_host_datasource="ds:9000",
        grpc_host_embedding="em:9000",
        tenant_id="t1",
        orchestrator_model=orchestrator_model(
            message,
            search=search,
            seen=seen,
            verifier_prompts=verifier_prompts,
            used_sources=used_sources,
        ),
        discovery_model=discovery_model(),
        retrieve_fn=lambda **_: [dict(DOCUMENTS[document_id]) for document_id in found],
    )


def run_turn(deps, store, sequence, *, user_id="user-1", chat_id="chat-1"):
    """The SSE events of a turn, parsed."""

    async def collect():
        return [
            json.loads(event)
            async for event in entrypoint.run_turn(
                rag_type="CHAT_RAG",
                search_text="domanda",
                deps=deps,
                store=store,
                chat_id=chat_id,
                user_id=user_id,
                chat_sequence_number=sequence,
            )
        ]

    return asyncio.run(collect())


def numbers(result: str) -> list:
    """The source numbers of a ``discover`` result, as the model reads them."""
    return [int(n) for n in re.findall(r"^Source \[(\d+)\]", result, re.M)]


def saved_values(client) -> dict:
    """The ``channel_values`` of the latest turn saved in the fake OpenSearch."""
    latest = max(client.documents, key=lambda document: int(document["metadata"]["step"]))
    return json.loads(latest["checkpoint"])["channel_values"]


def two_turn_chat(monkeypatch, second_message="Formazione di 40 ore [3]. Ferie di 26 giorni [1]."):
    """First turn cites the Manuale ferie as [1] and the Contratto as [2]; the second turn's
    Discovery delivers the Regolamento formazione."""
    client = FakeOpenSearch()
    store = _store(monkeypatch, client)
    run_turn(
        deps_for(["manuale", "contratto"], "Ferie di 26 giorni [1]. Preavviso di 30 giorni [2]."),
        store,
        1,
    )
    seen = []
    events = run_turn(deps_for(["regolamento"], second_message, seen=seen), store, 2)
    return client, events, seen


# --------------------------------------------------------------------------- #
# #2777: numbering per conversation                                            #
# --------------------------------------------------------------------------- #
def test_a_document_keeps_its_number_for_the_whole_conversation(monkeypatch):
    """Scenario: un documento tiene il suo numero per tutta la conversazione."""
    client, _, seen = two_turn_chat(monkeypatch)

    assert numbers(seen[0]) == [3]
    assert saved_values(client)["citation_ordinals"] == {"1": "manuale", "3": "regolamento"}


def test_the_source_list_is_saved_with_the_turn_and_reloaded(monkeypatch):
    client, _, _ = two_turn_chat(monkeypatch)

    assert saved_values(client)["sources"] == [
        {
            "ordinal": 1,
            "document_id": "manuale",
            "title": "Manuale ferie",
            "url": "https://intranet/manuale-ferie",
            "text": DOCUMENTS["manuale"]["content"],
        },
        {
            "ordinal": 2,
            "document_id": "contratto",
            "title": "Contratto",
            "url": "https://intranet/contratto",
            "text": DOCUMENTS["contratto"]["content"],
        },
        {
            "ordinal": 3,
            "document_id": "regolamento",
            "title": "Regolamento formazione",
            "url": "https://intranet/regolamento-formazione",
            "text": DOCUMENTS["regolamento"]["content"],
        },
    ]


def test_a_document_found_again_keeps_its_old_number(monkeypatch):
    client = FakeOpenSearch()
    store = _store(monkeypatch, client)
    run_turn(deps_for(["manuale", "contratto"], "Ferie [1]. Preavviso [2]."), store, 1)
    seen = []
    run_turn(deps_for(["contratto"], "Preavviso [2].", seen=seen), store, 2)

    assert numbers(seen[0]) == [2]
    assert saved_values(client)["citation_ordinals"] == {"2": "contratto"}


def _old_discover_return(*documents):
    """A ``discover`` result as the turns saved it before the list: numbers from 1 per turn."""
    return {
        "status": "ok",
        "documents": [
            {"source": n, "document_id": d, "content": "...", "title": DOCUMENTS[d]["title"]}
            for n, d in enumerate(documents, 1)
        ],
    }


def _old_turn(call_id, discover_return, answer):
    return [
        {"parts": [{"part_kind": "user-prompt", "content": "domanda"}], "kind": "request"},
        {
            "parts": [
                {
                    "part_kind": "tool-call",
                    "tool_name": "discover",
                    "args": {"request": {"question": "domanda"}},
                    "tool_call_id": call_id,
                }
            ],
            "kind": "response",
        },
        {
            "parts": [
                {
                    "part_kind": "tool-return",
                    "tool_name": "discover",
                    "content": discover_return,
                    "tool_call_id": call_id,
                }
            ],
            "kind": "request",
        },
        {
            "parts": [
                {
                    "part_kind": "tool-call",
                    "tool_name": "final_result",
                    "args": {"status": "ok", "message": answer},
                    "tool_call_id": f"{call_id}-out",
                }
            ],
            "kind": "response",
        },
        {
            "parts": [
                {
                    "part_kind": "tool-return",
                    "tool_name": "final_result",
                    "content": "Final result processed.",
                    "tool_call_id": f"{call_id}-out",
                }
            ],
            "kind": "request",
        },
    ]


def test_a_chat_saved_without_the_list_rebuilds_it_from_its_history(monkeypatch):
    """Two old turns, each numbered from 1: the rebuilt list numbers every document by its
    first delivery, so the first turn keeps its numbers. The url comes from the documents the
    latest turn cited, the only place an old chat keeps it."""
    client = FakeOpenSearch()
    store = _store(monkeypatch, client)
    messages = _old_turn(
        "c1", _old_discover_return("manuale", "contratto"), "Ferie [1]. Preavviso [2]."
    ) + _old_turn("c2", _old_discover_return("contratto", "regolamento"), "Formazione [2].")
    client.documents.append(
        {
            "thread_id": "chat-1",
            "checkpoint_id": "old",
            "checkpoint": json.dumps(
                {
                    "ts": "2026-10-01T00:00:00+00:00",
                    "channel_values": {
                        "chat_sequence_number": 2,
                        "messages": messages,
                        "context": [
                            {
                                "kwargs": {
                                    "metadata": {
                                        "document_id": "regolamento",
                                        "url": DOCUMENTS["regolamento"]["url"],
                                    }
                                }
                            }
                        ],
                    },
                }
            ),
            "metadata": {"step": "2"},
        }
    )

    assert store.load_sources("chat-1") == [
        {
            "ordinal": 1,
            "document_id": "manuale",
            "title": "Manuale ferie",
            "url": None,
            "text": "...",
        },
        {"ordinal": 2, "document_id": "contratto", "title": "Contratto", "url": None, "text": "..."},
        {
            "ordinal": 3,
            "document_id": "regolamento",
            "title": "Regolamento formazione",
            "url": DOCUMENTS["regolamento"]["url"],
            "text": "...",
        },
    ]

    seen = []
    run_turn(deps_for(["manuale"], "Ferie [1].", seen=seen), store, 3)

    assert numbers(seen[0]) == [1]
    assert [s["ordinal"] for s in saved_values(client)["sources"]] == [1, 2, 3]


def _anonymous_history(*sources):
    return [{"question": "domanda", "answer": "Ferie [1]. Preavviso [2].", "sources": list(sources)}]


def test_an_anonymous_history_with_document_ids_keeps_the_numbers():
    store = FrontendConversationStore(
        _anonymous_history(
            {"ordinal": 1, "document_id": "manuale", "title": "Manuale ferie", "url": "u1"},
            {"ordinal": 2, "document_id": "contratto", "title": "Contratto", "url": "u2"},
        )
    )
    seen = []

    events = run_turn(
        deps_for(["contratto", "regolamento"], "Preavviso [2]. Formazione [3].", seen=seen),
        store,
        2,
        user_id=None,
        chat_id=None,
    )

    assert re.findall(r"^Source .*$", seen[0], re.M) == [
        "Source [2] — Contratto",
        "Source [3] — Regolamento formazione",
    ]
    assert [e["chunk"].get("ordinal") for e in events if e["type"] == "DOCUMENT"] == [2, 3]


def test_an_anonymous_history_without_document_ids_keeps_the_numbers_taken():
    """The client does not send the document id yet: the module cannot tell an old source found
    again, which takes a new number, but never gives a new document a number already taken."""
    store = FrontendConversationStore(
        _anonymous_history(
            {"ordinal": 1, "title": "Manuale ferie", "url": "u1", "citations": []},
            {"ordinal": 2, "title": "Contratto", "url": "u2", "citations": []},
        )
    )
    seen = []

    run_turn(
        deps_for(["regolamento"], "Formazione [3].", seen=seen),
        store,
        2,
        user_id=None,
        chat_id=None,
    )

    assert numbers(seen[0]) == [3]


# --------------------------------------------------------------------------- #
# #2778: complete sources in follow-ups without a search                      #
# --------------------------------------------------------------------------- #
def documents(events):
    """The DOCUMENT chunks of a turn, without the fields these tests do not look at."""
    return [
        {key: e["chunk"].get(key) for key in ("ordinal", "title", "url")}
        for e in events
        if e["type"] == "DOCUMENT"
    ]


MANUALE_REF = {"ordinal": 1, "title": "Manuale ferie", "url": "https://intranet/manuale-ferie"}


def test_a_summary_brings_its_sources_with_title_and_link(monkeypatch, caplog):
    """Scenario: un riepilogo porta le fonti con titolo e link."""
    client = FakeOpenSearch()
    store = _store(monkeypatch, client)
    run_turn(deps_for(["manuale"], "Le ferie sono 26 giorni [1]."), store, 1)

    with caplog.at_level(logging.WARNING, logger="app"):
        events = run_turn(deps_for([], "In breve: 26 giorni [1].", search=False), store, 2)

    assert documents(events) == [MANUALE_REF]
    assert "point to no source" not in caplog.text
    assert saved_values(client)["context"][0]["kwargs"]["metadata"]["url"] == MANUALE_REF["url"]


def test_an_anonymous_follow_up_brings_the_sources_of_its_history():
    store = FrontendConversationStore(
        _anonymous_history(
            {"ordinal": 1, "document_id": "manuale", "title": "Manuale ferie", "url": "u1"},
        )
    )

    events = run_turn(
        deps_for([], "In breve: 26 giorni [1].", search=False), store, 2, user_id=None, chat_id=None
    )

    assert documents(events) == [{"ordinal": 1, "title": "Manuale ferie", "url": "u1"}]


def test_an_anonymous_follow_up_without_document_ids_still_brings_title_and_link(caplog):
    store = FrontendConversationStore(
        _anonymous_history({"ordinal": 1, "title": "Manuale ferie", "url": "u1", "citations": []})
    )

    with caplog.at_level(logging.WARNING, logger="app"):
        events = run_turn(
            deps_for([], "In breve: 26 giorni [1].", search=False),
            store,
            2,
            user_id=None,
            chat_id=None,
        )

    assert documents(events) == [{"ordinal": 1, "title": "Manuale ferie", "url": "u1"}]
    assert "point to no source" not in caplog.text


def test_a_marker_out_of_the_list_still_points_to_no_source(monkeypatch, caplog):
    client = FakeOpenSearch()
    store = _store(monkeypatch, client)
    run_turn(deps_for(["manuale"], "Le ferie sono 26 giorni [1]."), store, 1)

    with caplog.at_level(logging.WARNING, logger="app"):
        events = run_turn(deps_for([], "Ferie [1]. Inventato [4].", search=False), store, 2)

    assert documents(events) == [MANUALE_REF]
    assert "markers [4] point to no source" in caplog.text


# --------------------------------------------------------------------------- #
# #2779: the sources in one place, the markers                                #
# --------------------------------------------------------------------------- #
THREE_SOURCES = ["manuale", "contratto", "regolamento"]


def sources_event(events):
    return [e["chunk"] for e in events if e["type"] == "SOURCES"]


def test_the_sources_shown_are_the_cited_ones(monkeypatch):
    """Scenario: le fonti mostrate sono quelle citate."""
    store = _store(monkeypatch, FakeOpenSearch())

    events = run_turn(deps_for(THREE_SOURCES, "Le ferie sono 26 giorni [1]."), store, 1)

    assert sources_event(events) == [
        [
            {
                "ordinal": 1,
                "document_id": "manuale",
                "title": "Manuale ferie",
                "url": "https://intranet/manuale-ferie",
            }
        ]
    ]
    assert documents(events) == [MANUALE_REF]


def test_with_the_verifier_the_sources_shown_are_the_cited_ones(monkeypatch):
    store = _store(monkeypatch, FakeOpenSearch())

    events = run_turn(
        deps_for(THREE_SOURCES, "Le ferie sono 26 giorni [1].", enable_verifier=True), store, 1
    )

    assert [[s["ordinal"] for s in chunk] for chunk in sources_event(events)] == [[1]]
    assert documents(events) == [MANUALE_REF]


def test_the_verifier_checks_the_sources_the_user_sees(monkeypatch):
    """Scenario: il Verifier controlla le stesse fonti che vede l'utente."""
    store = _store(monkeypatch, FakeOpenSearch())
    prompts = []

    run_turn(
        deps_for(
            THREE_SOURCES,
            "Le ferie sono 26 giorni [1].",
            verifier_prompts=prompts,
            enable_verifier=True,
        ),
        store,
        1,
    )

    assert "Cited sources: [1]\n" in prompts[0]
    assert "[source 1] Manuale ferie" in prompts[0]
    assert not any(document_id in prompts[0] for document_id in THREE_SOURCES)


def test_an_answer_without_markers_has_no_sources(monkeypatch):
    client = FakeOpenSearch()
    store = _store(monkeypatch, client)

    events = run_turn(deps_for(THREE_SOURCES, "Le ferie sono 26 giorni."), store, 1)

    assert sources_event(events) == []
    assert documents(events) == []
    assert saved_values(client)["context"] == []


def test_the_fallback_to_used_sources_is_logged_once_per_turn(monkeypatch, caplog):
    """The Verifier reads the cited numbers too: the fallback line comes once, not per reader."""
    store = _store(monkeypatch, FakeOpenSearch())
    deps = deps_for(
        THREE_SOURCES, "Le ferie sono 26 giorni.", used_sources=[1], enable_verifier=True
    )

    with caplog.at_level(logging.INFO, logger="app.rag.agentic.citations"):
        events = run_turn(deps, store, 1)

    assert [[s["ordinal"] for s in chunk] for chunk in sources_event(events)] == [[1]]
    assert caplog.text.count("no marker in the answer: sources from used_sources") == 1


def test_the_model_sees_source_numbers_not_document_ids(monkeypatch):
    store = _store(monkeypatch, FakeOpenSearch())
    seen = []

    run_turn(deps_for(THREE_SOURCES, "Ferie [1].", seen=seen), store, 1)

    assert numbers(seen[0]) == [1, 2, 3]
    assert not any(document_id in seen[0] for document_id in THREE_SOURCES)


def test_used_document_ids_left_the_output_and_the_prompt():
    from app.rag.agentic import orchestrator
    from app.rag.agentic.contracts import OrchestratorOutput

    prompts = [
        orchestrator._build_system_prompt(bypass_rag=False, prompt_no_rag=None),
        orchestrator._build_system_prompt(
            bypass_rag=False, prompt_no_rag=None, parallel_discovery=True
        ),
        orchestrator._build_system_prompt(bypass_rag=True, prompt_no_rag=None),
    ]

    assert "used_document_ids" not in OrchestratorOutput.model_json_schema()["properties"]
    assert not any("used_document_ids" in prompt for prompt in prompts)


# --------------------------------------------------------------------------- #
# #2783: a Verifier without memory                                             #
# --------------------------------------------------------------------------- #
def saved_messages_text(client) -> str:
    return json.dumps(saved_values(client)["messages"])


def test_an_error_of_an_earlier_turn_does_not_pass_by_repetition(monkeypatch):
    """Scenario: un errore di un turno prima non passa per ripetizione."""
    from app.rag.agentic import verifier

    store = _store(monkeypatch, FakeOpenSearch())
    run_turn(deps_for(["manuale"], "Le ferie sono 28 giorni [1]."), store, 1)
    prompts = []

    run_turn(
        deps_for(
            [],
            "Ti confermo 28 giorni [1].",
            search=False,
            verifier_prompts=prompts,
            enable_verifier=True,
        ),
        store,
        2,
    )

    assert f"[source 1] Manuale ferie\n{DOCUMENTS['manuale']['content']}" in prompts[0]
    assert "not in source [1]: 28" in prompts[0]
    assert "Le ferie sono 28 giorni [1]." not in prompts[0]
    assert "repeats what an earlier answer" not in verifier.VERIFIER_SYSTEM_PROMPT


def test_the_cost_of_the_verifier_does_not_grow_with_the_conversation(monkeypatch):
    """Scenario: il costo del Verifier non cresce con la conversazione."""
    store = _store(monkeypatch, FakeOpenSearch())
    prompts = []
    for turn in range(1, 11):
        prompts.clear()
        run_turn(
            deps_for(
                ["manuale"],
                f"Risposta del turno {turn}: ferie di 26 giorni [1].",
                verifier_prompts=prompts,
                enable_verifier=True,
            ),
            store,
            turn,
        )

    assert "Risposta del turno 10" in prompts[0]
    assert not any(f"Risposta del turno {turn}:" in prompts[0] for turn in range(1, 10))
    assert "Conversation so far" not in prompts[0]


def test_the_delivered_text_is_saved_with_the_source_list(monkeypatch):
    client = FakeOpenSearch()
    store = _store(monkeypatch, client)

    run_turn(deps_for(["manuale"], "Ferie [1]."), store, 1)

    assert saved_values(client)["sources"][0]["text"] == DOCUMENTS["manuale"]["content"]


def test_the_history_keeps_the_verdict_of_the_verifier(monkeypatch):
    client = FakeOpenSearch()
    store = _store(monkeypatch, client)

    run_turn(deps_for(["manuale"], "Ferie di 26 giorni [1].", enable_verifier=True), store, 1)

    assert "Ferie di 26 giorni [1]." in saved_messages_text(client)
    assert "Verifier: approved" in saved_messages_text(client)


def test_the_history_keeps_a_rejection_with_its_reason(monkeypatch):
    from app.rag.agentic import orchestrator
    from app.rag.agentic.contracts import VerificationFailed

    async def rejects(**_):
        return VerificationFailed(reason="28 is not in source 1")

    monkeypatch.setattr(orchestrator.verifier, "verify", rejects)
    client = FakeOpenSearch()
    store = _store(monkeypatch, client)

    run_turn(deps_for(["manuale"], "Ferie di 28 giorni [1].", enable_verifier=True), store, 1)

    assert "Verifier: rejected: 28 is not in source 1" in saved_messages_text(client)


def test_without_the_verifier_the_history_has_no_verdict(monkeypatch):
    client = FakeOpenSearch()
    store = _store(monkeypatch, client)

    run_turn(deps_for(["manuale"], "Ferie [1]."), store, 1)

    assert "Verifier:" not in saved_messages_text(client)


# --------------------------------------------------------------------------- #
# #2791: a compressed history                                                  #
# --------------------------------------------------------------------------- #
def recording(model: FunctionModel, history: list) -> FunctionModel:
    """``model``, recording the messages of every request it gets."""

    def function(messages, info):
        history.append(messages)
        return model.function(messages, info)

    async def stream_function(messages, info):
        history.append(messages)
        async for delta in model.stream_function(messages, info):
            yield delta

    return FunctionModel(function, stream_function=stream_function)


def past_tool_returns(messages) -> list:
    """The results of the tools in a history, before the request of the current turn."""
    return [
        part.content
        for message in messages
        for part in message.parts
        if part.part_kind == "tool-return" and part.tool_name == "discover"
    ]


def test_a_follow_up_does_not_read_again_the_documents_of_the_earlier_turns(monkeypatch):
    """Scenario: un seguito non rilegge i documenti dei turni prima."""
    store = _store(monkeypatch, FakeOpenSearch())
    for turn, found in enumerate(["manuale", "contratto", "regolamento", "manuale"], 1):
        run_turn(deps_for([found], f"Risposta {turn} [1]."), store, turn)
    requests = []
    deps = deps_for([], "Risposta 5 [1].", search=False)
    deps.orchestrator_model = recording(deps.orchestrator_model, requests)

    run_turn(deps, store, 5)

    history = json.dumps(past_tool_returns(requests[0]))
    assert len(past_tool_returns(requests[0])) == 4
    assert not any(document["content"] in history for document in DOCUMENTS.values())
    assert past_tool_returns(requests[0])[1].splitlines()[0] == "Source [2] — Contratto"
    assert "Risposta 1 [1]." in json.dumps([m.parts for m in requests[0]], default=str)


def test_the_citations_stay_consistent_with_a_compressed_history(monkeypatch):
    """Scenario: le citazioni restano coerenti."""
    store = _store(monkeypatch, FakeOpenSearch())
    run_turn(deps_for(["manuale"], "Le ferie sono 26 giorni [1]."), store, 1)

    events = run_turn(deps_for([], "In breve: 26 giorni [1].", search=False), store, 2)

    assert documents(events) == [MANUALE_REF]


def test_the_text_left_out_of_the_history_stays_in_the_source_list(monkeypatch):
    client = FakeOpenSearch()
    store = _store(monkeypatch, client)

    run_turn(deps_for(["manuale"], "Ferie [1]."), store, 1)

    assert DOCUMENTS["manuale"]["content"] not in saved_messages_text(client)
    assert saved_values(client)["sources"][0]["text"] == DOCUMENTS["manuale"]["content"]
    assert "call `discover` again" in saved_messages_text(client)


def test_the_results_of_a_chat_saved_before_are_compressed_too():
    """A chat saved before #2792 has the results as dictionaries: the next save compresses them
    the same way."""
    from app.rag.agentic import persistence

    compressed = persistence._compressed(_old_discover_return("manuale", "contratto"))

    assert compressed["documents"] == [
        {"source": 1, "title": "Manuale ferie"},
        {"source": 2, "title": "Contratto"},
    ]
    assert compressed["note"] == persistence.TEXT_LEFT_OUT
