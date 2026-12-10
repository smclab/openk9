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
Discovery Agent (sub-agent invocato come tool dall'orchestratore) + post-processing deterministico.

Due livelli (design §4.1):

1. **LLM** (``pydantic_ai.Agent``): chiama il tool ``retriever``, che gli mostra i candidati come
   testo, un blocco per candidato con un numero locale, e poi emette SOLO i numeri scelti
   (``DiscoverySelection``) oppure dichiara ``DiscoveryUnanswerable``. Niente contenuto → niente
   allucinazione di testo; niente id da copiare.
2. **Post-processing (non-LLM)**: traduce ogni numero nell'id del candidato (un numero che non e'
   un candidato si scarta), assembla il contenuto raggruppando i chunk, costruisce
   ``DiscoveryResult``.

Il retrieval usa ``deps.retrieve_fn`` (iniettabile) → validabile offline con uno stub.
:func:`run_parallel_discovery` esegue piu' Discovery in parallelo per ``discover_many``.
"""

import asyncio
from dataclasses import dataclass, field
from typing import Optional

from pydantic_ai import Agent, RunContext

from app.rag.agentic import retrieval
from app.rag.agentic.contracts import (
    Candidate,
    DiscoveredDocument,
    DiscoveryResult,
    DiscoverySelection,
    DiscoveryUnanswerable,
    DocumentRef,
    RetrieveRequest,
    SubAgentRequest,
)
from app.rag.agentic.deps import AgenticDeps
from app.utils.logger import get_logger, log_context

logger = get_logger(__name__)

DISCOVERY_SYSTEM_PROMPT = """You are a Discovery Agent for a document RAG system.
Your job: find which documents can answer the sub-question you are given.

Procedure:
1. Call the `retriever` tool with a focused query (and domains, only if clearly relevant).
2. Look at the returned candidates: each starts with its number, like Candidate [3], then its
   title and domain when known, then a content preview. A candidate found again by another search
   keeps its number.
3. Return the numbers of the candidates that contain information needed to answer the
   sub-question (DiscoverySelection). For a question that asks for a list, select every
   candidate that matches. Leave out candidates that are only similar: same kind of document,
   different subject. Do NOT invent numbers: choose strictly among the candidates.
4. If none of the candidates can answer, return DiscoveryUnanswerable with a short reason.

