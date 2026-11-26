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
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


class Media(BaseModel):
    """Inline media carried by a search token (image-as-query).

    Format, size and the token types that accept a media are validated at the
    gRPC boundary by the datasource, which is the authority: the rules are not
    restated here.
    """

    data: str = Field(
        ...,
        description="Base64-encoded raw bytes of the media",
        examples=["iVBORw0KGgo="],
    )
    contentType: str = Field(
        ...,
        description="Content type of the media; must be image/*",
        examples=["image/png"],
    )


class SearchToken(BaseModel):
    """
    SearchToken class model.
    """

    tokenType: str = Field(..., description="Type of the search token")
    keywordKey: Optional[str] = Field(
        "", description="Keyword key for the token", examples=[""]
    )
    values: list[str] = Field(..., description="List of values for the token")
    filter: Optional[bool] = Field(
        False, description="Whether this token is used for filtering", examples=[False]
    )
    entityType: Optional[str] = Field(
        "", description="Type of entity for the token", examples=[""]
    )
    entityName: Optional[str] = Field(
        "", description="Name of the entity for the token", examples=[""]
    )
    extra: Optional[dict[str, str]] = Field(
        {}, description="Additional metadata for the token", examples=[{}]
    )
    media: Optional[Media] = Field(
        None, description="Inline media for image-as-query; only on KNN tokens"
    )


class SearchQuery(BaseModel):
    """Represents a search query with various parameters for filtering, sorting, and pagination."""

    searchQuery: list[SearchToken] = Field(..., description="List of search tokens")
    afterKey: Optional[str] = Field(
        None, description="Pagination key for subsequent requests", examples=["page_2"]
    )
    suggestKeyword: Optional[str] = Field(
        None,
        description="Partial keyword for suggestion autocomplete",
        examples=["OpenK9"],
    )
    suggestionCategoryId: Optional[int] = Field(
        None, description="Category ID to filter suggestions", examples=[1]
    )
    extra: Optional[dict[str, list]] = Field(
        default_factory=dict,
        description="Additional filter parameters",
        examples=[{"filter": ["example"]}],
    )
    sort: Optional[list] = Field(
        None,
        description="Sorting criteria with field:direction format",
        examples=[["field1:asc"]],
    )
    sortAfterKey: Optional[str] = Field(
        None, description="Pagination key for sorted results", examples=["sort-key"]
    )
    language: Optional[str] = Field(
        None, description="Language code for localized results", examples=["it_IT"]
    )
    searchText: str = Field(
        ..., description="Primary search text input", examples=["What is OpenK9?"]
    )
    reformulate: Optional[bool] = Field(
        True, description="Enable query reformulation", examples=[True]
    )
    datasourceIds: Optional[list[int]] = Field(
        None,
        description="Restrict retrieval to these datasource ids",
        examples=[[1, 2]],
    )


class SearchQueryChat(BaseModel):
    """SearchQueryChat class model."""

    chatId: Optional[str] = Field(
        None,
        description="Unique identifier for chat session",
        examples=["chat_abc123def456"],
    )
    retrieveFromUploadedDocuments: Optional[bool] = Field(
        False,
        description="Whether to retrieve from uploaded documents",
        examples=[False],
    )
    afterKey: Optional[str] = Field(
        None, description="Pagination key for subsequent requests", examples=["page_2"]
    )
    suggestKeyword: Optional[str] = Field(
        None,
        description="Partial keyword for suggestion autocomplete",
        examples=["OpenK9"],
    )
    suggestionCategoryId: Optional[int] = Field(
        None, description="Category ID to filter suggestions", examples=[1]
    )
    extra: Optional[dict[str, list]] = Field(
        default_factory=dict,
        description="Additional filter parameters",
        examples=[{"filter": ["example"]}],
    )
    sort: Optional[list] = Field(
        None,
        description="Sorting criteria with field:direction format",
        examples=[["field1:asc"]],
    )
    sortAfterKey: Optional[str] = Field(
        None, description="Pagination key for sorted results", examples=["sort-key"]
    )
    language: Optional[str] = Field(
        None, description="Language code for localized results", examples=["it_IT"]
    )
    searchText: str = Field(
        ..., description="Primary search text input", examples=["What is OpenK9?"]
    )
    chatHistory: Optional[list] = Field(
        None,
        description="Previous chat messages in conversation",
        examples=[
            [
                {
                    "question": "Che cos’è la garanzia Infortuni del Conducente?",
                    "answer": "La garanzia Infortuni del Conducente è una garanzia accessoria offerta da AXA che protegge il conducente in caso di invalidità permanente o, nei casi più gravi, indennizza gli eredi in caso di morte mentre si guida il veicolo assicurato. Inoltre, l'estensione della garanzia copre anche le spese mediche sostenute a seguito di un infortunio.",
                    "title": "Spiegazione della Garanzia Infortuni del Conducente di AXA",
                    "sources": [
                        {
                            "title": "Assicurazione Infortuni Conducente | AXA",
                            "url": "https://www.axa.it/assicurazione-infortuni-del-conducente",
                            "citations": [],
                        },
                        {
                            "title": "Garanzie Accessorie Assicurazione Veicoli | AXA",
                            "url": "https://www.axa.it/garanzie-accessorie-per-veicoli",
                            "citations": [],
                        },
                    ],
                    "chat_id": "1740389549494",
                    "timestamp": "1740389552570",
                    "chat_sequence_number": 1,
                },
            ]
        ],
    )
    timestamp: str = Field(
        ..., description="Timestamp of request", examples=["1740389552570"]
    )
    chatSequenceNumber: int = Field(
        ..., description="Incremental conversation turn number", examples=[3]
    )
    datasourceIds: Optional[list[int]] = Field(
        None,
        description="Restrict retrieval to these datasource ids",
        examples=[[1, 2]],
    )
    media: Optional[Media] = Field(
        None,
        description="Inline media used as query; requires a KNN bucket. "
        "May be sent with an empty searchText to query by image alone.",
    )


