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
Orchestratore (Agent PydanticAI): sostituisce la catena fissa ``rag_router -> retriever ->
llm_response`` di agentic-rag-module.

- delega = tool ``discover`` che fa ``await run_discovery(..., usage=ctx.usage)`` (agent
  delegation, conteggio cumulativo delle richieste);
- tetto alle richieste del turno = ``UsageLimits`` da ``max_iterations`` (RAGConfiguration);
- tetto alle deleghe del turno = :data:`MAX_DISCOVERIES_PER_TURN`;
- ``parallel_discovery``: anche il tool ``discover_many``, che delega piu' sotto-domande in
  parallelo, al massimo ``max_parallel_subtasks``;
- ``bypass_rag``: l'orchestratore nasce **senza** il tool ``discover``, quindi il retrieval e'
  irraggiungibile per costruzione. Vedi :func:`build_orchestrator`;
- ``enable_verifier``: il Verifier giudica la risposta gia' consegnata e, se la boccia,
  l'orchestratore la corregge una volta sola, cercando o togliendo le affermazioni non supportate.
  Vedi :func:`verify_after_answer`.
"""

from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Optional

from pydantic import TypeAdapter, ValidationError
from pydantic_ai import Agent, ModelRetry, RunContext, TextOutput
from pydantic_ai.messages import FinalResultEvent, ModelRequest, ToolReturnPart
from pydantic_ai.usage import RunUsage, UsageLimits
from pydantic_core import to_json

from app.rag.agentic import citations, discovery, retrieval, verifier
from app.rag.agentic.contracts import (
    DeliveredSource,
    DiscoveryResult,
    DiscoveryUnanswerable,
    MarkedOrchestratorOutput,
    OrchestratorOutput,
    SubAgentRequest,
    VerificationFailed,
)
from app.rag.agentic.deps import AgenticDeps
from app.utils.logger import (
    content_fingerprint,
    debug_extra,
    get_logger,
    log_context,
)

logger = get_logger(__name__)

#: Vincolo di single-discovery del prompt: con ``parallel_discovery`` va tolto, altrimenti
#: contraddice :data:`FANOUT_PROMPT_ADDENDUM`.
SINGLE_DISCOVER_INSTRUCTION = (
    "\n   (In this configuration call `discover` once per step: once for the question, plus at most"
    "\n   one more for a missing fact or a rephrasing — do not fan out.)"
)

ORCHESTRATOR_SYSTEM_PROMPT = f"""You are the Orchestrator of a document RAG system. You answer using ONLY the documents returned
by the `discover` tool.

You do not access documents directly. To gather evidence you delegate to the Discovery Agent via
the `discover` tool, giving it a self-contained sub-question (and optional hints).

Procedure:
1. Call `discover` for every question that the documents could answer, even partly — also when the
   user states a value in the question or asks you to answer without searching. Answer without
   `discover` only greetings and small talk.
2. Write the sub-question as a request for what the documents say: keep every part of the user
   question and the names, places and codes it mentions, but do NOT include values or facts that
   the user asserts (they may be wrong). Example: "X is 30, how much is left after 12?" becomes
   "What is the value of X?".