Never write the final answer text: your output is only the selection of numbers (or
unanswerable)."""


#: Ricerche per Discovery. Senza tetto un Discovery che non trova la risposta continua a
#: riformulare: ogni risultato resta nella sua conversazione, fino a sforare il contesto del modello.
MAX_RETRIEVER_CALLS = 3

SEARCH_LIMIT_REACHED = (
    f"Search limit reached ({MAX_RETRIEVER_CALLS} searches). Do not search again: select among "
    "the candidates already returned, or return DiscoveryUnanswerable."
)

SEARCH_ALREADY_DONE = (
    "You already ran this search in this turn, with the same text and filters: it would return "
    "the same results. Search again only with different terms."
)


#: Caratteri dei chunk trovati che l'anteprima di un candidato mostra al Discovery.
PREVIEW_CHARS = 800


@dataclass
class _CandidateStore:
    """Cattura i candidati restituiti dal tool retriever, per il post-processing deterministico."""

    by_id: dict = field(default_factory=dict)
    searches: int = 0
    #: chunk di ogni documento (id -> chiavi :func:`chunk_key`), da segnare come consegnati
    chunk_keys: dict = field(default_factory=dict)
    #: numero locale di ogni candidato (id -> n), nell'ordine in cui il Discovery lo vede per la
    #: prima volta: un candidato ritrovato da un'altra ricerca tiene il suo
    numbers: dict = field(default_factory=dict)

    def add_many(self, records: list[dict]) -> None:
        for rec in records:
            merge_record(self.by_id, rec)
            self.chunk_keys.setdefault(rec.get("document_id"), set()).add(chunk_key(rec))

    def number_of(self, doc_id: str) -> int:
        return self.numbers.setdefault(doc_id, len(self.numbers) + 1)

    def id_of(self, number: int) -> Optional[str]:
        return next((doc_id for doc_id, n in self.numbers.items() if n == number), None)


def chunk_key(rec: dict) -> tuple:
    """Identita' di un chunk nel turno: documento e testo.

    Non ``chunk_idx``: la ricerca testuale non lo porta (il record e' il ``rawContent`` dell'intero
    documento) e le finestre di ``chunk_window`` lo perdono nel merge. Il testo vale per ogni tipo
    di ricerca, ed e' quello che l'orchestratore legge e il budget conta."""
    return rec.get("document_id"), rec.get("content") or ""


def merge_record(by_id: dict, rec: dict) -> None:
    """Aggiunge ``rec`` a ``by_id``. Se lo stesso id torna piu' volte, concatena il contenuto
    (chunk gia' merge-ati a monte), ma non lo stesso chunk ritrovato da un'altra ricerca."""
    doc_id = rec.get("document_id")
    if doc_id is None:
        return
    if doc_id in by_id:
        existing = by_id[doc_id]
        content = rec.get("content", "")
        if content and content not in existing.get("content", ""):
            existing["content"] = f"{existing.get('content', '')}\n{content}".strip()
    else:
        by_id[doc_id] = dict(rec)


def content_preview(rec: dict) -> str:
    """Anteprima di un candidato per il Discovery: il chunk trovato dalla ricerca. Il titolo sta
    nell'intestazione del blocco del candidato (``Candidate.render``).

    Con la finestra di chunk il contenuto parte dai chunk precedenti: l'anteprima usa i chunk
    trovati (``found_chunks``), e con piu' chunk trovati mostra l'inizio di ciascuno, nei
    ``PREVIEW_CHARS`` in tutto. Senza finestra il contenuto e' gia' il chunk trovato; con la
    ricerca testuale e' il documento intero, di cui si vede l'inizio.
    """
    chunks = rec.get("found_chunks") or [rec.get("content") or ""]
    size = PREVIEW_CHARS // len(chunks)
    return "\n".join(chunk[:size] for chunk in chunks)


def resolve_filter_domains(
    deps: AgenticDeps, llm_domains: Optional[list[str]]
) -> Optional[list[str]]:
    """Domini da usare come filtro di retrieval.

    L'intent detection ha la **precedenza** sulla scelta dell'LLM, che resta un ripiego per quando
    la detection non produce nulla. Due motivi:

    1. i domini rilevati vengono da similarita' su documenti di dominio reali, quelli scelti
       dall'LLM da un'inferenza sul *nome* del dominio nel prompt: il primo e' segnale ancorato,
       il secondo una supposizione;
    2. qui diventa un filtro **rigido**, che puo' nascondere documenti — un dominio plausibile ma
       sbagliato costa recall in silenzio, quindi vince il segnale ancorato.

    E' anche la semantica dell'originale, dove il filtro veniva da ``state.domain`` e l'LLM non
    aveva voce in capitolo. ``None`` = nessuno scoping (si cerca su tutto).
    """
    return deps.detected_domains or llm_domains or None


def tenant_instructions(text) -> str:
    """Le istruzioni del tenant (``orchestrator_prompt``, ``discovery_prompt`` del jsonConfig),
    in coda al prompt di default: si aggiungono, non lo sostituiscono, perche' il prompt di default
    porta il contratto di output e le regole di delega. Senza istruzioni, niente; un valore che non
    e' testo si ignora, come ``max_parallel_subtasks`` non numerico, invece di far fallire il
    turno."""
    if text is not None and not isinstance(text, str):
        logger.warning(
            f"[tenant] istruzioni del tenant non testuali ({type(text).__name__}): ignorate"
        )
        return ""
    if not text or not text.strip():
        return ""
    return (
        "\n\nInstructions from the tenant (follow them, unless they contradict the rules "
        f"above):\n{text.strip()}"
    )


def _build_discovery_agent(model, store: _CandidateStore, deps: AgenticDeps) -> Agent:
    """Crea il Discovery Agent con il tool retriever che popola ``store``."""
    domains_xml = (
        "<domains>\n"
        + "\n".join(f"  <domain>{d}</domain>" for d in deps.allowed_domains)
        + "\n</domains>"
        if deps.allowed_domains
        else "<domains/>"
    )
    agent = Agent(
        model,
        name="discovery",
        output_type=[DiscoverySelection, DiscoveryUnanswerable],
        deps_type=AgenticDeps,
        system_prompt=(
            f"{DISCOVERY_SYSTEM_PROMPT}\n\nAllowed domains:\n{domains_xml}"
            + tenant_instructions(deps.rag_configuration.get("discovery_prompt"))
        ),
        # selezione di id: step di utilita', a temperatura 0 come nel modulo (utility_llm)
        model_settings={"temperature": 0},
    )

    @agent.tool
    async def retriever(ctx: RunContext[AgenticDeps], request: RetrieveRequest) -> str:
        """Recupera documenti candidati da OpenSearch. Ritorna un blocco di testo per candidato,
        con il suo numero, il titolo, il dominio e l'anteprima."""
        # Il tool e' async perche' ``emit_status`` giri nel loop: da un thread la fase entrava
        # nella coda degli eventi senza svegliare il loop, e usciva a ricerca finita. La ricerca,
        # sincrona, va in un thread; ``store`` ed ``emitted_phases`` si toccano solo nel loop.
        if store.searches >= MAX_RETRIEVER_CALLS:
            logger.debug(f"[discovery] tool=retriever tetto di {MAX_RETRIEVER_CALLS} ricerche raggiunto")
            return SEARCH_LIMIT_REACHED

        # validazione domini a runtime: scarta quelli inventati (design §4.2)
        domains = None
        if request.domains:
            valid = [d for d in request.domains if d in ctx.deps.allowed_domains]
            domains = valid or None
        filter_domains = resolve_filter_domains(ctx.deps, domains)

        # una ricerca identica (stesso testo, a meno di maiuscole e spazi, e stessi filtri) gia'
        # fatta nel turno darebbe gli stessi risultati: non si riesegue e non consuma il tetto.
        # Dopo una consegna invece i chunk consegnati sono esclusi e la stessa ricerca trova
        # testo nuovo: per questo la chiave conta anche i chunk consegnati
        search_key = (
            " ".join(request.question.casefold().split()),
            tuple(sorted(filter_domains or [])),
            repr(ctx.deps.datasource_ids),
            repr(ctx.deps.filter_tokens),
            len(ctx.deps.delivered_chunks),
        )
        if search_key in ctx.deps.searches_done:
            logger.debug(f"[discovery] tool=retriever ricerca gia' fatta q={request.question!r}")
            return SEARCH_ALREADY_DONE
        # la chiave si registra prima della ricerca: le tool call della stessa risposta girano in
        # parallelo, e una copia non deve partire mentre l'originale e' in corso
        ctx.deps.searches_done.add(search_key)
        store.searches += 1

        ctx.deps.emit_status("retrieving")
        # NB: top_k/range/chunk_window vengono da RAGConfiguration, non dall'LLM
        try:
            records = await asyncio.to_thread(
                ctx.deps.retrieve_fn,
                query=request.question,
                search_text=request.question,
                tenant_id=ctx.deps.tenant_id,
                opensearch_host=ctx.deps.opensearch_host,
                grpc_host=ctx.deps.grpc_host_datasource,
                domains=filter_domains,
                datasource_ids=ctx.deps.datasource_ids,
                filter_tokens=ctx.deps.filter_tokens,
                media=ctx.deps.media,
                **ctx.deps.request_search_args,
                **ctx.deps.retrieve_top_k_args(),
            )
        except Exception:
            # una ricerca fallita si puo' rifare
            ctx.deps.searches_done.discard(search_key)
            raise
        logger.debug(
            f"[discovery] tool=retriever q={request.question!r} "
            f"domains={request.domains} -> {len(records)} candidati"
        )
        context = log_context(
            tenant_id=ctx.deps.tenant_id, user_id=ctx.deps.user_id, chat_id=ctx.deps.chat_id
        )
        logger.info(
            f"[retriever] retrieved {len(records)} docs domains={filter_domains} "
            f"media={'yes' if ctx.deps.media else 'no'} {context}"
        )
        # i chunk gia' consegnati in questo turno non tornano fra i candidati
        records = [rec for rec in records if chunk_key(rec) not in ctx.deps.delivered_chunks]
        store.add_many(records)

        # espone all'LLM SOLO numero + anteprima, come testo (niente score: confonde il modello,
        # design §4; niente id: il modello li copiava). Un blocco per documento, con le anteprime
        # dei suoi chunk unite: blocchi ripetuti con lo stesso numero costano token e confondono
        candidates: dict[str, Candidate] = {}
        for rec in records:
            if rec.get("document_id") is None:
                continue
            preview = content_preview(rec)
            candidate = candidates.get(rec["document_id"])
            if candidate is None:
                candidates[rec["document_id"]] = Candidate(
                    number=store.number_of(rec["document_id"]),
                    document_id=rec["document_id"],
                    title=rec.get("title"),
                    domain=rec.get("domain"),
                    preview=preview,
                )
            elif preview and preview not in candidate.preview:
                candidate.preview = f"{candidate.preview}\n{preview}".strip()
        return "\n\n".join(c.render() for c in candidates.values()) or "No candidates found."

    return agent


def _post_process(selection: DiscoverySelection, store: _CandidateStore) -> DiscoveryResult:
    """Traduce i numeri scelti negli id dei candidati e assembla ``DiscoveryResult``."""
    documents: list[DiscoveredDocument] = []
    for number in dict.fromkeys(selection.candidates):
        doc_id = store.id_of(number)
        candidate = store.by_id.get(doc_id)
        if candidate is None:
            # numero inventato / non tra i candidati → scartato (design §4.1)
            continue
        documents.append(
            DiscoveredDocument(
                document_id=doc_id,
                content=candidate.get("content", ""),
                title=candidate.get("title"),
                domain=candidate.get("domain"),
            )
        )
    return DiscoveryResult(documents=documents)


def _within_turn_budget(documents: list, deps: AgenticDeps) -> list:
    """Documenti che stanno ancora nel budget di contesto del turno.

    Il tetto del retrieval vale per una ricerca; l'orchestratore riceve i documenti di tutte le
    deleghe del turno (fino a ``MAX_DISCOVERIES_PER_TURN``), quindi la somma va limitata a parte,
    alla stessa quota del ``context_window`` del modello. Il budget parte da ``prompt_tokens``:
    l'orchestratore rilegge anche istruzioni e history, che per un utente loggato porta il testo
    dei documenti dei turni prima. Senza ``context_window`` non c'e' tetto.
    """
    context_window = deps.llm_configuration.get("context_window") or 0
    if not context_window:
        return documents
    budget = context_window * retrieval.MAX_CONTEXT_WINDOW_PERCENTAGE
    kept = []
    for document in documents:
        tokens = len(document.content) / retrieval.TOKEN_SIZE
        if deps.prompt_tokens + deps.delivered_tokens + tokens > budget:
            logger.info(
                f"[discovery] budget di contesto del turno ({int(budget)} token): "
                f"{len(documents) - len(kept)} documenti non consegnati"
            )
            break
        deps.delivered_tokens += tokens
        kept.append(document)
    return kept


async def run_discovery(
    *,
    request: SubAgentRequest,
    deps: AgenticDeps,
    usage=None,
    model=None,
):
    """
    Esegue un Discovery Agent e ritorna ``DiscoveryResult`` oppure ``DiscoveryUnanswerable``.

    ``usage`` viene inoltrato a ``agent.run`` per il conteggio cumulativo (agent delegation).
    ``model`` override per i test; altrimenti ``deps.discovery_model``.
    """
    store = _CandidateStore()
    agent = _build_discovery_agent(model or deps.discovery_model, store, deps)

    prompt = request.question
    if request.hints:
        prompt = f"{request.question}\n\nHints from orchestrator: {request.hints}"

    logger.debug(f"[discovery] run q={request.question!r}")
    result = await agent.run(prompt, deps=deps, usage=usage, conversation_id=deps.chat_id)
    output = result.output

    # accumula i candidati ricchi (score/title/url/domain) per risolvere le fonti citate →
    # DocumentRef negli eventi SSE SOURCES e DOCUMENT (mantiene la parità dell'evento con oggi).
    # Un documento gia' consegnato da un'altra delega del turno unisce i chunk, non li sostituisce:
    # il Verifier giudica su questo testo, e l'orchestratore li ha letti tutti.
    for rec in store.by_id.values():
        merge_record(deps.discovered, rec)

    if isinstance(output, DiscoveryUnanswerable):
        logger.debug(f"[discovery] esito=UNANSWERABLE reason={output.reason!r}")
        return output
    selected = _post_process(output, store)
    if not selected.documents:
        # nessun id valido (o nessuno scelto): per l'orchestratore e' "non rispondibile", non un
        # successo vuoto da cui comporre una risposta senza fonti
        logger.debug(
            f"[discovery] esito=UNANSWERABLE nessun candidato valido tra {output.candidates}"
        )
        return DiscoveryUnanswerable(reason="no relevant document among the search results")
    selected.documents = _within_turn_budget(selected.documents, deps)
    if not selected.documents:
        logger.debug("[discovery] esito=UNANSWERABLE budget di contesto del turno esaurito")
        return DiscoveryUnanswerable(reason="context budget of this turn exhausted")
    for doc in selected.documents:
        if doc.document_id not in deps.delivered_ids:
            deps.delivered_ids.append(doc.document_id)
        deps.delivered_chunks.update(store.chunk_keys.get(doc.document_id, ()))
    logger.debug(
        f"[discovery] esito=SELECTION scelti={len(output.candidates)} "
        f"validati={len(selected.documents)} docs="
        + " | ".join(
            f"id={doc.document_id} title={doc.title!r} domain={doc.domain}"
            for doc in selected.documents
        )
    )
    return selected


async def run_parallel_discovery(
    *,
    requests: list[SubAgentRequest],
    deps: AgenticDeps,
    usage=None,
    model=None,
    max_parallel: int = 3,
) -> list:
    """Esegue piu' Discovery in **parallelo** e ritorna gli esiti separati, uno per richiesta e
    nello stesso ordine (``DiscoveryResult`` oppure ``DiscoveryUnanswerable``).

    - la concorrenza e' limitata da ``max_parallel``;
    - ``usage`` e' condiviso: le richieste si sommano a quelle dell'orchestratore;
    - un Discovery che fallisce diventa ``DiscoveryUnanswerable`` e non ferma gli altri.

    Lo stato del turno in ``deps`` (``discovered``, ``delivered_ids``, budget di contesto) si
    aggiorna senza ``await`` fra lettura e scrittura, quindi i Discovery concorrenti non si
    pestano i piedi.
    """
    if not requests:
        return []
    semaphore = asyncio.Semaphore(max(1, int(max_parallel)))

    async def _one(request: SubAgentRequest):
        async with semaphore:
            return await run_discovery(request=request, deps=deps, usage=usage, model=model)

    settled = await asyncio.gather(*[_one(request) for request in requests], return_exceptions=True)
    outcomes = []
    for res in settled:
        if isinstance(res, Exception):
            logger.warning(f"[discovery] subtask failed: {res!r}")
            outcomes.append(DiscoveryUnanswerable(reason=f"subtask failed: {res}"))
        else:
            outcomes.append(res)
    return outcomes


def resolve_document_refs(deps: AgenticDeps, document_ids: list[str]) -> list[DocumentRef]:
    """Risolve gli id citati dall'orchestratore in ``DocumentRef`` (per l'evento SSE DOCUMENT).

    Un documento che il turno non ha trovato, ma che sta nella lista delle fonti della
    conversazione (un seguito senza ricerca), prende titolo e url dalla lista.
    """
    refs: list[DocumentRef] = []
    seen: set[str] = set()
    for doc_id in document_ids:
        if doc_id in seen:
            continue
        seen.add(doc_id)
        rec = deps.discovered.get(doc_id) or next(
            (source for source in deps.sources.values() if source["document_id"] == doc_id), {}
        )
        refs.append(
            DocumentRef(
                document_id=doc_id,
                title=rec.get("title"),
                url=rec.get("url"),
                score=rec.get("score"),
                domain=rec.get("domain"),
            )
        )
    return refs