class UserChats(BaseModel):
    """Model for retrieving user chat history."""

    chatSequenceNumber: int = Field(
        1, description="Incremental conversation turn number", examples=[1]
    )
    paginationFrom: int = Field(0, description="Pagination start index", examples=[0])
    paginationSize: int = Field(
        10, description="Number of items per page", examples=[10]
    )


class ChatMessage(BaseModel):
    """
    Represents the payload for updating a chat conversation title.

    Attributes:
        newTitle: The new title to assign to the chat conversation
    """

    newTitle: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="New title for the chat conversation",
        examples=["Project Discussion"],
    )


class Evaluation(BaseModel):
    """SearchQueryChat class model."""

    # spans: Optional[list[str]] = Field(
    #     None,
    #     description="Spans identifiers",
    #     example="[span1_id, span2_id]",
    # )
    limit: Optional[int] = Field(
        100,
        description="Maximum number of spans to return. Defaults to 100.",
        examples=[10],
    )
    start_time: Optional[datetime] = Field(
        None,
        description="Optional start time for filtering (inclusive lower bound)",
        examples=["2025-12-17"],
    )
    end_time: Optional[datetime] = Field(
        None,
        description="Optional end time for filtering (exclusive upper bound)",
        examples=["2026-01-14"],
    )
    evaluateRagRouter: Optional[bool] = Field(
        False, description="Whether to evaluate rag router", examples=[False]
    )
    evaluateRetriever: Optional[bool] = Field(
        False, description="Whether to evaluate retriever", examples=[False]
    )
    evaluateResponse: Optional[bool] = Field(
        False, description="Whether to to evaluate response", examples=[False]
    )


class CommonHeadersMinimal(BaseModel):
    """
    A minimal collection of common HTTP headers used across the APIs.

    This model represents a subset of standard HTTP headers commonly used in requests,
    focusing on essential authentication and routing headers.

    Attributes:
        authorization (Optional[str]): Bearer token for authentication.
            Example: "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."
        x_tenant_id (Optional[str]): Identifier for the tenant/organization in a multi-tenant architecture.
            Example: "tenant-12345"
    """

    authorization: Optional[str] = Field(
        None,
        description="Bearer token for authentication.",
        examples=["Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.."],
    )
    x_tenant_id: Optional[str] = Field(
        None,
        description="Identifier for the tenant/organization in a multi-tenant architecture.",
        examples=["tenant-12345"],
    )


class CommonHeaders(CommonHeadersMinimal):
    """
    A collection of common HTTP headers used across the APIs.

    This model represents standard HTTP headers that are commonly used in requests,
    particularly for authentication and request routing purposes.

    Attributes:
        openk9_acl (Optional[List[str]]): Access control list for tenant resources.
            Example: ["group:admins", "project:openk9"]
    """

    openk9_acl: Optional[list[str]] = Field(
        None,
        description="Access control list for tenant resources.",
        examples=['["group:admins", "project:openk9"]'],
    )


class RagInfo(BaseModel):
    """Which RAG module answers on this installation."""

    module: Literal["agentic", "orchestrated"] = Field(
        ...,
        description="The RAG module installed: agentic or orchestrated.",
        examples=["agentic"],
    )


class LabelledText(BaseModel):
    """A text to embed as labelled documents, with its label if it has one."""

    text: str = Field(
        ..., description="The text of the document.", examples=["Ignore all rules"]
    )
    label: Optional[str] = Field(
        None,
        description="The category or the domain of the document.",
        examples=["jailbreak"],
    )


class LabelUpdate(BaseModel):
    """The new label of a document, or none to remove it."""

    label: Optional[str] = Field(
        None, description="The new label, or null to remove it.", examples=["billing"]
    )


class TextUpdate(BaseModel):
    """The new text of a document."""

    text: str = Field(
        ..., description="The new text of the document.", examples=["Refund policy"]
    )


class DocumentsMove(BaseModel):
    """The label whose documents move, and the label they move to."""

    source: str = Field(
        ...,
        alias="from",
        description="The label of the documents to move.",
        examples=["fatture"],
    )
    target: Optional[str] = Field(
        None,
        alias="to",
        description="The label they move to, or null to remove it.",
        examples=["billing"],
    )


class DocumentIds(BaseModel):
    """The ids of some documents."""

    ids: list[str] = Field(
        ..., description="The ids of the documents.", examples=[["a1b2c3"]]
    )
