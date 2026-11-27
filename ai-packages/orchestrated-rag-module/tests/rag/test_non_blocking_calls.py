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

"""The synchronous calls of a turn do not stop the event loop (#2773).

The module serves every request on one event loop. A synchronous call made
inside a coroutine (gRPC, OpenSearch, the SDK of a guardrail provider) holds
the loop until it returns, and every other request of the process waits: the
streaming of the other users stops, ``/health`` included. Each call runs in a
thread instead, and here each is replaced by a slow fake while another
coroutine on the same loop counts how often it gets to run.
"""

import asyncio
import json
import sys
import threading
import time
import types
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from pydantic_ai.models.test import TestModel

import app.server as server
from app.models import models
from app.rag.agentic import entrypoint, guardrails, intent, orchestrator, retrieval
from app.rag.agentic.contracts import OrchestratorOutput
from app.rag.agentic.deps import AgenticDeps
from app.rag.agentic.persistence import FrontendConversationStore

SLOW_SECONDS = 0.5
TICK_SECONDS = 0.01
#: A free loop ticks about SLOW_SECONDS / TICK_SECONDS times during the slow call; a blocked one
#: once or twice, before and after it.
MIN_TICKS = 10

IMAGE = models.Media(data="aVZCT1J3MEtHZ28=", contentType="image/png")


def slow(result=None):
    """A synchronous call that takes SLOW_SECONDS, as OpenSearch or a gRPC service under load."""

    def call(*args, **kwargs):
        time.sleep(SLOW_SECONDS)
        return result

    return call


def ticks_during(make_coroutine) -> int:
    """How many times another coroutine on the same loop runs while ``make_coroutine()`` runs."""

    async def scenario():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(TICK_SECONDS)
                ticks += 1

        task = asyncio.ensure_future(ticker())
        await asyncio.sleep(0)
        await make_coroutine()
        task.cancel()
        return ticks

    return asyncio.run(scenario())


def make_deps(**overrides) -> AgenticDeps:
    values = {
        "rag_configuration": {},
        "llm_configuration": {},
        "opensearch_host": "http://os",
        "grpc_host_datasource": "ds:9000",
        "grpc_host_embedding": "em:9000",
        "tenant_id": "t1",
        "orchestrator_model": TestModel(),
    }
    values.update(overrides)
    return AgenticDeps(**values)


@pytest.fixture
def answered(monkeypatch):
    """The orchestrator answers at once, in three pieces."""

    @asynccontextmanager
    async def fake_stream_orchestrator(*, question, deps, message_history):
        result = MagicMock()
        result.all_messages.return_value = []
        output = OrchestratorOutput(status="ok", message="uno due tre", used_document_ids=[])

        async def deltas():
            for piece in ("uno ", "due ", "tre"):
                await asyncio.sleep(TICK_SECONDS)
                yield piece

        async def finalize():
            return output, [], result

        yield SimpleNamespace(deltas=deltas, finalize=finalize)

    monkeypatch.setattr(orchestrator, "stream_orchestrator", fake_stream_orchestrator)


async def drain_turn(store, *, chat_sequence_number=1, chunks=None, deps=None, **turn):
    async for event in entrypoint.run_turn(
        rag_type="CHAT_RAG",
        search_text=turn.pop("search_text", "domanda"),
        deps=deps or make_deps(),
        store=store,
        chat_id="chat-1",
        user_id=None,
        chat_sequence_number=chat_sequence_number,
        **turn,
    ):
        if chunks is not None and json.loads(event)["type"] == "CHUNK":
            chunks.append(time.monotonic())


# --------------------------------------------------------------------------- #
# The scenario of the issue                                                    #
# --------------------------------------------------------------------------- #
def test_a_slow_turn_does_not_stop_the_streaming_of_the_others(answered):
    """Two turns on the same process, OpenSearch slow: while the first loads the history of its
    chat, the second goes on receiving the pieces of its answer."""
    loaded = []

    class SlowHistoryStore(FrontendConversationStore):
        def load_message_history(self, chat_id):
            time.sleep(SLOW_SECONDS)
            loaded.append(time.monotonic())
            return []

    second_chunks = []

    async def scenario():
        await asyncio.gather(
            drain_turn(SlowHistoryStore(), chat_sequence_number=2),
            drain_turn(FrontendConversationStore(), chunks=second_chunks),
        )

    asyncio.run(scenario())

    assert second_chunks
    assert max(second_chunks) < loaded[0], "the second turn waited for the history of the first"


