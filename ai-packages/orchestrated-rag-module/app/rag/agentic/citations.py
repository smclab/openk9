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
Sources numbered with markers in the answer, with the contract of agentic-rag-module.

- Every document delivered to the orchestrator gets a source number when it is
  first delivered, one per document for the whole conversation: a document that
  a later delegation or a later turn delivers again keeps its number. The
  orchestrator writes ``[n]`` at the end of each sentence it takes from source
  ``n``.
- The source list of the conversation (number, document id, title, url and
  the text delivered to the orchestrator) is saved with every turn and restored
  with the history: :func:`restore`.
- The answer names the sources it used by number, never by document id: it lists them in
  ``used_sources``, and with ``retrieve_citations`` on it also ends each sentence taken from a
  source with ``[n]``. With the flag on the markers decide which sources the answer used, and
  an answer with no marker falls back to ``used_sources``: a chat whose earlier answers carry no
  marker can lead the model to write none. With the flag off the answer carries no marker, as
  in agentic-rag-module, and ``used_sources`` decides: a client that does not render the
  markers would show them as text.
- Only the cited sources reach the client. With the flag on the SOURCES event lists them, with
  number, document id, title and url, and the DOCUMENT events carry each with its number and
  the quotes the answer took from it. With the flag off there is no SOURCES event and the
  DOCUMENT events carry neither number nor quotes.

The numbers may have gaps: a delivered source the answer does not use keeps
its number, as in agentic-rag-module.

The result of an MCP tool is a source too (:func:`deliver_tool`): it has no document id, but a
``tool_key`` (server, tool and arguments), and the client gets its title only, like a source of
an anonymous history.
"""

import re

from app.rag.agentic import discovery
from app.rag.agentic.contracts import DocumentRef, OrchestratorOutput
from app.rag.agentic.deps import AgenticDeps
from app.utils.logger import get_logger

logger = get_logger(__name__)

MARKER = re.compile(r"\[(\d{1,3})\]")
MAX_QUOTES = 2

MARKERS_INSTRUCTION = """

Citing the sources: every document returned by `discover` starts with its source number, like
this: Source [2] — Title. Every time a sentence of your answer states something taken from a
document, write its source number in square brackets at the end of the sentence, before the full
stop, like this: SMC opera dal 1995 [2]. Use only the source numbers returned by `discover` and
never invent one. Mark each sentence with the
one source it took its statement from. Do not mark a sentence you wrote yourself rather than took
from a document. A source keeps its number for the whole conversation: a sentence that repeats
what an earlier answer took from a source carries the same number."""

QUOTES_INSTRUCTION = """ Write no list of sources at the end of the message. Fill `citations`
with the quotes: for each source number you marked, the passage your marked sentence took from it,
copied verbatim word for word and no longer than 25 words: never merge two passages into one
sentence, never rewrite them, and never quote something your answer does not say. Give one quote
per source unless the answer takes two distinct statements from it, and if there is no second
passage you can copy word for word, give one only: a quote you had to compose is worse than none.
List every number you marked and no other. Give the answer by calling the `final_result` tool,
never as plain text: the quotes travel only in `citations`."""


USED_SOURCES_INSTRUCTION = """ Also fill `used_sources` with the source numbers you marked."""

USED_SOURCES_ONLY_INSTRUCTION = """

