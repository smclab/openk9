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

"""
Chat history in the documents of agentic-rag-module.

The module saves each turn in the same document shape as the checkpointer of
agentic-rag-module. Four endpoints of ``app/server.py`` (``get_user_chats``, ``get_chat``,
``rename_chat``, ``delete_chat``) and the retention scheduler
(``app/utils/chat_history.py::delete_documents``) read and write that shape directly: keeping it
leaves them unchanged, and a chat goes on from one module to the other.

The shape, as the code that reads it expects:

- index ``{tenant_id}-{user_id}``; ``thread_id`` is the ``chat_id``.
- ``checkpoint`` is a **JSON string** with ``ts`` and ``channel_values.{original_query,
  current_query, response, conversation_title, chat_sequence_number,
  retrieve_from_uploaded_documents, context, messages}``.
- ``context`` is a list of documents ``{"kwargs": {"metadata": {document_id, score, title,
  url, domain?}}}``: ``get_chat`` reads ``kwargs.metadata.*``.
- ``metadata.step`` (>0): ``get_chat`` and ``get_user_chats`` take the document with the highest
  step, per ``chat_sequence_number`` and per thread. ``get_user_chats`` aggregates on
  ``thread_id`` (keyword) and sorts with painless on ``metadata.step.keyword``, hence the
  explicit mapping below.
- ``checkpoint_id``: a unique id per document, which ``delete_documents`` needs to recognize
  the index.

``channel_values.messages`` holds the serialized PydanticAI history (round trip through
``ModelMessagesTypeAdapter``), or, in a chat started with agentic-rag-module, its messages. The
search results in it keep only number and title of their sources: :func:`serialize_messages`.

``channel_values.sources`` holds the source list of the conversation (``ordinal``,
``document_id``, ``title``, ``url``, ``text``), so that a document keeps its number in the next
turns, and the Verifier of a later turn reads the text delivered for a source it cites. A
chat saved before the list existed rebuilds it from the search results in its history:
:func:`sources_from_history`.

``tests/rag/test_chat_persistence.py`` runs the store against OpenSearch when
``OPENSEARCH_TEST_HOST`` is set.
"""

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from app.rag.agentic.contracts import DocumentRef

#: Explicit mapping: ``thread_id`` as keyword (aggregated as "thread_id"), ``metadata.step`` with
#: a ``.keyword`` subfield (used by the painless of get_user_chats), ``checkpoint`` as text (JSON
#: string).
CHECKPOINT_INDEX_MAPPING = {
    "mappings": {
        "properties": {
            "thread_id": {"type": "keyword"},
            "checkpoint_id": {"type": "keyword"},
            "checkpoint": {"type": "text"},
            "metadata": {
                "properties": {
                    "step": {
                        "type": "text",
                        "fields": {"keyword": {"type": "keyword"}},
                    }
                }
            },
        }
    }
}


