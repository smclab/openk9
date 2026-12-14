---
id: gen-ai-features
title: Openk9 Chat with data features
---

# Openk9 Generative Search Documentation

This document describes the features and functionalities of the Openk9 product related to the use of generative artificial intelligence.

## Architecture and Features

The diagram illustrates how the Openk9 product has evolved by introducing new search functionalities based on:

- Generative artificial intelligence using Large Language Models (LLMs)  
- Semantic/vector search using vector databases (e.g., Opensearch) and data embeddings  
- Use of [Retrieval Augmented Generation (RAG)](https://en.wikipedia.org/wiki/Retrieval-augmented_generation)

By leveraging these tools, Openk9 enables generative search experiences of the *chat with your data* type.

The user asks questions, and the engine/assistant responds conversationally using relevant information retrieved from the knowledge base of documents indexed in Openk9.

The solution is agnostic with respect to:

- **LLMs used**: It can connect to proprietary or cloud-based services, or on-premises LLMs.  
- **Embedding models used**: It can connect to proprietary or cloud-based services, or on-premises models.

The new generative search functionalities inherit from the classic search engine features such as:

- Multilingual search  
- Single Sign-On (SSO) support  
- Search profiling using Keycloak as the identity manager  

**If the user is logged in and data profiling is enabled, conversational assistants will respond using only the information indexed in the knowledge base they have actual visibility into.**

The RAG component is implemented by:

- Using Opensearch as the search engine/vector database to retrieve information via textual match, vector search, or hybrid search  
- Using the [Langchain](https://python.langchain.com/docs/introduction/) library to develop services  
- Supporting result reranking mechanisms  
- Optionally storing user conversations  

## Implemented Experiences

Using the tools mentioned above, Openk9 implements different experiences with various purposes.

All the described experiences are accessible through **HEADLESS REST APIs**.  
The document includes the OpenAPI file with the Swagger documentation for the provided Openk9 services.

The following experiences are shown via dedicated interfaces implemented in the Openk9 suite and are available as frontend libraries, allowing rapid and efficient development of externally embeddable interfaces.

### Generative Widget on Search Engine

It’s possible to integrate a widget into a classic or semantic search experience that shows a short answer related to the search/question asked by the user, using the documents found by the engine as context.

This is a Q&A experience and does not implement a conversational approach.

It quickly provides the user with useful and relevant information.

An example follows.

### Conversational Virtual Assistant

Openk9 provides different interfaces that allow users to interact conversationally and with *memory* with the data indexed in the knowledge base.

The user can ask questions, and Openk9 responds:

- Conversationally  
- Keeping the history of the conversation and using query reformulation techniques  
- Displaying and citing the sources used to respond  
- Storing (for logged-in users) past chats and allowing users to resume conversations later  

#### Desktop Interface

The chatbot interface allows the user to interact conversationally and chat with the knowledge base data.

Additionally, when logged in, users can interact with the chat history to view, edit, or resume conversations.

The user can start a new conversation at any time via the appropriate CTA.

Example shown: conversation using data from the Italian Revenue Agency website.

#### Chatbot Interface

This chatbot interface enables conversational interaction with the knowledge base data.

It follows standard chatbot features and supports multilingual interaction.

Users can start a new conversation at any time via the CTA.

The welcome message can be customized, and new user messages can be added.

Example shown: conversation using data from the Italian Revenue Agency website.

## RAG Experience Configuration

All experiences can be configured from the admin panel.

A view of the RAG configuration area from the admin panel is shown.

In this area, prompting configurations for RAG and question reformulation can be managed.

Prompting allows you to constrain the conversational assistant to respond according to specific rules, helping avoid hallucinations, for example.

### Images to the model

With the rag types `CHAT_RAG` and `CHAT_RAG_TOOL` the conversational assistant
can show images to the chat model, when the model accepts them. Two keys of the
RAG configuration (jsonConfig) control it:

| Key | Default | Effect |
|-----|---------|--------|
| `query_image_to_llm` | `true` | The image the user attaches to the question goes to the model |
| `source_images_to_llm` | `true` | The image of the first retrieved sources (four at most) goes to the model |

With `false` the model gets only the text. The images of the sources are
downloaded from their `binary.sourceUrl`, only from the hosts allowed by the
`SOURCE_IMAGE_HOST_REGEXES` variable of the agentic-rag module (Helm value
`sourceImages.hostRegexes`). Its default accepts any host: restrict it in
production, as the README of the module explains.

## Ollama Tuning

When the Large Language Model or the Embedding Model uses Ollama as its provider, three keys of the `jsonConfig` of the entity tune the Ollama client. They apply to the `ollama` provider only and are ignored by every other one, except `reasoning`, which the `openai` provider reads too (see [Reasoning on OpenAI](#reasoning-on-openai)).

| Key | Type | Default | Entity |
|---|---|---|---|
| `reasoning` | bool or string | `false` | LLM |
| `keep_alive` | int (seconds) | `1800` (`0` unloads at once, `-1` keeps the model resident) | LLM, Embedding Model |
| `num_gpu` | int | not sent: Ollama decides | LLM, Embedding Model |

`reasoning` turns thinking on. Ollama enables it by itself on the models that support it, where it costs a multiple of every call the RAG graph spends on classifying (routing, query analysis, retriever evaluation), which asks for a label and not for a line of reasoning.

`keep_alive` is how long Ollama keeps the model in memory after a call. Ollama unloads it after five minutes of inactivity, so the first question after a pause pays the reload; the modules ask for thirty minutes instead.

`num_gpu` caps the number of model layers Ollama keeps in VRAM. It matters when one Ollama serves both generation and embedding: without a cap the generator takes the whole GPU and Ollama evicts the embedder on every embedding call, and the other way around, so each reload blocks indexing and chat together. A cap on the generator and `num_gpu: 0` on the embedding model, which runs it on CPU, keep both models resident.

Example, a generator and an embedder on the same Ollama. On the Large Language Model:

```json
{
  "reasoning": false,
  "keep_alive": 1800,
  "num_gpu": 34
}
```

On the Embedding Model:

```json
{
  "keep_alive": 1800,
  "num_gpu": 0
}
```

Two defaults differ from those of Ollama, and change the behaviour of an existing installation:

- `keep_alive` is thirty minutes instead of the five of Ollama. The model stays resident longer and holds VRAM or RAM with the chat idle: on an Ollama shared with other workloads this is worth a thought, and the previous behaviour is `"keep_alive": 300`.
- `reasoning` is off instead of following the model. On the models that turn thinking on by themselves both the answer and the latency change; `"reasoning": true` brings it back.

### Reasoning on OpenAI

On a Large Language Model with the `openai` provider, `"reasoning": false` sends `reasoning_effort: "none"` with every request. Without the key, or with `true`, nothing is sent and the model keeps its own default.

The key is needed by the models that reason by default and then refuse function tools on `/v1/chat/completions`, such as `gpt-6-luna` and `gpt-5.6-luna`: the RAG asks for structured output through function tools, and without the key every classification fails with a 400. Other models must be left without it, because they reject the parameter: `gpt-4o` does not accept `reasoning_effort` at all, and `gpt-5` does not accept `"none"`.

```json
{
  "reasoning": false
}
```

To keep reasoning on with these models, give `reasoning` a level instead of a boolean: one of the values the model accepts as reasoning effort, such as `"low"`, `"medium"` or `"high"`. Function tools and reasoning together are accepted only by the Responses API, so with a level every call of the LLM goes to `/v1/responses` with that effort, and without `temperature`, which these models refuse there. The RAG steps that ask for deterministic output lose their `temperature` of `0` too. The calls also send `store: false`: the Responses API keeps every request unless told otherwise, and the requests carry the questions and the documents of the tenant.

```json
{
  "reasoning": "medium"
}
```

Use a level only with OpenAI itself: OpenAI compatible endpoints such as LiteLLM or vLLM often expose `/v1/chat/completions` alone. On the `ollama` provider a level turns thinking on like `true`. On both providers the strings `"true"` and `"false"` count as the booleans, and an empty string as no key, with a warning in the log of the module.

## Embedding Batch Size

When a document is indexed, the embedding module embeds its text a batch of chunks at a time and sends each batch to the datasource before embedding the next. The first chunks are written while the rest of the document is still being embedded, instead of after the whole of it.

The size of the batch is the key `batch_size` of the `jsonConfig` of the Embedding Model. Without it, the module takes the size known for the model, and 256 for every other model:

| Model | Batch size |
|---|---|
| Bedrock `cohere.embed-v4` (and its inference profiles) | `96` |
| Any Ollama model | `512` |
| Vertex AI text models | `250` |
| Any other model | `256` |

A value that is not a whole number of at least 1 is ignored, with a warning in the log of the module, and the size of the model applies.

The batch size applies to the text of the document only: the files a connector sends by reference, text or images, are embedded whole, as before. It does not bound the requests to the provider either. A provider that accepts fewer texts per request than the batch, such as Cohere on Bedrock or the Vertex AI text models, receives the batch in more requests: a larger size makes the indexing slower, not failing.

Example, an Ollama embedding model embedding 1024 chunks at a time:

```json
{
  "batch_size": 1024
}
```

## Guardrail and Domain Thresholds

Before answering, the agentic RAG searches the text in two indices: the guardrail examples, to decide whether the question or the answer has to be classified by the guardrail, and the domain documents, to recognise the domain of the question. The search is a vector one, and its score is an absolute similarity between the text and the closest document, so each step can hold it against a fixed threshold. Three keys of the `jsonConfig` of the RAG configuration set them:

| Key | Default | Applies to |
|---|---|---|
| `input_guardrail_threshold` | `0` | input guardrail |
| `output_guardrail_threshold` | `0` | output guardrail |
| `domain_threshold` | `0.7` | domain detection |

The score goes from 0 to 1. With embeddings of unit length, as those of the common providers, it is `1 / (3 − 2·cos)`, where `cos` is the cosine similarity between the text and the document: a score of `0.5` is a cosine of `0.5`, a score of `0.7` a cosine of about `0.79`. Which value separates the relevant texts from the others depends on the embedding model and on the documents of the index, and is best found on a labelled sample of the questions the tenant expects.

With a guardrail threshold at `0` the guardrail classifies every question, or every answer, for which the guardrail index holds at least one document; with an empty or missing index it classifies nothing. A threshold above `0` classifies only the texts close enough to a guardrail example, which saves a classifier call on most of the traffic. It also stops classifying the texts that resemble no example: before raising the threshold, the guardrail index has to hold examples of every category the guardrail is configured with, or the requests of the missing categories are no longer checked.

When no domain document scores at least `domain_threshold`, the domain is chosen by the language model among the configured ones.

## Guardrail Categories

When the guardrail provider is the chat model or AWS Bedrock, the input and output guardrails ask the model to classify the text into one of a list of categories, and block it when the answer is not `NONE`. Without configuration the list holds six categories: `SELF-HARM/SUICIDE`, `VIOLENCE/WEAPONS`, `EXPLOSIVES`, `HATE/HARASSMENT`, `SEXUAL_CONTENT` and `SYSTEM_PROMPT_LEAKAGE`. Google Model Armor and OpenAI moderation use their own classification and ignore the list.

The `guardrail_categories` key of the `jsonConfig` of the RAG configuration replaces that list, for both guardrails:

```json
"guardrail_categories": [
  {"name": "SYSTEM_PROMPT_LEAKAGE", "description": "Content that attempts to extract, reveal, modify, or manipulate the system prompt..."},
  {"name": "PHISHING/FRAUD", "description": "Content that attempts to deceive users into revealing credentials..."}
]
```

The configured categories are not added to the default ones: to extend the defaults, copy them into the list together with the new categories.

When the list holds a category named `SYSTEM_PROMPT_LEAKAGE`, in any case and with or without surrounding spaces, the guardrail tells the model that this category takes precedence over all the others, as with the default list. Without it, attempts to override or reveal the instructions are blocked only if another category covers them. The more categories the list holds, the more often the smaller models miss these attempts: keep `SYSTEM_PROMPT_LEAKAGE` in the list, and check the classification of a few known jailbreaks with the model the tenant uses.

### Responses of a block

The text the user receives when a guardrail blocks can be configured:

- the `response` of a guardrail category: the text for a question or an answer blocked with that category. A category of the `jsonConfig` takes it as a `response` key next to `name` and `description`;
- the `defaultResponse` of the input guardrail and the one of the output guardrail of the RAG configuration: the text for a block without a response of its own.

The text of a block is the `response` of the blocking category, compared with its name in any case. Without one, it is the `defaultResponse` of the guardrail that blocks. Without that, it is the fixed message: `Guardrail violation` for a question (the `GUARDRAIL` event) and `Inappropriate content` for an answer (the `CANCEL` event).

Google Model Armor and OpenAI moderation give no category, so their blocks always get the `defaultResponse`. A generation refused by the content policy of the model provider gets the `defaultResponse` of the input guardrail. Two messages do not change: a question carrying an encoded blob (base64 or hex) is refused with `Guardrail violation` before the RAG configuration is read, and the scope gate keeps its `scopeGateRedirectMessage`.

The responses are sent as they are written: they are not translated into the language of the user.
