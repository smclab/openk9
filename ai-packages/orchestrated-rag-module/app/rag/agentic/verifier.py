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
Verifier opzionale (Blocco 1) — gate finale sull'output dell'orchestratore.

Implementato come agent LLM che valuta ``OrchestratorOutput`` e ritorna ``VerificationOk`` oppure
``VerificationFailed(reason, unsupported_claims, missing_items)``. Gira sulla risposta gia'
consegnata (``orchestrator.verify_after_answer``, #2784): se ``VerificationFailed``, un solo altro
giro dell'orchestratore con le istruzioni di riparazione (cambiare numero, cercare o togliere ogni
frase non sostenuta, aggiungere gli elementi mancanti), consegnato come risposta sostitutiva.
Attivo solo con flag ``enable_verifier``.

Il Verifier controlla le citazioni (#2781): prima :func:`citation_checks` nel codice, poi due
richieste al modello, in parallelo. La prima dice, frase per frase, se la sostiene la fonte citata,
un'altra fonte consegnata o nessuna; la seconda, nelle domande a elenco quali elementi mancano, e se
un «non ho trovato» e' falso. Giudica sugli stessi
documenti consegnati all'orchestratore (``deps.delivered_ids``), con il testo che ha letto
(``citations.deliver``), piu' le fonti citate consegnate in un turno prima, con il testo salvato
nella lista delle fonti.

Il Verifier non ha memoria (#2783): riceve solo la domanda e la risposta del turno, non la
conversazione. Una frase che ripete una risposta precedente si giudica come le altre, e il prompt
non cresce con i turni. Il verdetto finale resta nella history dell'orchestratore
(``orchestrator.history_with_verdict``).
"""

import asyncio
import re

from pydantic_ai import Agent

from app.rag.agentic import citations
from app.rag.agentic.contracts import (
    OrchestratorOutput,
    VerificationFailed,
    VerificationOk,
    VerifierOutput,
)
from app.rag.agentic.deps import AgenticDeps
from app.utils.logger import get_logger

logger = get_logger(__name__)

VERIFIER_SYSTEM_PROMPT = """You are a Verifier for a document RAG system. You are given a user
question, a proposed answer, the source numbers the answer cites with its [n] markers, the findings
of automatic checks on its citations, and the full content of the documents the answer was written
from and of the sources it cites from earlier answers, each with its source number.

Your job is to check the citations of the answer, sentence by sentence. Whether a list is complete
and whether a "not found" is true is checked apart: do not judge them here.

- A sentence that ends with the marker [n] must be supported by source n: source n states it, or
  it follows directly from source n (counting the items of a list, adding up figures, combining
  two statements). A sentence without a marker must be supported by any of the documents.
- When the cited source does not support a sentence but another of the documents does, the fix is
  to change the number: report it with action "cite" and the number of that document in `source`.
- When the documents disagree, an answer that reports the different versions is supported: that is
  the correct way to handle a conflict, not an error.
- Judge only against the documents. Do not use your own knowledge: do not reject a date because it
  looks in the future, or a fact because you believe it is different.
- An automatic finding means that the code did not find a figure or a name of the sentence in the
  source it cites, or that the sentence cites a number that is no source. It is a hint, not a
  verdict: check the sentence against the documents yourself.
- A statement that the documents do not cover something ("the documents do not mention the
  part-time case", or an answer that says they do not answer the question) needs no source: no
  document can state that something is missing. Approve it here.
- Cited source numbers must be among the provided documents.

Return VerificationOk when every sentence is supported by the source it cites.

Otherwise return VerificationFailed with a short `reason`, and in `unsupported_claims` every
sentence that its source does not support, quoted as written, each with an action:
- "cite" when another of the documents supports it, with that number in `source`;
- "search" when the documents simply do not mention it (another search may find it);
- "remove" when the documents contradict it, or it cannot come from documents at all."""

COMPLETENESS_SYSTEM_PROMPT = """You are a Verifier for a document RAG system. You are given a user
question, a proposed answer, and the full content of the documents the answer was written from,
each with its source number.

Your job is to check two things only, against the documents:

- When the question asks for a list (kinds, cases, items, steps, courses, requirements), report in
  `missing_items` every item that the documents contain and the answer leaves out, each with its
  source number. Read every document to the end: an item may be anywhere in it.
- When the answer says that the documents do not cover something ("the documents do not mention
  the duration", "I could not find who it is for", or that they do not answer the question), look
  for it in every document. If one of them covers it, report that sentence in `unsupported_claims`,
  quoted as written, with action "remove", and in `missing_items` what the documents say, with its
  source number. If none covers it, the statement is correct.

Do not judge whether the other sentences are supported: that is checked apart. Judge only against
the documents, not with your own knowledge.

Return VerificationOk when no item of a list is missing and the answer does not deny what the
documents say. Otherwise return VerificationFailed with a short `reason`."""


def build_verifier_agent(model, system_prompt: str = VERIFIER_SYSTEM_PROMPT) -> Agent:
    return Agent(
        model,
        name="verifier",
        output_type=[VerificationOk, VerificationFailed],
        deps_type=AgenticDeps,
        system_prompt=system_prompt,
        # un giudizio, non una generazione: stessa risposta, stesso verdetto
        model_settings={"temperature": 0},
    )


def _cited_sources(deps: AgenticDeps, output: OrchestratorOutput) -> str:
    """Le fonti che la risposta cita, con i marcatori ``[n]`` o in ``used_sources``, come le
    sceglie ``cited_refs``: le stesse che vede l'utente."""
    cited = set(citations.cited_numbers(deps, output)[0])
    return ", ".join(f"[{n}]" for n in sorted(cited & deps.sources.keys())) or "none"


#: Le frasi della risposta: un punto seguito da uno spazio o un a capo chiude la frase, non il
#: punto di una cifra (1.000).
SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")
FIGURE = re.compile(r"\d+(?:[.,]\d+)*")
WORD = re.compile(r"[^\W\d_][\w'’-]*")


def citation_checks(deps: AgenticDeps, message: str) -> list[str]:
    """I controlli sulle citazioni fatti nel codice, senza modello: ogni numero citato e' una fonte
    della conversazione, e le cifre e i nomi propri di una frase (le parole maiuscole dopo la
    prima) compaiono nel testo della fonte che cita. Una frase che non li supera arriva al giudizio
    con la segnalazione; una fonte senza testo consegnato non si controlla."""
    findings = []
    for sentence in SENTENCE_END.split(message or ""):
        numbers = [int(n) for n in citations.MARKER.findall(sentence)]
        if not numbers:
            continue
        unknown = [n for n in numbers if n not in deps.sources]
        if unknown:
            findings.append(
                f'"{sentence}" - ' + ", ".join(f"[{n}]" for n in unknown) + " is not a source"
            )
        known = [n for n in dict.fromkeys(numbers) if n in deps.sources]
        text = "\n".join(deps.sources[n].get("text") or "" for n in known)
        if not known or not text:
            continue
        body = citations.MARKER.sub("", sentence)
        figures = [
            f for f in FIGURE.findall(body) if not re.search(rf"(?<!\d){re.escape(f)}(?!\d)", text)
        ]
        names = [
            w
            for w in WORD.findall(body)[1:]
            if w[0].isupper() and w.casefold() not in text.casefold()
        ]
        missing = list(dict.fromkeys(figures + names))
        if missing:
            cited = ", ".join(f"[{n}]" for n in known)
            findings.append(f'"{sentence}" - not in source {cited}: ' + ", ".join(missing))
    return findings


def _render_documents(deps: AgenticDeps, output: OrchestratorOutput) -> str:
    """I documenti consegnati all'orchestratore, con il testo esatto che ha letto: il Verifier
    deve giudicare sullo stesso contesto da cui la risposta e' stata scritta, non su un estratto
    ne' sui chunk che il Discovery ha trovato senza sceglierli. Poi le fonti che la risposta cita
    e che un turno prima ha consegnato, con il testo salvato nella lista delle fonti (una fonte
    della history di un utente anonimo non ce l'ha). Ognuna con il suo numero di fonte, quello dei
    marcatori e di ``used_sources``, e il titolo, non con l'id."""
    number_of = {source["document_id"]: n for n, source in deps.sources.items()}
    delivered = [number_of[doc_id] for doc_id in deps.delivered_ids if doc_id in number_of]
    cited = set(citations.cited_numbers(deps, output)[0])
    earlier = sorted((cited & deps.sources.keys()) - set(delivered))
    lines = []
    for n in delivered + earlier:
        source = deps.sources[n]
        lines.append(
            f"[source {n}] {source.get('title') or ''}\n"
            f"{source.get('text') or '(text not available)'}"
        )
    return "\n\n".join(lines) if lines else "(no documents available)"


def _render_findings(findings: list[str]) -> str:
    if not findings:
        return "Automatic checks: none"
    return "Automatic checks:\n" + "\n".join(f"- {finding}" for finding in findings)


async def verify(
    *,
    output: OrchestratorOutput,
    deps: AgenticDeps,
    usage=None,
    model=None,
) -> VerifierOutput:
    """Esegue il Verifier sull'output dell'orchestratore. ``usage`` per il conteggio cumulativo.

    Due richieste al modello, in parallelo: le citazioni frase per frase, e la completezza, cioe'
    gli elementi mancanti di un elenco e i «non ho trovato» falsi. Con un solo giudizio per tutto
    un modello piccolo (gpt-4.1-mini) controllava solo le citazioni. I due verdetti diventano uno.
    """
    model = model or deps.orchestrator_model
    question = f"User question:\n{deps.question}\n\nProposed answer:\n{output.message}\n\n"
    documents = f"Documents:\n{_render_documents(deps, output)}"
    citations_prompt = (
        question
        + f"Cited sources: {_cited_sources(deps, output)}\n\n"
        + f"{_render_findings(citation_checks(deps, output.message))}\n\n"
        + documents
    )
    logger.debug(f"[verifier] verifica risposta per q={deps.question!r}")
    completeness = build_verifier_agent(model, COMPLETENESS_SYSTEM_PROMPT)
    cited, complete = await asyncio.gather(
        _judge(build_verifier_agent(model), citations_prompt, deps, usage),
        _judge(completeness, question + documents, deps, usage),
    )
    verdict = _merge(cited, complete)
    failed = isinstance(verdict, VerificationFailed)
    # The verdict at INFO, the text of the claims only at DEBUG.
    logger.info(
        f"[verifier] verdetto={'FAILED' if failed else 'OK'}"
        f" citazioni={_outcome(cited)} completezza={_outcome(complete)}"
        + (
            f" unsupported_claims={len(verdict.unsupported_claims)}"
            f" missing_items={len(verdict.missing_items)}"
            if failed
            else ""
        )
    )
    if failed:
        logger.debug(
            f"[verifier] reason={verdict.reason!r} claims="
            + str([(c.action, c.claim) for c in verdict.unsupported_claims])
        )
    return verdict


async def _judge(agent: Agent, prompt: str, deps: AgenticDeps, usage) -> VerifierOutput:
    result = await agent.run(prompt, deps=deps, usage=usage, conversation_id=deps.chat_id)
    return result.output


def _outcome(verdict: VerifierOutput) -> str:
    return "FAILED" if isinstance(verdict, VerificationFailed) else "OK"


def _merge(*verdicts: VerifierOutput) -> VerifierOutput:
    """Un verdetto solo: approvata se tutti approvano, altrimenti bocciata con i motivi, le frasi
    da correggere e gli elementi mancanti di tutti."""
    failed = [v for v in verdicts if isinstance(v, VerificationFailed)]
    if not failed:
        return VerificationOk()
    return VerificationFailed(
        reason="; ".join(v.reason for v in failed),
        unsupported_claims=[claim for v in failed for claim in v.unsupported_claims],
        missing_items=[item for v in failed for item in v.missing_items],
    )