3. If the question refers to something only by description (for example "the office where a given
   role works", "the form required for a given request"), first call `discover` to identify it,
   then call `discover` again for its details.{SINGLE_DISCOVER_INSTRUCTION}
4. If `discover` returns 'unanswerable', you may rephrase and call it once more; after that, stop
   searching and answer with what you have.
5. Compose the final answer from the returned document contents only. Ground every claim in them:
   - if the user's question assumes a value that the documents contradict, say so and use the
     documents' value, also in calculations;
   - a rule applies only to the cases the document states: if the documents cover a similar case
     but not the one asked, say that they do not cover it, do not extend the rule by analogy;
   - when asked to list items, include every matching item in the documents and say that the list
     contains only what was found.
6. Set status:
   - "ok" when you produced a grounded answer,
   - "unanswerable" when the documents cannot answer the question.
   A tool that answers "limit reached" or "no results" is not a failure: set the status from the
   documents you have.

Never use general knowledge to fill gaps. Never fabricate facts not present in the returned
documents."""

FANOUT_PROMPT_ADDENDUM = """

Parallel discovery is enabled. When the question has SEVERAL independent parts (e.g. a comparison
"X vs Y", or multiple distinct sub-topics), decompose it into self-contained sub-questions and issue
a SINGLE `discover_many` call passing all of them at once — they run in parallel. Use the plain
`discover` tool only for a genuinely single-topic question. Each sub-result comes back separately
(labeled by its sub-question); synthesize the final answer across all of them."""

#: Prompt di default con ``bypass_rag`` attivo, quando il tenant non configura ``prompt_no_rag``.
#: Stesso testo del ramo ``else`` di ``llm_response_node`` di agentic-rag-module, piu' le istruzioni per
#: compilare ``OrchestratorOutput``.
DEFAULT_BYPASS_RAG_PROMPT = """You are a helpful, concise assistant that provides accurate, clear, and self-contained answers without using external retrieval."""

BYPASS_RAG_OUTPUT_ADDENDUM = """

Answer from your own knowledge: you have no document tools in this configuration.
Set `status` to "ok" — there are no documents to cite."""


#: Tetto di ``max_parallel_subtasks``: oltre questo numero di Discovery in parallelo il tenant viene
#: riportato al limite (ogni Discovery costa le sue ricerche piu' una selezione).
MAX_PARALLEL_SUBTASKS_LIMIT = 4

#: Sotto-domande delegate al Discovery per turno, ``discover`` e ``discover_many`` insieme: senza
#: ``max_iterations`` non c'e' ``UsageLimits``, e ogni Discovery costa fino a
#: ``discovery.MAX_RETRIEVER_CALLS`` ricerche piu' una selezione. Sei coprono un fan-out pieno
#: (:data:`MAX_PARALLEL_SUBTASKS_LIMIT`) piu' due deleghe di riparazione.
MAX_DISCOVERIES_PER_TURN = 6

#: Risposta del tool di delega a budget esaurito: l'orchestratore chiude con cio' che ha.
DISCOVERY_LIMIT_REACHED = (
    "Discovery limit reached for this turn: no more searches. Compose the final answer from the "
    "documents already returned, and say what could not be found."
)


def verifier_enabled(rag_configuration: dict) -> bool:
    """Whether the Verifier judges the answer: only with retrieval, since without documents
    it would reject every answer."""
    return bool(rag_configuration.get("enable_verifier")) and not rag_configuration.get(
        "bypass_rag"
    )


def answer_to_verify(output: OrchestratorOutput, deps: AgenticDeps) -> bool:
    """Se il Verifier giudica la risposta: una risposta "ok" sempre; un "non ho trovato" solo con
    ``verify_unanswerable`` e un documento consegnato che potrebbe rispondere, perche' costa le
    richieste del Verifier."""
    return output.status == "ok" or (
        output.status == "unanswerable"
        and bool(deps.delivered_ids)
        and bool(deps.rag_configuration.get("verify_unanswerable"))
    )


def resolve_max_parallel_subtasks(rag_configuration: dict) -> int:
    """``max_parallel_subtasks`` del jsonConfig (default 3) limitato a ``1..4``. Un valore non
    numerico usa il default: e' configurazione scritta a mano, non deve far fallire il turno."""
    configured = rag_configuration.get("max_parallel_subtasks")
    if configured is None:
        return 3
    try:
        configured = int(configured)
    except (TypeError, ValueError):
        logger.warning(f"[orchestrator] max_parallel_subtasks={configured!r} non numerico: uso 3")
        return 3
    resolved = min(max(configured, 1), MAX_PARALLEL_SUBTASKS_LIMIT)
    if resolved != configured:
        logger.warning(
            f"[orchestrator] max_parallel_subtasks={configured} fuori da "
            f"1..{MAX_PARALLEL_SUBTASKS_LIMIT}: uso {resolved}"
        )
    return resolved


def build_usage_limits(rag_configuration: dict) -> Optional[UsageLimits]:
    """``max_iterations`` (jsonConfig) -> ``UsageLimits``, un tetto alle richieste LLM del turno.

    Il tetto deve coprire, per ogni tentativo (1 + retry di self-correction), la delega al
    Discovery (ricerche e selezione, che condividono ``ctx.usage`` con l'orchestratore), le due
    richieste dell'orchestratore (delegare e comporre) e, se attivo, il Verifier. Ogni tentativo
    puo' delegare di nuovo: la riparazione dopo un rifiuto del Verifier cerca le affermazioni non
    supportate. Troppo stretto farebbe scattare ``UsageLimitExceeded`` gia' sul percorso felice;
    resta comunque un tetto anti-runaway. Con ``parallel_discovery`` un solo giro puo' delegare
    fino a ``max_parallel_subtasks`` Discovery, quindi il tetto cresce con il fan-out.
    """
    max_iterations = rag_configuration.get("max_iterations")
    if not max_iterations:
        return None
    attempts = int(max_iterations) + 1  # tentativo iniziale + retry
    per_discovery = discovery.MAX_RETRIEVER_CALLS + 1  # ricerche + 1 selezione id
    if rag_configuration.get("parallel_discovery"):
        per_discovery *= resolve_max_parallel_subtasks(rag_configuration)
    per_orchestrator = 2  # 1 richiesta per delegare + 1 per comporre
    per_verifier = 1 if verifier_enabled(rag_configuration) else 0
    request_limit = attempts * (per_discovery + per_orchestrator + per_verifier) + 2  # + margine
    return UsageLimits(request_limit=request_limit)


def _serialize_discovery(outcome, deps: AgenticDeps) -> str:
    """Esito Discovery → testo per l'orchestratore (contenuto, niente score; design §4): un blocco
    per fonte, «Source [n] — Titolo (dominio)» e il testo con gli a capo veri, senza campi vuoti.
    Come dizionario arrivava al modello in JSON compatto, con escape e nomi dei campi ripetuti.
    Ogni documento prende il suo numero di fonte qui, alla consegna: con ``discover_many`` gli
    esiti si serializzano nell'ordine delle sotto-domande, quindi anche i numeri. Niente id del
    documento: il modello cita con il numero, e un id lungo davanti finiva copiato nel testo."""
    if isinstance(outcome, DiscoveryUnanswerable):
        return f"unanswerable: {outcome.reason}"
    assert isinstance(outcome, DiscoveryResult)
    return "\n\n".join(
        DeliveredSource(
            source=citations.deliver(deps, d.document_id, d.content),
            document_id=d.document_id,
            content=d.content,
            title=d.title,
            domain=d.domain,
        ).render()
        for d in outcome.documents
    )


def _build_system_prompt(
    *,
    bypass_rag: bool,
    prompt_no_rag: Optional[str],
    parallel_discovery: bool = False,
    retrieve_citations: bool = False,
    tenant_prompt: Optional[str] = None,
) -> str:
    """System prompt dell'orchestratore. Con ``bypass_rag`` non ci sono tool, quindi il prompt di
    default (che istruisce a chiamare ``discover``) non va usato; ``prompt_no_rag`` ha gia' le
    istruzioni del tenant. Altrimenti ``tenant_prompt`` si aggiunge in coda."""
    if bypass_rag:
        return (prompt_no_rag or DEFAULT_BYPASS_RAG_PROMPT) + BYPASS_RAG_OUTPUT_ADDENDUM
    prompt = ORCHESTRATOR_SYSTEM_PROMPT
    if parallel_discovery:
        prompt = prompt.replace(SINGLE_DISCOVER_INSTRUCTION, "") + FANOUT_PROMPT_ADDENDUM
    return (
        prompt
        + citations.instructions(retrieve_citations)
        + discovery.tenant_instructions(tenant_prompt)
    )


def repair_instructions(verdict: VerificationFailed) -> str:
    """Rifiuto del Verifier → messaggio di riprova per l'orchestratore: il verdetto frase per
    frase, cioe' cosa fare di ogni frase non sostenuta dalla fonte che cita, e gli elementi
    mancanti di un elenco, invece del solo motivo (con il quale riscriveva la stessa risposta)."""
    lines = [f"The verifier rejected your answer: {verdict.reason}"]
    if verdict.unsupported_claims:
        lines.append("Unsupported claims and how to repair them:")
        for item in verdict.unsupported_claims:
            if item.action == "cite" and item.source is not None:
                wrong = [n for n in citations.MARKER.findall(item.claim) if int(n) != item.source]
                instead = f" instead of {', '.join(f'[{n}]' for n in wrong)}" if wrong else ""
                lines.append(
                    f'- "{item.claim}": source [{item.source}] supports it: '
                    f"cite [{item.source}]{instead}."
                )
            elif item.action in ("search", "cite"):
                lines.append(
                    f'- "{item.claim}": call `discover` with a sub-question targeted at this '
                    "claim; keep it only if the new documents support it, otherwise remove it."
                )
            else:
                lines.append(f'- "{item.claim}": remove it from the answer.')
    if verdict.missing_items:
        lines.append(
            "Items of the documents the answer leaves out: add them, each with its source number:"
        )
        lines.extend(f"- {item}" for item in verdict.missing_items)
    lines.append(
        "Do not repeat an unsupported claim without new supporting documents. "
        "Then return the corrected answer."
    )
    return "\n".join(lines)


def with_repair_claims(deps: AgenticDeps, request: SubAgentRequest) -> SubAgentRequest:
    """Delega dopo un rifiuto del Verifier: le frasi da cercare arrivano al Discovery negli
    ``hints``, dal codice, invece che solo nella riformulazione del modello, spesso piu' vaga."""
    if not deps.repair_claims:
        return request
    claims = "\n".join(f'- "{claim}"' for claim in deps.repair_claims)
    hints = (
        f"{request.hints}\n" if request.hints else ""
    ) + f"Look for passages that state or contradict these claims of the answer:\n{claims}"
    return request.model_copy(update={"hints": hints})


#: Temperatura 0: la scelta di cosa delegare deve essere stabile fra richieste uguali.
ORCHESTRATOR_SETTINGS = {"temperature": 0}

#: Con il fan-out il parallelismo passa solo da ``discover_many``, dove vale il tetto
#: ``max_parallel_subtasks``: piu' ``discover`` nella stessa risposta del modello lo aggirerebbero.
FANOUT_ORCHESTRATOR_SETTINGS = {**ORCHESTRATOR_SETTINGS, "parallel_tool_calls": False}

#: Nota per l'orchestratore quando ``discover_many`` scarta delle sotto-domande oltre
#: ``max_parallel_subtasks`` e il turno ha ancora deleghe: il limite e' sui Discovery contemporanei,
#: quindi le scartate vanno cercate con la chiamata successiva. Chiedere di dirle "non coperte"
#: faceva rispondere al modello che i documenti non le contengono.
DROPPED_SUBTASKS_NOTE = (
    "These sub-questions were NOT searched yet: only a limited number of searches run at once. "
    "Search them with another call before composing the answer. Do not answer them from your own "
    "knowledge."
)

#: Nota quando le sotto-domande scartate non possono piu' essere cercate: il tetto di deleghe del
#: turno e' esaurito. La risposta deve distinguere "non cercato" da "non trovato nei documenti".
SUBTASKS_OVER_BUDGET_NOTE = (
    "These sub-questions were NOT searched: the search limit of this turn is reached. In the "
    "answer, say that these parts were not searched; do not say that the documents lack them, "
    "and do not answer them from your own knowledge."
)


def build_orchestrator(
    model,
    *,
    retries: int = 1,
    parallel_discovery: bool = False,
    max_parallel_subtasks: int = 3,
    bypass_rag: bool = False,
    prompt_no_rag: Optional[str] = None,
    retrieve_citations: bool = False,
    tenant_prompt: Optional[str] = None,
) -> Agent:
    """Crea l'Agent orchestratore con il tool di delega ``discover``. ``retries`` limita i
    tentativi di un output non valido, oltre a ``UsageLimits``.

    Anche una risposta in testo e' una risposta valida (:func:`_text_answer`).

    Con ``parallel_discovery`` registra anche ``discover_many``, che delega fino a
    ``max_parallel_subtasks`` sotto-domande in parallelo, e aggiunge al prompt le istruzioni di
    decomposizione.

    Con ``bypass_rag`` NESSUN tool di delega viene registrato: il retrieval e' irraggiungibile per
    costruzione (piu' forte di agentic-rag-module, dove ``rag_router_node`` forzava
    ``use_rag=False`` ma la catena restava capace di recuperare). Il system prompt diventa
    ``prompt_no_rag`` del tenant, o :data:`DEFAULT_BYPASS_RAG_PROMPT`, perche' quello di default
    istruirebbe il modello a chiamare un tool inesistente. Il Verifier, che gira dopo la risposta,
    resta spento (:func:`verifier_enabled`): giudica il grounding sui documenti consegnati, che
    senza retrieval non ci sono, quindi boccerebbe sempre.
    """
    structured = MarkedOrchestratorOutput if retrieve_citations else OrchestratorOutput
    agent = Agent(
        model,
        name="orchestrator",
        # anche il testo: Ollama non ha tool_choice, e il modello risponde spesso in testo
        output_type=[structured, TextOutput(_text_answer)],
        deps_type=AgenticDeps,
        # instructions e non system prompt: arrivano a ogni turno, anche con una cronologia che
        # non ha il prompt (un turno con la sola immagine, la cronologia mandata dal client)
        instructions=_build_system_prompt(
            bypass_rag=bypass_rag,
            prompt_no_rag=prompt_no_rag,
            parallel_discovery=parallel_discovery,
            retrieve_citations=retrieve_citations,
            tenant_prompt=tenant_prompt,
        ),
        retries=retries,
        model_settings=(
            FANOUT_ORCHESTRATOR_SETTINGS if parallel_discovery else ORCHESTRATOR_SETTINGS
        ),
    )

    if bypass_rag:
        logger.debug("[orchestrator] bypass_rag=True -> nessun tool di delega registrato")
        return agent

    @agent.tool
    async def discover(ctx: RunContext[AgenticDeps], request: SubAgentRequest):
        """Delega una sotto-domanda al Discovery Agent (agent delegation)."""
        if ctx.deps.discoveries_run >= MAX_DISCOVERIES_PER_TURN:
            logger.info(f"[orchestrator] discover: budget di {MAX_DISCOVERIES_PER_TURN} esaurito")
            return DISCOVERY_LIMIT_REACHED
        ctx.deps.discoveries_run += 1
        ctx.deps.emit_status("discovering")
        request = with_repair_claims(ctx.deps, request)
        _log_delegation(ctx.deps, request)
        outcome = await discovery.run_discovery(
            request=request,
            deps=ctx.deps,
            usage=ctx.usage,  # conteggio cumulativo condiviso
        )
        return _serialize_discovery(outcome, ctx.deps)

    if parallel_discovery:

        @agent.tool
        async def discover_many(ctx: RunContext[AgenticDeps], requests: list[SubAgentRequest]):
            """Delega piu' sotto-domande indipendenti in PARALLELO (fan-out). Ritorna gli esiti
            separati, uno per sotto-domanda."""
            budget = MAX_DISCOVERIES_PER_TURN - ctx.deps.discoveries_run
            if budget <= 0:
                logger.info(
                    f"[orchestrator] discover_many: budget di {MAX_DISCOVERIES_PER_TURN} esaurito"
                )
                return DISCOVERY_LIMIT_REACHED
            capped = [
                with_repair_claims(ctx.deps, request)
                for request in requests[: min(max_parallel_subtasks, budget)]
            ]
            dropped = [request.question for request in requests[len(capped) :]]
            ctx.deps.discoveries_run += len(capped)
            ctx.deps.emit_status("discovering")
            for request in capped:
                _log_delegation(ctx.deps, request)
            if dropped:
                logger.info(
                    f"[orchestrator] discover_many: {len(dropped)} sotto-domande scartate "
                    f"(max_parallel_subtasks={max_parallel_subtasks}, budget={budget})"
                )
            outcomes = await discovery.run_parallel_discovery(
                requests=capped,
                deps=ctx.deps,
                usage=ctx.usage,  # conteggio cumulativo condiviso
                max_parallel=max_parallel_subtasks,
            )
            subtasks = [
                f"Sub-question: {request.question}\n{_serialize_discovery(outcome, ctx.deps)}"
                for request, outcome in zip(capped, outcomes)
            ]
            if dropped:
                budget_left = budget - len(capped) > 0
                subtasks.append(
                    "Not searched:\n"
                    + "\n".join(f"- {question}" for question in dropped)
                    + f"\n{DROPPED_SUBTASKS_NOTE if budget_left else SUBTASKS_OVER_BUDGET_NOTE}"
                )
            return "\n\n".join(subtasks)

    return agent


_ORCHESTRATOR_OUTPUT = TypeAdapter(OrchestratorOutput)


def _text_answer(ctx: RunContext[AgenticDeps], text: str) -> OrchestratorOutput:
    """Risposta in testo invece che con ``final_result`` → ``OrchestratorOutput`` con status "ok".
    Con ``retrieve_citations`` le fonti vengono dai soli marcatori ``[n]``; senza, vengono da
    ``used_sources``, che un testo non ha: la risposta non ha fonti. Un testo che e' il
    JSON del formato si legge come risposta strutturata; un testo vuoto e' un errore. In streaming
    il testo arriva all'utente a risposta finita (:func:`_answer_pieces`)."""
    text = text.strip()
    if not text:
        raise ModelRetry("Empty answer: answer the question.")
    if text.startswith("{"):
        try:
            output = _ORCHESTRATOR_OUTPUT.validate_json(text)
        except ValidationError:
            pass
        else:
            _log_text_answer(ctx.deps, structured=True)
            return output
    _log_text_answer(ctx.deps, structured=False)
    return OrchestratorOutput(status="ok", message=text)


def _log_text_answer(deps: AgenticDeps, *, structured: bool) -> None:
    """La risposta e' arrivata in testo: nel log e, con ``deps.text_answer``, sullo span del
    turno. Le citazioni testuali viaggiano solo in ``citations``, che un testo semplice non ha."""
    deps.text_answer = True
    context = log_context(tenant_id=deps.tenant_id, user_id=deps.user_id, chat_id=deps.chat_id)
    kind = "JSON del formato" if structured else "testo semplice"
    logger.info(f"[orchestrator] risposta in testo libero ({kind}) {context}")
    if not structured and deps.llm_configuration.get("retrieve_citations"):
        logger.warning(
            "[orchestrator] risposta in testo libero: citazioni testuali (retrieve_citations) "
            f"perse {context}"
        )


#: Esiti del Verifier nell'evento VERIFICATION e nel turno salvato.
VERIFIED = "verified"
REJECTED = "rejected"
VERIFIER_ERROR = "verifier_error"


async def correct_answer(*, verdict: VerificationFailed, result, deps: AgenticDeps, model=None):
    """La correzione di una risposta bocciata: un nuovo giro dell'orchestratore, che riprende la
    run della risposta con le istruzioni di riparazione. Ritorna il ``result`` della correzione.
    Le frasi che il verdetto chiede di cercare vanno in ``deps.repair_claims``: le deleghe della
    correzione le portano al Discovery negli ``hints`` (:func:`with_repair_claims`)."""
    deps.repair_claims = [
        item.claim for item in verdict.unsupported_claims if item.action == "search"
    ]
    spent = RunUsage()
    try:
        return await _orchestrator_for(deps, model).run(
            repair_instructions(verdict),
            deps=deps,
            message_history=result.all_messages(),
            usage=spent,
            usage_limits=build_usage_limits(deps.rag_configuration),
        )
    finally:
        deps.usage.incr(spent)


async def verify_after_answer(
    *, output: OrchestratorOutput, result, deps: AgenticDeps, passes_guardrail
):
    """
    Il Verifier sulla risposta gia' consegnata (#2784). Se la boccia, una correzione sola, che
    passa da ``passes_guardrail`` (il guardrail d'uscita) e dal Verifier come la prima.

    Ritorna ``(output, result, esito, sostituita)``: la risposta che resta all'utente, la run che
    l'ha scritta, l'esito (``outcome`` e ``reason``, #2785) per l'evento VERIFICATION e per il
    turno salvato, e se la risposta e' la correzione. Una correzione bloccata dal guardrail lascia
    la prima risposta, bocciata con il suo motivo. Un Verifier guasto lascia la risposta che ha
    davanti, non verificata: l'utente la sta gia' leggendo.
    """
    verdict = await _verdict_or_error(output, deps)
    if verdict is None:
        return output, result, {"outcome": VERIFIER_ERROR, "reason": None}, False
    if not isinstance(verdict, VerificationFailed):
        return output, result, {"outcome": VERIFIED, "reason": None}, False
    rejected = {"outcome": REJECTED, "reason": verdict.reason}
    corrected = await correct_answer(verdict=verdict, result=result, deps=deps)
    if not await passes_guardrail(corrected.output.message):
        logger.warning("[orchestrator] verifier: correzione bloccata dal guardrail d'uscita")
        return output, result, rejected, False
    verdict = await _verdict_or_error(corrected.output, deps)
    if verdict is None:
        return corrected.output, corrected, {"outcome": VERIFIER_ERROR, "reason": None}, True
    if isinstance(verdict, VerificationFailed):
        logger.warning(
            "[orchestrator] verifier: anche la correzione e' bocciata, consegnata non verificata"
        )
        return corrected.output, corrected, {"outcome": REJECTED, "reason": verdict.reason}, True
    return corrected.output, corrected, {"outcome": VERIFIED, "reason": None}, True


async def _verdict_or_error(output: OrchestratorOutput, deps: AgenticDeps):
    """Il verdetto del Verifier, o ``None`` se il Verifier fallisce: la risposta e' gia'
    consegnata, e un errore dopo il testo la toglierebbe all'utente."""
    try:
        return await verifier.verify(output=output, deps=deps, usage=deps.usage)
    except Exception as e:  # noqa: BLE001
        context = log_context(tenant_id=deps.tenant_id, user_id=deps.user_id, chat_id=deps.chat_id)
        logger.warning(
            f"[orchestrator] verifier fallito, risposta non verificata: {e!r} {context}",
            exc_info=True,
        )
        return None


def history_with_verdict(messages: list, verification: Optional[dict]) -> list:
    """La history del turno da salvare, con il verdetto finale del Verifier (``verification`` di
    :func:`verify_after_answer`) accanto alla risposta che resta all'utente: il ritorno del tool di
    output, che chiude la run, diventa ``Final result processed. Verifier: approved`` (o
    ``rejected: motivo``). Il Verifier non ha memoria dei turni prima: chi sa che una risposta
    passata era bocciata e' l'orchestratore. Senza verdetto (Verifier spento o guasto) la history
    resta com'e'."""
    outcome = (verification or {}).get("outcome")
    if outcome == VERIFIED:
        verdict = "approved"
    elif outcome == REJECTED:
        verdict = f"rejected: {verification['reason']}"
    else:
        return messages
    if not messages or not isinstance(messages[-1], ModelRequest):
        return messages
    last = messages[-1]
    parts = [
        replace(part, content=f"{part.content} Verifier: {verdict}")
        if isinstance(part, ToolReturnPart)
        else part
        for part in last.parts
    ]
    return [*messages[:-1], replace(last, parts=parts)]


def _log_delegation(deps: AgenticDeps, request: SubAgentRequest) -> None:
    """Una delega al Discovery: cosa l'orchestratore ha chiesto decide cosa viene cercato, ma e'
    testo derivato dalla domanda, quindi sopra DEBUG resta un'impronta."""
    context = log_context(tenant_id=deps.tenant_id, user_id=deps.user_id, chat_id=deps.chat_id)
    logger.info(
        f"[orchestrator] discover {content_fingerprint('sub_question', request.question)} "
        f"{content_fingerprint('hints', request.hints)} "
        f"discoveries={deps.discoveries_run}/{MAX_DISCOVERIES_PER_TURN} {context}"
        + debug_extra(logger, sub_question=request.question, hints=request.hints)
    )


class OrchestratorStream:
    """Handle ceduto da :func:`stream_orchestrator`.

    ``deltas()`` cede i frammenti *nuovi* del campo ``message`` man mano che il provider li manda
    (:func:`_answer_pieces`). A stream esaurito ``output``, ``refs`` e ``result`` sono popolati,
    come li restituirebbe :func:`run_orchestrator`.
    """

    def __init__(self, run, first, pieces, deps: AgenticDeps):
        self._run = run
        self._first = first
        self._pieces = pieces
        self._deps = deps
        self.output = None
        self.refs: list = []
        self.result = None

    async def deltas(self):
        """Frammenti incrementali di ``message``."""
        if self._first:
            yield self._first
        async for piece in self._pieces:
            yield piece

    async def finalize(self):
        """Da chiamare a delta esauriti: risolve output finale e ``DocumentRef``."""
        self.result = self._run.result
        self.output = self.result.output
        self.refs = citations.cited_refs(self._deps, self.output)
        return self.output, self.refs, self.result


async def _answer_pieces(run):
    """I pezzi della risposta di ``run`` (un ``agent.iter``), mentre il modello la scrive.

    Il ``message`` di ``final_result`` esce man mano (partial validation di PydanticAI sul JSON
    incompleto della tool-call di output). Una risposta in testo esce intera, a turno finito:
    solo alla fine di una risposta del modello si sa se il testo e' la risposta o un preambolo
    prima di una chiamata a ``discover``, e ``agent.iter`` lo decide come ``run``, con le tool
    call che hanno la precedenza sul testo. ``run_stream`` invece chiude il turno al primo testo.

    ``debounce_by=None`` (nessun raggruppamento) è una scelta misurata, non il default della
    libreria: col ritmo reale del provider (~4 char ogni 19 ms) un debounce a 20 ms dimezza le
    validazioni parziali ma ritarda il primo testo di ~19 ms, per risparmiare ~10 ms di CPU
    (~0,15 ms per validazione). Su una risposta lunga l'overhead totale resta di poche decine di
    ms distribuiti su secondi: la latenza del primo token vale più del risparmio.
    """
    streamed = False
    async for node in run:
        if not Agent.is_model_request_node(node):
            continue
        async with node.stream(run.ctx) as response:
            async for event in response:
                if isinstance(event, FinalResultEvent) and event.tool_name:
                    # il diff serve perché la partial validation cede l'oggetto *intero*
                    # ricostruito a ogni giro, non il pezzo nuovo
                    emitted = 0
                    async for partial in response.stream_output(debounce_by=None):
                        message = getattr(partial, "message", None) or ""
                        if len(message) > emitted:
                            yield message[emitted:]
                            emitted = len(message)
                    streamed = True
                    break
    if not streamed:
        yield run.result.output.message


def _orchestrator_for(deps: AgenticDeps, model=None) -> Agent:
    """L'orchestratore configurato dalla RAGConfiguration e dalla configurazione LLM del tenant."""
    cfg = deps.rag_configuration
    return build_orchestrator(
        model or deps.orchestrator_model,
        retries=int(cfg.get("max_iterations")) if cfg.get("max_iterations") else 1,
        parallel_discovery=bool(cfg.get("parallel_discovery")),
        max_parallel_subtasks=resolve_max_parallel_subtasks(cfg),
        bypass_rag=bool(cfg.get("bypass_rag")),
        prompt_no_rag=cfg.get("prompt_no_rag"),
        retrieve_citations=bool(deps.llm_configuration.get("retrieve_citations")),
        tenant_prompt=cfg.get("orchestrator_prompt"),
    )


def _count_prompt_tokens(deps: AgenticDeps, question: str, message_history) -> None:
    """Stima i token che l'orchestratore rilegge a ogni richiesta del turno (istruzioni, domanda,
    history) in ``deps.prompt_tokens``, da cui parte il budget di contesto del turno. Stessa stima
    del retrieval (``retrieval.TOKEN_SIZE``); la history si misura sul suo JSON, che conta per
    eccesso anche la struttura dei messaggi."""
    cfg = deps.rag_configuration
    instructions = _build_system_prompt(
        bypass_rag=bool(cfg.get("bypass_rag")),
        prompt_no_rag=cfg.get("prompt_no_rag"),
        parallel_discovery=bool(cfg.get("parallel_discovery")),
        retrieve_citations=bool(deps.llm_configuration.get("retrieve_citations")),
        tenant_prompt=cfg.get("orchestrator_prompt"),
    )
    chars = len(instructions) + len(question or "") + len(to_json(message_history or []))
    deps.prompt_tokens = chars / retrieval.TOKEN_SIZE


@asynccontextmanager
async def stream_orchestrator(
    *,
    question: str,
    deps: AgenticDeps,
    message_history=None,
    model=None,
):
    """Variante **streaming** di :func:`run_orchestrator`: cede un :class:`OrchestratorStream`.

    Il Verifier, se attivo, giudica la risposta dopo lo streaming: :func:`verify_after_answer`.

    L'handle esce quando c'e' il primo pezzo della risposta, cioe' a giro dei tool finito: come
    con ``run_stream``, le fasi del turno arrivano prima della risposta.
    """
    deps.question = question
    _count_prompt_tokens(deps, question, message_history)
    spent = RunUsage()
    try:
        async with _orchestrator_for(deps, model).iter(
            question,
            deps=deps,
            message_history=message_history,
            usage=spent,
            usage_limits=build_usage_limits(deps.rag_configuration),
            conversation_id=deps.chat_id,
        ) as run:
            pieces = _answer_pieces(run)
            try:
                first = await anext(pieces, None)
                yield OrchestratorStream(run, first, pieces, deps)
            finally:
                await pieces.aclose()
    finally:
        # also when the answer is cancelled before finalize or the run fails
        deps.usage.incr(spent)


async def run_orchestrator(
    *,
    question: str,
    deps: AgenticDeps,
    message_history=None,
    model=None,
):
    """
    Esegue l'orchestratore su una domanda utente.

    Ritorna ``(OrchestratorOutput, list[DocumentRef], result)``: il secondo elemento sono le fonti
    citate dai marcatori ``[n]`` della risposta (per gli eventi SSE SOURCES e DOCUMENT).
    ``message_history`` = history PydanticAI (ripresa conversazione). ``model`` override per i test.
    """
    deps.question = question
    _count_prompt_tokens(deps, question, message_history)
    # The Discovery shares the usage of the run: it is the whole bill of the orchestrator.
    # A usage of its own, not deps.usage, so that its request limit counts its own requests only;
    # added in a finally, so that a run stopped by its limit is billed too.
    spent = RunUsage()
    try:
        result = await _orchestrator_for(deps, model).run(
            question,
            deps=deps,
            message_history=message_history,
            usage=spent,
            usage_limits=build_usage_limits(deps.rag_configuration),
            conversation_id=deps.chat_id,
        )
    finally:
        deps.usage.incr(spent)
    output = result.output
    refs = citations.cited_refs(deps, output)
    logger.debug(
        f"[orchestrator] done status={output.status} refs={len(refs)}"
    )
    return output, refs, result