#: Sort by numeric step, descending. ``metadata.step`` is text plus keyword, so sorting or
#: aggregating it as keyword is wrong: OpenSearch rejects the ``max`` aggregation and the sort is
#: lexicographic ("9" > "10"). The same painless script as the 4 endpoints of ``server.py``.
STEP_DESC_SORT = [
    {
        "_script": {
            "type": "number",
            "script": {
                "source": """
                if (doc['metadata.step.keyword'].size() > 0) {
                    return Long.parseLong(doc['metadata.step.keyword'].value);
                }
                return -1;
            """,
                "lang": "painless",
            },
            "order": "desc",
        }
    }
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _title_of(document: dict) -> Optional[str]:
    """``conversation_title`` from the ``_source`` of a checkpoint document."""
    checkpoint = json.loads(document.get("checkpoint", "{}"))
    return checkpoint.get("channel_values", {}).get("conversation_title")


def serialize_context(used_document_refs: list[DocumentRef]) -> list[dict]:
    """DocumentRef → the shape ``get_chat`` reads (``kwargs.metadata.*``)."""
    serialized = []
    for ref in used_document_refs:
        serialized.append(
            {
                "kwargs": {
                    "metadata": {
                        "document_id": ref.document_id,
                        "score": ref.score,
                        "title": ref.title,
                        "url": ref.url,
                        "domain": ref.domain,
                    }
                }
            }
        )
    return serialized


#: Tools whose results carry the text of the sources.
SEARCH_TOOLS = ("discover", "discover_many")

#: Prefix of the MCP tools (``mcp_tools.PREFIX``): their results are sources too.
MCP_PREFIX = "mcp_"

#: What a search result of the saved history says in place of the text of its sources.
TEXT_LEFT_OUT = (
    "The text of these sources is left out of the history: call `discover` again if you need it."
)

#: What the result of an MCP tool says in the saved history in place of its text.
TOOL_TEXT_LEFT_OUT = (
    "The text of this result is left out of the history: call the tool again if you need it."
)


#: The lines a search result keeps in the saved history: the heading of every source
#: («Source [n] — Title (domain)»), the sub-questions of a fan-out and its searches not run.
KEPT_LINES = re.compile(r"^(Source \[\d+\]|Sub-question: |Not searched:$|- |unanswerable: )")


def _compressed_tool(result):
    """An MCP tool result with only its heading («Source [n] — tool(…) (server)»), which the code
    composes: none of its lines, which come from the server, stays. A result that is not a source
    (data not available, an error of the tool) stays as it is."""
    if not isinstance(result, str) or not result.startswith("Source ["):
        return result
    return "\n".join([result.splitlines()[0], TOOL_TEXT_LEFT_OUT])


def _compressed(result):
    """A ``discover`` result with number and title of its sources, without their text; in a
    ``discover_many`` result, every sub-result. A result without documents stays as it is.

    The results are text (``DeliveredSource.render``): only the headings of the sources stay. A
    chat saved before has them as dictionaries, compressed the same way."""
    if isinstance(result, str):
        if not any(line.startswith("Source [") for line in result.splitlines()):
            return result
        kept = [line for line in result.splitlines() if KEPT_LINES.match(line)]
        return "\n".join([*kept, TEXT_LEFT_OUT])
    if not isinstance(result, dict):
        return result
    if "subtasks" in result:
        return {**result, "subtasks": [_compressed(sub) for sub in result["subtasks"]]}
    if not result.get("documents"):
        return result
    documents = [
        {key: document[key] for key in ("source", "title") if document.get(key) is not None}
        for document in result["documents"]
    ]
    return {**result, "documents": documents, "note": TEXT_LEFT_OUT}


def serialize_messages(message_history) -> list:
    """PydanticAI history → JSON-able (for ``channel_values.messages``).

    The instructions of the requests are left out: an agent sends only its own, never those of
    the past turns, so saved they would only repeat the prompt in every request of every turn.

    The search results keep only number and title of their sources, and so do the results of the
    MCP tools: a follow-up would read again the text of every document of every earlier turn, and
    the cost of the chat would grow with the square of the turns. The text stays in the source
    list of the conversation, saved apart.
    """
    from dataclasses import replace

    from pydantic_ai.messages import ModelRequest
    from pydantic_core import to_jsonable_python

    messages = [
        replace(m, instructions=None) if isinstance(m, ModelRequest) else m
        for m in message_history or []
    ]
    serialized = to_jsonable_python(messages)
    for message in serialized:
        for part in message.get("parts") or []:
            if part.get("part_kind") != "tool-return":
                continue
            name = part.get("tool_name") or ""
            if name in SEARCH_TOOLS:
                part["content"] = _compressed(part.get("content"))
            elif name.startswith(MCP_PREFIX):
                part["content"] = _compressed_tool(part.get("content"))
    return serialized


def _is_agentic_rag_message(message) -> bool:
    """A message in the ``{"lc": 1, "id": [...], "kwargs": {...}}`` format, the one
    agentic-rag-module saves in the ``messages`` channel of the checkpoint."""
    return isinstance(message, dict) and "lc" in message and "kwargs" in message


def _text_of(content) -> str:
    """Text of an agentic-rag-module ``content``: a string, or a list of parts (multimodal)."""
    if isinstance(content, str):
        return content
    return "".join(
        part.get("text", "") if isinstance(part, dict) else str(part) for part in content or []
    )


def messages_from_agentic_rag(data) -> list:
    """Messages of agentic-rag-module → PydanticAI ``list[ModelMessage]``.

    A chat started with agentic-rag-module and continued with this module carries in its
    checkpoint the ``HumanMessage``/``AIMessage`` of the graph: they become question and answer
    of each turn, as in :func:`messages_from_chat_history`. The other types (system, tool) are
    not history of the conversation and are skipped.
    """
    from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

    messages = []
    for message in data:
        kind = (message.get("id") or [""])[-1]
        text = _text_of(message["kwargs"].get("content"))
        if kind == "HumanMessage":
            messages.append(ModelRequest(parts=[UserPromptPart(content=text)]))
        elif kind == "AIMessage":
            messages.append(ModelResponse(parts=[TextPart(content=text)]))
    return messages


def deserialize_messages(data) -> list:
    """JSON-able → PydanticAI ``list[ModelMessage]`` (to resume the conversation).

    Also accepts the messages of a chat saved by agentic-rag-module.
    """
    from pydantic_ai.messages import ModelMessagesTypeAdapter

    if not data:
        return []
    if _is_agentic_rag_message(data[0]):
        return messages_from_agentic_rag(data)
    return list(ModelMessagesTypeAdapter.validate_python(data))


def build_checkpoint(
    *,
    original_query: str,
    current_query: str,
    response: str,
    conversation_title: Optional[str],
    chat_sequence_number: int,
    retrieve_from_uploaded_documents: Optional[bool],
    used_document_refs: list[DocumentRef],
    message_history,
    ts: Optional[str] = None,
    evaluation_fields: Optional[dict] = None,
    verification: Optional[dict] = None,
    sources: Optional[list] = None,
) -> dict:
    """The checkpoint dictionary, before JSON serialization."""
    channel_values = {
        "original_query": original_query,
        "current_query": current_query,
        "response": response,
        "conversation_title": conversation_title,
        "chat_sequence_number": chat_sequence_number,
        "retrieve_from_uploaded_documents": retrieve_from_uploaded_documents,
        "context": serialize_context(used_document_refs),
        "messages": serialize_messages(message_history),
    }
    # un turno con i marcatori salva, come agentic-rag-module, le citazioni per id (che get_chat
    # usa per tenere solo le fonti citate) e il numero di ogni fonte (per i [n] della risposta)
    numbered = [ref for ref in used_document_refs if ref.ordinal is not None]
    if numbered:
        channel_values["citations"] = {ref.document_id: ref.quotes or [] for ref in numbered}
        channel_values["citation_ordinals"] = {
            str(ref.ordinal): ref.document_id for ref in numbered
        }
    # la lista delle fonti della conversazione, che il turno successivo ricarica
    if sources is not None:
        channel_values["sources"] = sources
    # gli esiti della valutazione in tempo reale, nei campi di agentic-rag-module
    channel_values.update(evaluation_fields or {})
    # il verdetto del Verifier (#2785), che get_chat riporta con il turno
    if verification is not None:
        channel_values["verification"] = verification
    return {
        "ts": ts or _now_iso(),
        "channel_values": channel_values,
    }


class OpenSearchConversationStore:
    """Store for logged users: writes and reads the checkpoint shape in ``{tenant}-{user}``."""

    def __init__(self, opensearch_host: str, tenant_id: str, user_id: str):
        from app.utils.opensearch_client import get_opensearch_client

        self._client = get_opensearch_client(opensearch_host)
        self.index = f"{tenant_id}-{user_id}"

    def _ensure_index(self) -> None:
        if not self._client.indices.exists(index=self.index):
            self._client.indices.create(index=self.index, body=CHECKPOINT_INDEX_MAPPING)

    def _latest_doc(self, thread_id: str) -> Optional[dict]:
        """``_source`` of the checkpoint with the highest step of the thread, or ``None``."""
        if not self._client.indices.exists(index=self.index):
            return None
        response = self._client.search(
            index=self.index,
            body={
                "size": 1,
                "query": {"term": {"thread_id": thread_id}},
                "sort": STEP_DESC_SORT,
            },
        )
        hits = response.get("hits", {}).get("hits", [])
        return hits[0]["_source"] if hits else None

    def save_turn(
        self,
        *,
        chat_id: str,
        chat_sequence_number: int,
        original_query: str,
        current_query: str,
        response: str,
        conversation_title: Optional[str],
        retrieve_from_uploaded_documents: Optional[bool],
        used_document_refs: list[DocumentRef],
        message_history,
        ts: Optional[str] = None,
        evaluation_fields: Optional[dict] = None,
        verification: Optional[dict] = None,
        sources: Optional[list] = None,
    ) -> None:
        self._ensure_index()
        latest = self._latest_doc(chat_id)
        step = int(latest.get("metadata", {}).get("step", 0)) + 1 if latest else 1
        # The title is generated only on the first turn, but ``get_user_chats`` and
        # ``rename_chat`` read the document with the highest step: it is carried over at every
        # turn (in agentic-rag-module the ``conversation_title`` state channel did it).
        if conversation_title is None and latest:
            conversation_title = _title_of(latest)
        checkpoint = build_checkpoint(
            original_query=original_query,
            current_query=current_query,
            response=response,
            conversation_title=conversation_title,
            chat_sequence_number=chat_sequence_number,
            retrieve_from_uploaded_documents=retrieve_from_uploaded_documents,
            used_document_refs=used_document_refs,
            message_history=message_history,
            ts=ts,
            evaluation_fields=evaluation_fields,
            verification=verification,
            sources=sources,
        )
        document = {
            "thread_id": chat_id,
            "checkpoint_id": uuid.uuid4().hex,
            "checkpoint": json.dumps(checkpoint),
            "metadata": {"step": str(step)},
        }
        self._client.index(index=self.index, body=document, refresh=True)

    def load_message_history(self, chat_id: str) -> list:
        """The PydanticAI history from the latest checkpoint (highest step) of the thread."""
        latest = self._latest_doc(chat_id)
        if not latest:
            return []
        checkpoint = json.loads(latest.get("checkpoint", "{}"))
        return deserialize_messages(checkpoint.get("channel_values", {}).get("messages"))

    def load_sources(self, chat_id: str) -> list:
        """The source list of the conversation from the latest checkpoint of the thread, or
        rebuilt from its history when the chat was saved before the list existed."""
        latest = self._latest_doc(chat_id)
        if not latest:
            return []
        values = json.loads(latest.get("checkpoint", "{}")).get("channel_values", {})
        if "sources" in values:
            return values["sources"]
        return sources_from_history(values.get("messages"), values.get("context"))


def sources_from_history(messages, context) -> list:
    """The source list of a chat saved before the list existed, from its search results.

    Every document that a ``discover`` or ``discover_many`` result of the saved history delivered,
    numbered in the order of its first delivery, as the turns number them now: the first turn
    keeps its numbers, the later ones, which counted again from 1, do not. The text is the one of
    its first delivery. The results carry no
    url: it comes from the documents the latest turn cited (``context``), when they are among them.
    A chat of agentic-rag-module has no such results, and gets an empty list.
    """
    urls = {
        metadata.get("document_id"): metadata.get("url")
        for metadata in ((item.get("kwargs") or {}).get("metadata") or {} for item in context or [])
    }
    titles: dict = {}
    texts: dict = {}
    for message in messages or []:
        for part in message.get("parts") or [] if isinstance(message, dict) else []:
            content = part.get("content")
            if part.get("part_kind") != "tool-return" or not isinstance(content, dict):
                continue
            for result in [content, *content.get("subtasks", [])]:
                for document in result.get("documents", []):
                    document_id = document.get("document_id")
                    if document_id and document_id not in titles:
                        titles[document_id] = document.get("title")
                        texts[document_id] = document.get("content")
    return [
        {
            "ordinal": n,
            "document_id": document_id,
            "title": title,
            "url": urls.get(document_id),
            "text": texts[document_id],
        }
        for n, (document_id, title) in enumerate(titles.items(), 1)
    ]


def messages_from_chat_history(chat_history) -> list:
    """``chatHistory`` of the frontend → PydanticAI ``list[ModelMessage]``.

    As ``load_messages_from_frontend`` of agentic-rag-module, an incomplete entry is skipped
    instead of failing the turn.
    """
    from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

    messages = []
    for item in chat_history or []:
        question = item.get("question")
        answer = item.get("answer")
        if question is None or answer is None:
            continue
        messages.append(ModelRequest(parts=[UserPromptPart(content=question)]))
        messages.append(ModelResponse(parts=[TextPart(content=answer)]))
    return messages


class FrontendConversationStore:
    """Store for anonymous users: the client sends the conversation with every request.

    As in agentic-rag-module, the history comes from the payload and nothing is kept on the
    server: anonymous users stay isolated (their ``chat_id`` is ``None``), and the history does
    not depend on which replica answers.
    """

    def __init__(self, chat_history=None):
        self._messages = messages_from_chat_history(chat_history)
        # the sources of every turn, as the client got them in the DOCUMENT events: number, title,
        # url and, from a client that sends it, the document id
        self._sources = [
            source
            for item in chat_history or []
            for source in item.get("sources") or []
            if isinstance(source, dict)
        ]

    def save_turn(self, **_ignored) -> None:
        """No-op: the client sends the history again with the next turn."""

    def load_message_history(self, chat_id: str) -> list:
        return list(self._messages)

    def load_sources(self, chat_id: str) -> list:
        return list(self._sources)
