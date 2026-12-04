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
"""A question with an image on a bucket that does not search with KNN.

The core searches an image only on a KNN token, and refuses it on any other. The turn checks
the bucket before the orchestrator: the Discovery does not see the image and may end the turn
without any search, so the refusal of the core cannot be what tells the user. The user gets a
message they can understand in the ``message`` field of the ERROR event.
"""

import asyncio
import json
from unittest.mock import MagicMock, patch

import grpc
import pytest
from fastapi import HTTPException
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.models import models
from app.rag.agentic import entrypoint, guardrails, intent, retrieval

IMAGE = models.Media(data="aVZCT1J3MEtHZ28=", contentType="image/png")
IMAGE_REFUSED = {
    "chunk": entrypoint.UNEXPECTED_ERROR_MESSAGE,
    "type": "ERROR",
    "message": retrieval.MEDIA_NEEDS_VECTOR_SEARCH_MESSAGE,
}


class _RpcError(grpc.RpcError):
    """gRPC error with the code and details the datasource would send back."""

    def __init__(self, code, details):
        self._code = code
        self._details = details

    def code(self):
        return self._code

    def details(self):
        return self._details


def _refused_by_the_datasource(details):
    """Patch the searcher stub so that every QueryParser call is refused with ``details``."""
    stub = patch("app.external_services.grpc.grpc_client.searcher_pb2_grpc.SearcherStub")
    channel = patch("app.external_services.grpc.grpc_client.grpc.insecure_channel")
    return stub, channel, _RpcError(grpc.StatusCode.INVALID_ARGUMENT, details)


def _answer(messages, info: AgentInfo) -> ModelResponse:
    """A model that answers without any search, as the Discovery can do with an image."""
    return ModelResponse(parts=[TextPart("Non ci sono informazioni sulla foto.")])


async def _stream_answer(messages, info: AgentInfo):
    yield "Non ci sono informazioni sulla foto."


def _turn(monkeypatch, *, search_text, retrieve_type, rag_configuration=None):
    """The events of a whole turn with an image, and the QueryParser calls it made."""
    model_calls = []

    def answer(messages, info):
        model_calls.append(info)
        return _answer(messages, info)

    async def stream_answer(messages, info):
        model_calls.append(info)
        async for chunk in _stream_answer(messages, info):
            yield chunk

    async def safe(**_):
        return guardrails.SAFE

    async def no_domains(**_):
        return [], []

    monkeypatch.setattr(guardrails, "input_guardrail", safe)
    monkeypatch.setattr(intent, "detect_domains", no_domains)
    monkeypatch.setattr(
        entrypoint, "build_model", lambda _: FunctionModel(answer, stream_function=stream_answer)
    )
    monkeypatch.setattr(retrieval, "get_opensearch_client", lambda host: MagicMock())

    async def collect():
        return [
            json.loads(event)
            async for event in entrypoint.get_agentic_rag(
                rag_type="CHAT_RAG",
                search_query=None,
                datasource_ids=None,
                after_key=None,
                suggest_keyword=None,
                suggestion_category_id=None,
                jwt=None,
                extra=None,
                sort=None,
                sort_after_key=None,
                language=None,
                search_text=search_text,
                chat_id=None,
                user_id=None,
                tenant_id="t1",
                retrieve_from_uploaded_documents=False,
                chat_history=None,
                timestamp=None,
                chat_sequence_number=1,
                rag_configuration=rag_configuration or {},
                llm_configuration={"retrieve_type": retrieve_type, "context_window": 100_000},
                guardrails_configuration={},
                opensearch_host="http://os",
                grpc_host_embedding="em:9000",
                grpc_host_datasource="ds:9000",
                media=IMAGE,
            )
        ]

    stub, channel, error = _refused_by_the_datasource("not expected")
    with stub as mock_stub, channel:
        mock_stub.return_value.QueryParser.side_effect = error
        events = asyncio.run(collect())
    return events, mock_stub.return_value.QueryParser, model_calls


@pytest.mark.parametrize("retrieve_type", ["HYBRID", "TEXT"])
@pytest.mark.parametrize("search_text", ["", "cosa mostra questa foto?"], ids=["alone", "text"])
def test_the_user_understands_why_the_image_is_refused(monkeypatch, search_text, retrieve_type):
    events, query_parser, model_calls = _turn(
        monkeypatch, search_text=search_text, retrieve_type=retrieve_type
    )

    # the turn ends before the models and the core, whatever the Discovery would choose
    assert events == [IMAGE_REFUSED]
    assert not model_calls
    query_parser.assert_not_called()


def test_an_image_alone_is_refused_also_with_bypass_rag(monkeypatch):
    # an image alone is searched even when the orchestrator has no tools
    events, query_parser, _ = _turn(
        monkeypatch, search_text="", retrieve_type="HYBRID", rag_configuration={"bypass_rag": True}
    )

    assert events == [IMAGE_REFUSED]
    query_parser.assert_not_called()


def test_bypass_rag_answers_a_question_with_an_image(monkeypatch):
    # with bypass_rag a question with text is never searched, so the bucket does not matter
    events, query_parser, model_calls = _turn(
        monkeypatch,
        search_text="cosa mostra questa foto?",
        retrieve_type="HYBRID",
        rag_configuration={"bypass_rag": True},
    )

    assert IMAGE_REFUSED not in events
    assert model_calls
    query_parser.assert_not_called()


def test_a_knn_bucket_searches_the_image(monkeypatch):
    _, query_parser, _ = _turn(monkeypatch, search_text="", retrieve_type="KNN")

    token = query_parser.call_args.args[0].searchQuery[0]
    assert token.tokenType == "KNN"
    assert token.HasField("media")


def test_another_refusal_of_the_image_keeps_the_reason_of_the_core(monkeypatch):
    # only the refusal of an image on a token that is not KNN gets the message of the module:
    # an image the core refuses for itself, on a KNN token, keeps its reason
    details = "media.contentType must be image/*, got application/pdf"
    monkeypatch.setattr(retrieval, "get_opensearch_client", lambda host: MagicMock())
    stub, channel, error = _refused_by_the_datasource(details)

    with stub as mock_stub, channel, pytest.raises(HTTPException) as raised:
        mock_stub.return_value.QueryParser.side_effect = error
        retrieval.retrieve_documents(
            query="foto",
            search_text="foto",
            retrieve_type="KNN",
            tenant_id="t1",
            opensearch_host="http://os",
            grpc_host="ds:9000",
            context_window=100_000,
            range_values=[0, 5],
            media=IMAGE,
        )

    assert raised.value.status_code == 400
    assert raised.value.detail == details