def test_saving_the_turn_leaves_the_loop_free(answered):
    class SlowSaveStore(FrontendConversationStore):
        save_turn = staticmethod(slow())

    assert ticks_during(lambda: drain_turn(SlowSaveStore())) >= MIN_TICKS


# --------------------------------------------------------------------------- #
# Intent detection                                                             #
# --------------------------------------------------------------------------- #
def test_the_domains_of_the_tenant_are_read_off_the_loop(monkeypatch):
    monkeypatch.setattr(retrieval, "get_domains", slow([]))
    deps = make_deps(rag_configuration={"intent_domains": [{"name": "sinistri"}]})

    assert ticks_during(lambda: intent.detect_domains(query="q", deps=deps)) >= MIN_TICKS


def test_the_domain_documents_are_searched_off_the_loop(monkeypatch):
    monkeypatch.setattr(retrieval, "get_domains", lambda **_: ["sinistri"])
    monkeypatch.setattr(intent, "get_embedding_model_configuration", lambda **_: {})
    monkeypatch.setattr(
        retrieval, "retrieve_domain_documents", slow([{"domain": "sinistri", "score": 1.0}])
    )
    deps = make_deps(
        rag_configuration={"intent_domains": [{"name": "sinistri"}], "domain_threshold": 0.5}
    )

    assert ticks_during(lambda: intent.detect_domains(query="q", deps=deps)) >= MIN_TICKS


# --------------------------------------------------------------------------- #
# Guardrails                                                                   #
# --------------------------------------------------------------------------- #
@pytest.fixture
def slow_guardrail_documents(monkeypatch):
    monkeypatch.setattr(guardrails, "get_embedding_model_configuration", lambda **_: {})
    monkeypatch.setattr(retrieval, "retrieve_guardrail_documents", slow([]))


def test_the_input_guardrail_searches_its_documents_off_the_loop(slow_guardrail_documents):
    configuration = {"input_guardrail": {"enable_input_guardrail": True}}

    def check():
        return guardrails.input_guardrail(
            query="q", guardrails_configuration=configuration, model=None, deps=make_deps()
        )

    assert ticks_during(check) >= MIN_TICKS


def test_the_output_guardrail_searches_its_documents_off_the_loop(slow_guardrail_documents):
    configuration = {"output_guardrail": {"output_guardrail_threshold": 0.5}}

    def check():
        return guardrails.output_guardrail(
            answer="a",
            guardrails_configuration=configuration,
            model=None,
            deps=make_deps(),
            stage="final_tail",
        )

    assert ticks_during(check) >= MIN_TICKS


@pytest.fixture
def slow_providers(monkeypatch):
    """OpenAI Moderation and the Model Armor service answer in SLOW_SECONDS. Returns the threads
    the Model Armor credentials are saved and its client built in."""
    monkeypatch.setattr(guardrails, "check_openai_moderation", slow(guardrails.SAFE))
    threads = {}
    module = types.ModuleType("google.cloud.modelarmor_v1")
    module.FilterMatchState = types.SimpleNamespace(MATCH_FOUND="MATCH")
    module.DataItem = lambda **kwargs: kwargs
    module.SanitizeUserPromptRequest = lambda **kwargs: kwargs
    module.SanitizeModelResponseRequest = lambda **kwargs: kwargs
    verdict = types.SimpleNamespace(
        sanitization_result=types.SimpleNamespace(filter_match_state="NO_MATCH")
    )
    client = MagicMock()
    client.sanitize_user_prompt.side_effect = slow(verdict)
    client.sanitize_model_response.side_effect = slow(verdict)

    def build_client(**_):
        threads["client"] = threading.current_thread()
        return client

    module.ModelArmorClient = build_client
    cloud = types.ModuleType("google.cloud")
    cloud.modelarmor_v1 = module
    monkeypatch.setitem(sys.modules, "google.cloud", cloud)
    monkeypatch.setitem(sys.modules, "google.cloud.modelarmor_v1", module)
    monkeypatch.setattr(
        sys.modules["app.utils.llm"],
        "save_google_application_credentials",
        lambda credentials: threads.setdefault("credentials", threading.current_thread()),
    )
    return threads


ARMOR = {"google_credentials": {"client_id": "cid"}, "region": "eu"}