Citing the sources: every document returned by `discover` starts with its source number, like
this: Source [2] — Title. Write no source number, bracket or list of sources in the message.
Fill `used_sources` with the source numbers of the documents your answer takes its statements
from; use only the numbers returned by `discover` and never invent one."""


def instructions(retrieve_citations: bool) -> str:
    """The part of the orchestrator prompt about the sources: with the flag on the markers, the
    numbers in ``used_sources`` and the quotes, with the flag off the numbers only."""
    if not retrieve_citations:
        return USED_SOURCES_ONLY_INSTRUCTION
    return MARKERS_INSTRUCTION + USED_SOURCES_INSTRUCTION + QUOTES_INSTRUCTION


def cited_numbers(deps: AgenticDeps, output: OrchestratorOutput) -> tuple[list[int], str]:
    """The source numbers the answer cites, in the order it names them, and where they come
    from: the ``[n]`` markers with ``retrieve_citations`` on, when the answer has any, otherwise
    ``used_sources``. The numbers are not checked against the source list here. It logs nothing:
    the Verifier asks it too, and :func:`cited_refs` logs once per answer."""
    marked = _markers(output)
    if deps.llm_configuration.get("retrieve_citations") and marked:
        return marked, "markers"
    return list(dict.fromkeys(output.used_sources)), "used_sources"


def _markers(output: OrchestratorOutput) -> list[int]:
    """The ``[n]`` markers of the answer, in the order it names them."""
    return list(dict.fromkeys(int(n) for n in MARKER.findall(output.message or "")))


def source_number(deps: AgenticDeps, document_id: str) -> int:
    """The source number of a delivered document: the one it already has in the conversation,
    or the next one after the highest taken."""
    for ordinal, source in deps.sources.items():
        if source["document_id"] == document_id:
            return ordinal
    ordinal = max(deps.sources, default=0) + 1
    record = deps.discovered.get(document_id, {})
    deps.sources[ordinal] = {
        "document_id": document_id,
        "title": record.get("title"),
        "url": record.get("url"),
    }
    return ordinal


def deliver(deps: AgenticDeps, document_id: str, text: str) -> int:
    """The source number of a document delivered to the orchestrator, keeping the text it was
    given: what the Verifier and the judges read. ``deps.discovered`` joins every chunk the
    searches found, also those the Discovery did not select; when two delegations deliver the same
    document, only the delivered pieces are joined."""
    ordinal = source_number(deps, document_id)
    source = deps.sources[ordinal]
    kept = source.get("text") or ""
    if text and text not in kept:
        source["text"] = f"{kept}\n{text}".strip()
    return ordinal


def deliver_tool(deps: AgenticDeps, tool_key: str, title: str, text: str) -> int:
    """The source number of the result of an MCP tool: the one of the same call (tool and
    arguments) earlier in the conversation, otherwise the next one. The text is the last result:
    the data may have changed, and the Verifier checks the answer on what the model read."""
    for ordinal, source in deps.sources.items():
        if source.get("tool_key") == tool_key:
            source["text"] = text
            return ordinal
    ordinal = max(deps.sources, default=0) + 1
    deps.sources[ordinal] = {
        "document_id": None,
        "tool_key": tool_key,
        "title": title,
        "url": None,
        "text": text,
    }
    return ordinal


def delivered_text(deps: AgenticDeps, document_id: str) -> str:
    """The text delivered to the orchestrator for a document, as :func:`deliver` kept it."""
    for source in deps.sources.values():
        if source["document_id"] == document_id:
            return source.get("text") or ""
    return ""


def restore(deps: AgenticDeps, saved) -> None:
    """Start the source list of the turn from the one of the earlier turns.

    ``saved`` is the list as :func:`sources` gives it, from the saved chat or from the sources of
    the ``chatHistory`` of the client. An entry without a number is skipped; a number already
    taken keeps its first document. An entry without the document id (a client that does not send
    it) still takes its number, so that no new document gets it, but a document found again
    cannot be recognized and takes a new one.
    """
    for entry in saved or []:
        try:
            ordinal = int(entry["ordinal"])
        except (KeyError, TypeError, ValueError):
            continue
        source = {
            "document_id": entry.get("document_id"),
            "title": entry.get("title"),
            "url": entry.get("url"),
            "text": entry.get("text"),
        }
        if entry.get("tool_key"):
            source["tool_key"] = entry["tool_key"]
        deps.sources.setdefault(ordinal, source)


def sources(deps: AgenticDeps) -> list[dict]:
    """The source list of the conversation in the order of the numbers: what the turn saves,
    with the delivered text, which the Verifier of a later turn reads for a source it cites, and
    the ``tool_key`` of the result of a tool."""
    saved = []
    for ordinal in sorted(deps.sources):
        source = deps.sources[ordinal]
        entry = {
            "ordinal": ordinal,
            "document_id": source["document_id"],
            "title": source["title"],
            "url": source["url"],
            "text": source.get("text"),
        }
        if source.get("tool_key"):
            entry["tool_key"] = source["tool_key"]
        saved.append(entry)
    return saved


def _normalize(text: str) -> str:
    """Only the ASCII letters and digits, case-folded: the indexed text can lose its non-ASCII
    characters, so a quote spelled correctly would never be found in its own source."""
    return "".join(c for c in text if c.isascii() and c.isalnum()).casefold()


def _valid_quotes(citations: dict, cited: dict, deps: AgenticDeps) -> dict:
    """The quotes of each marked source that are really in the text delivered from it, at most
    :data:`MAX_QUOTES`."""
    quotes = {}
    for key, raw in (citations or {}).items():
        try:
            ordinal = int(key)
        except (TypeError, ValueError):
            continue
        if ordinal not in cited:
            # quoted but never marked: the markers win, they are what the reader sees
            logger.warning(f"[citations] source {ordinal} is quoted but carries no marker")
            continue
        # the text the orchestrator read, not every chunk the searches found for the document
        source = _normalize(deps.sources[ordinal].get("text") or "")
        kept = quotes.setdefault(ordinal, [])
        for quote in raw if isinstance(raw, list) else [raw]:
            if not isinstance(quote, str) or not quote.strip() or len(kept) == MAX_QUOTES:
                continue
            normalized = _normalize(quote)
            if not normalized or normalized not in source:
                logger.debug(f"[citations] quote not found in source {ordinal}: {quote!r}")
                continue
            kept.append(quote)
    return quotes


def cited_refs(deps: AgenticDeps, output: OrchestratorOutput) -> list[DocumentRef]:
    """
    The documents the answer cites, for the DOCUMENT events and the saved turn.

    With markers, the marked sources of the conversation in the order of their
    numbers, each with its number and quotes: also a source of an earlier turn
    that this one did not find again, with the title and url of the list.
    Which ones :func:`cited_numbers` says; without any, none. With
    ``retrieve_citations`` off the references carry no number.
    """
    numbered = bool(deps.llm_configuration.get("retrieve_citations"))
    by_ordinal = {ordinal: source["document_id"] for ordinal, source in deps.sources.items()}
    numbers, origin = cited_numbers(deps, output)
    if numbered and origin == "used_sources" and numbers:
        logger.info("[citations] no marker in the answer: sources from used_sources")
    elif not numbered and (marked := _markers(output)):
        # not asked for with the flag off: counted, and shown as they are
        logger.warning(f"[citations] markers {marked} with retrieve_citations off")
    cited, invented = {}, []
    for ordinal in numbers:
        if ordinal in by_ordinal:
            cited.setdefault(ordinal, by_ordinal[ordinal])
        elif ordinal not in invented:
            invented.append(ordinal)
    if invented:
        # a footnote leading nowhere: counted, not corrected
        logger.warning(f"[citations] {origin} {invented} point to no source")
    if not cited:
        return []
    quotes = _valid_quotes(output.citations, cited, deps)
    refs = []
    for ordinal in sorted(cited):
        source = deps.sources[ordinal]
        if source["document_id"]:
            [ref] = discovery.resolve_document_refs(deps, [source["document_id"]])
        else:
            # a source of an anonymous history whose client does not send the id: what it sent
            ref = DocumentRef(title=source["title"], url=source["url"])
        if numbered:
            # with the flag off the client gets neither number nor quotes, as before the markers
            ref.ordinal = ordinal
            ref.quotes = quotes.get(ordinal, [])
        refs.append(ref)
    logger.debug(f"[citations] {len(cited)} of {len(by_ordinal)} delivered sources cited")
    return refs