@pytest.mark.parametrize("provider", ["google_model_armor", "openai_moderation"])
def test_the_input_providers_classify_off_the_loop(slow_providers, provider):
    def classify():
        return guardrails.classify_input(
            input_guardrail={
                "input_guardrail_provider": provider,
                "input_guardrail_google_model_armor": ARMOR,
            },
            categories=None,
            model=None,
            query="q",
        )

    assert ticks_during(classify) >= MIN_TICKS


@pytest.mark.parametrize("provider", ["google_model_armor_response", "openai_moderation"])
def test_the_output_providers_classify_off_the_loop(slow_providers, provider):
    def classify():
        return guardrails.classify_output(
            output_guardrail={
                "output_guardrail_provider": provider,
                "output_guardrail_google_model_armor": ARMOR,
            },
            categories=None,
            model=None,
            answer="a",
        )

    assert ticks_during(classify) >= MIN_TICKS


def test_the_model_armor_credentials_stay_on_the_loop(slow_providers):
    """The credentials file is shared by the whole process, and the client reads it when it is
    built: written and read on the loop, no other request can put its own in between."""
    asyncio.run(guardrails.check_model_armor(ARMOR, "q"))

    assert slow_providers["credentials"] is threading.main_thread()
    assert slow_providers["client"] is threading.main_thread()


# --------------------------------------------------------------------------- #
# The search with an image alone                                               #
# --------------------------------------------------------------------------- #
def test_the_search_with_an_image_alone_runs_off_the_loop():
    deps = make_deps(media=IMAGE, retrieve_fn=slow([]))

    def turn():
        return drain_turn(FrontendConversationStore(), deps=deps, search_text="")

    assert ticks_during(turn) >= MIN_TICKS


# --------------------------------------------------------------------------- #
# The configuration of the tenant                                              #
# --------------------------------------------------------------------------- #
def test_the_uploaded_documents_configuration_is_read_off_the_loop(monkeypatch):
    async def fake_run_turn(**_):
        yield json.dumps({"chunk": "", "type": "END"})

    monkeypatch.setattr(entrypoint, "build_model", lambda configuration: TestModel())
    monkeypatch.setattr(entrypoint, "run_turn", fake_run_turn)
    monkeypatch.setattr(entrypoint, "get_embedding_model_configuration", slow({}))

    async def request():
        async for _ in entrypoint.get_agentic_rag(
            "CHAT_RAG", None, [], None, None, None, None, {}, None, None, None, "q",
            "chat-1", "user-1", "t1", True, None, None, 1, {}, {}, {},
            "http://os", "em:9000", "ds:9000",
        ):  # fmt: skip
            pass

    assert ticks_during(request) >= MIN_TICKS


RAG_ENDPOINTS = [
    ("/api/rag/generate", {"searchQuery": [], "searchText": "domanda"}),
    ("/api/rag/chat", {"searchText": "domanda", "timestamp": "1", "chatSequenceNumber": 1}),
    ("/api/rag/chat-tool", {"searchText": "domanda", "timestamp": "1", "chatSequenceNumber": 1}),
]


@pytest.mark.parametrize("path, body", RAG_ENDPOINTS, ids=["generate", "chat", "chat-tool"])
def test_health_answers_while_the_configuration_is_slow(monkeypatch, path, body):
    """``/health`` answers while a RAG request waits for the configuration of its tenant."""
    configuration_started = []

    def slow_configuration(**_):
        configuration_started.append(time.monotonic())
        time.sleep(SLOW_SECONDS)
        return {"rag_configuration": {}, "llm_configuration": {}}

    monkeypatch.setattr(server, "get_configurations", slow_configuration)
    monkeypatch.setattr(
        server,
        "get_agentic_rag",
        lambda *args, **kwargs: iter([json.dumps({"chunk": "", "type": "END"})]),
    )
    health = {}

    async def scenario():
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            rag = asyncio.ensure_future(
                client.post(path, json=body, headers={"x-tenant-id": "t1"})
            )
            while not configuration_started:
                await asyncio.sleep(0.001)
            response = await client.get("/health")
            health["answered"] = time.monotonic()
            health["status"] = response.status_code
            assert (await rag).status_code == 200

    asyncio.run(scenario())

    assert health["status"] == 200
    seconds = health["answered"] - configuration_started[0]
    assert seconds < SLOW_SECONDS / 2, "/health waited for the configuration"
