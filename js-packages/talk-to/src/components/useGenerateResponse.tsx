import { prepareQueryImageCached } from "../../../shared/image-query/imageQuery";
import { useState, useEffect, useCallback } from "react";
import { v4 as uuidv4 } from "uuid";
import { useUser } from "./ChatInfoContext";
import { OpenK9Client } from "./client";
import React from "react";
import { useChatContext } from "../context/HistoryChatContext";
import { useTranslation } from "react-i18next";
import { isAuthenticated } from "../auth/oauth2";
import {
	type CitedSource,
	parseSourcesEvent,
} from "../../../shared/inline-citations/inlineCitations";

/**
 * Sorgente citata in una risposta. Ne esistono due varianti: i documenti
 * indicizzati (`source`/`url`/`title`, piu' `score`/`domain` emessi da
 * `_stream_documents` nel modulo RAG) e i file caricati dall'utente
 * (`filename` + `file_extension`).
 */
export type Source = {
	source?: string;
	title?: string;
	url?: string;
	filename?: string;
	file_extension?: string;
	score?: number;
	domain?: string;
	citations?: unknown[];
	/** Il numero con cui la risposta marca la fonte (`[n]`). */
	ordinal?: number;
	/**
	 * L'id del documento, preso dall'evento `SOURCES` (stesso `ordinal`): il
	 * `DOCUMENT` non lo porta. Per l'utente anonimo torna al modulo in
	 * `chatHistory`, che cosi' riconosce un documento ritrovato e gli lascia il
	 * suo numero.
	 */
	document_id?: string;
};

/**
 * Le fonti di un turno come le rimanda `chatHistory`: i payload `DOCUMENT`,
 * ognuno con il `document_id` che `SOURCES` ha dato per il suo numero. L'ordine
 * dei due eventi non conta, perche' si uniscono qui e non all'arrivo.
 */
function sourcesWithDocumentIds(sources: Source[] = [], cited: CitedSource[] = []): Source[] {
	const idByOrdinal = new Map(
		cited.flatMap((source) => (source.documentId ? [[source.ordinal, source.documentId] as const] : [])),
	);
	return sources.map((source) => {
		const documentId = source.ordinal === undefined ? undefined : idByOrdinal.get(source.ordinal);
		return documentId ? { ...source, document_id: documentId } : source;
	});
}

/** Holds the `File`, not the bytes: base64 is built (memoized on `attachmentId`) in the fetch
 * path, so it never enters React state or react-query keys. */
export type QueryImageAttachment = {
	attachmentId: string;
	file: File;
	previewUrl: string;
	filename: string;
};

/** Returns false when the message was not sent, so the composer keeps it. */
export type HandleSearch = (
	message: string,
	retrieveFromUploadedDocuments?: boolean,
	image?: QueryImageAttachment,
) => boolean;

export interface Message {
	id?: string;
	question: string;
	answer: string;
	sendTime?: string | null;
	status?: "END" | "CHUNK" | "ERROR";
	sources?: Source[];
	/**
	 * The sources the answer may mark, by the number it marks them with, from
	 * the `SOURCES` event. Before the first token it holds every delivered
	 * source, so the markers become links while the answer is being written;
	 * after the text (sources numbered per conversation) it holds only the
	 * cited ones, and the markers become links once the answer is complete.
	 * `sources` above arrives at the end and holds only the ones actually cited.
	 */
	citedSources?: CitedSource[];
	chat_sequence_number: number;
	timestamp?: string;
	/** Session-only preview: backend history keeps no binary, so it is absent after a reload. */
	questionImage?: { url: string; filename: string };
}

/** Fase corrente della pipeline agentica, dall'evento SSE `STATUS` (es. "discovering", "generating"). */
export interface GenerationStatus {
	isLoading: boolean;
	id: string;
	phase?: string;
}

const useGenerateResponse = ({ initialMessages }: { initialMessages: Message[] }) => {
	const [messages, setMessages] = useState<Message[]>(initialMessages);
	const [abortControllers, setAbortControllers] = useState<Map<string, AbortController>>(new Map());
	const [isChatting, setIsChatting] = useState<boolean>(false);
	const [isLoading, setIsLoading] = useState<GenerationStatus | null>(null);
	const { userInfo, loading } = useUser();
	const client = React.useMemo(() => OpenK9Client(), []);
	const { language } = useUser();
	const { dispatch } = useChatContext();
	const { t } = useTranslation();
	useEffect(() => {
		setMessages(initialMessages);
		setIsChatting(false);
	}, [initialMessages]);

	const generateResponse = useCallback(
		async (
			query: string,
			chatId: string,
			retrieveFromUploadedDocuments?: boolean,
			datasourceIds?: number[],
			image?: QueryImageAttachment,
		) => {
			// Guard before `setIsLoading`: otherwise `isLoading` sticks on a message id that is never created.
			if (loading || !userInfo) {
				return false;
			}

			const id = uuidv4();
			setIsLoading({ id, isLoading: true });

			const timestamp = "" + Date.now();
			const nonLoggedUserId = `anonymous_${uuidv4()}_${timestamp}`;

			const chatHistory = messages.map((msg) => ({
				question: msg.question,
				answer: msg.answer,
				title: "",
				sources: sourcesWithDocumentIds(msg.sources, msg.citedSources),
				chat_id: isAuthenticated() ? chatId : nonLoggedUserId,
				timestamp: msg.timestamp || "",
				chat_sequence_number: msg.chat_sequence_number,
			}));

			setMessages((prevMessages) => {
				const chat_sequence_number = (prevMessages[prevMessages.length - 1]?.chat_sequence_number || 0) + 1;
				const newMessage: Message = {
					id,
					question: query,
					answer: "",
					sendTime: new Date().toISOString(),
					status: "CHUNK",
					sources: [],
					chat_sequence_number,
					timestamp,
					...(image ? { questionImage: { url: image.previewUrl, filename: image.filename } } : {}),
				};

				return [...prevMessages, newMessage];
			});

			setIsChatting(true);

			const controller = new AbortController();
			setAbortControllers((prev) => new Map(prev).set(id, controller));

			const url = "/api/rag/chat";

			try {
				// Memoized on `attachmentId`, so usually a cache read; inside the try because it can throw
				// (HEIC on Chrome, corrupt file).
				const media = image
					? await prepareQueryImageCached(image.attachmentId, image.file).then((prepared) => ({
							data: prepared.data,
							contentType: prepared.contentType,
					  }))
					: undefined;

				if (controller.signal.aborted) {
					return false;
				}

				// The retrieval flag is sticky for the whole conversation, so force it false with an image:
				// an earlier uploaded document would otherwise hijack the image query.
				const searchQuery = isAuthenticated()
					? {
							searchText: query,
							chatId,
							chatSequenceNumber: messages[messages.length - 1]?.chat_sequence_number + 1 || 1,
							timestamp,
							language,
							retrieveFromUploadedDocuments: image ? false : retrieveFromUploadedDocuments,
							...(datasourceIds?.length ? { datasourceIds } : {}),
							...(media ? { media } : {}),
					  }
					: {
							searchText: query,
							chatSequenceNumber: messages[messages.length - 1]?.chat_sequence_number + 1 || 1,
							timestamp,
							chatHistory,
							language,
							...(datasourceIds?.length ? { datasourceIds } : {}),
							...(media ? { media } : {}),
					  };

				const response = await client.GenerateResponse({ controller, searchQuery: searchQuery, url });
				if (response.ok) {
					const reader = response.body?.getReader();
					const decoder = new TextDecoder("utf-8");
					let done = false;
					let buffer = "";

					while (!done && reader) {
						const { value, done: readerDone } = await reader.read();
						done = readerDone;
						buffer += decoder.decode(value, { stream: true });
						let boundaryIndex;

						while ((boundaryIndex = buffer.indexOf("\n")) !== -1) {
							const chunkStr = buffer.slice(0, boundaryIndex);
							buffer = buffer.slice(boundaryIndex + 1);
							if (chunkStr.trim().startsWith("data: ")) {
								const dataStr = chunkStr.trim().slice(6);
								try {
									const data = JSON.parse(dataStr);
									switch (data.type) {
										case "CHUNK":
											setMessages((prev) =>
												prev.map((msg) =>
													msg.id === id
														? {
																...msg,
																answer: msg.answer + data.chunk,
														  }
														: msg,
												),
											);
											break;

										case "SOURCES":
											setMessages((prev) =>
												prev.map((msg) =>
													msg.id === id
														? {
																...msg,
																citedSources: parseSourcesEvent(data.chunk),
														  }
														: msg,
												),
											);
											break;

										case "DOCUMENT":
											setMessages((prev) =>
												prev.map((msg) =>
													msg.id === id
														? {
																...msg,
																sources: [...(msg?.sources ?? []), data.chunk],
														  }
														: msg,
												),
											);
											break;

										case "STATUS":
											// le fasi arrivano solo prima di START: aggiornano l'indicatore di
											// caricamento del messaggio in corso, senza riattivarlo se e' gia' chiuso
											setIsLoading((prev) => (prev?.id === id ? { ...prev, phase: data.chunk } : prev));
											break;

										case "START":
											setIsLoading(null);
											break;

										case "END":
											setMessages((prev) =>
												prev.map((msg) =>
													msg.id === id
														? {
																...msg,
																status: "END",
														  }
														: msg,
												),
											);
											setIsChatting(false);
											break;

										case "TITLE":
											dispatch({
												type: "ADD_CHAT",
												payload: { chat_id: chatId, question: query, timestamp: timestamp, title: data.chunk },
											});
											break;
										case "ERROR":
											setMessages((prev) =>
												prev.map((msg) =>
													msg.id === id
														? {
																...msg,
																status: "ERROR",
																answer: data.message || t("error"),
														  }
														: msg,
												),
											);
											setIsChatting(false);
											setIsLoading(null);
											break;
										case "GUARDRAIL":
											setMessages((prev) =>
												prev.map((msg) =>
													msg.id === id
														? {
																...msg,
																answer: t("guardrail-violation"),
														  }
														: msg,
												),
											);
											setIsChatting(false);
											setIsLoading(null);
											break;
										case "CANCEL": {
											// the output guardrail stopped the answer: its types 1 and 2
											// send a fixed English marker, the scope gate a text to show
											const text = typeof data.chunk === "string" ? data.chunk.trim() : "";
											setMessages((prev) =>
												prev.map((msg) =>
													msg.id === id
														? {
																...msg,
																status: "END",
																answer: text && text !== "Inappropriate content" ? text : t("guardrail-violation"),
														  }
														: msg,
												),
											);
											setIsChatting(false);
											setIsLoading(null);
											break;
										}
										default:
											console.warn("Tipo di chunk non riconosciuto:", data.type);
											break;
									}
								} catch (e) {
									console.error("Errore nel parsing del JSON", e);
								}
							}
						}
					}
					// a stream that closed without any content would leave the skeleton on
					setMessages((prev) =>
						prev.map((msg) =>
							msg.id === id && !msg.answer && msg.status !== "ERROR"
								? { ...msg, status: "ERROR", answer: t("error") }
								: msg,
						),
					);
					setIsChatting(false);
					setIsLoading((current) => (current?.id === id ? null : current));
				} else {
					const errorData = await response.json();
					setMessages((prev) =>
						prev.map((msg) =>
							msg.id === id
								? {
										...msg,
										status: "ERROR",
										answer: errorData?.detail || t("error"),
								  }
								: msg,
						),
					);
					setIsChatting(false);
					setIsLoading(null);
				}
			} catch (error) {
				console.error("Errore durante la richiesta", error);
				if (!controller.signal.aborted) {
					setMessages((prev) =>
						prev.map((msg) => (msg.id === id ? { ...msg, status: "ERROR", answer: t("error") } : msg)),
					);
				}
				setIsChatting(false);
				setIsLoading(null);
			}

			setAbortControllers((prev) => {
				const updated = new Map(prev);
				updated.delete(id);
				return updated;
			});

			return true;
		},
		[loading, userInfo, messages, client, language, t],
	);

	const cancelResponse = (id: string) => {
		const controller = abortControllers.get(id);
		if (controller) {
			controller.abort();
			setIsLoading(null);
			setMessages((prev) =>
				prev.map((msg) =>
					msg.id === id
						? {
								...msg,
								status: "END",
								answer: "La risposta è stata annullata",
						  }
						: msg,
				),
			);
			setAbortControllers((prev) => {
				const updated = new Map(prev);
				updated.delete(id);
				return updated;
			});
			setIsChatting(abortControllers.size > 0);
		} else {
			console.warn(`No AbortController found for id: ${id}`);
		}
	};

	const cancelAllResponses = () => {
		abortControllers.forEach((controller, id) => {
			controller.abort();
		});
		setMessages((prev) =>
			prev.map((msg) =>
				msg.status === "CHUNK"
					? {
							...msg,
							status: "END",
							answer: msg.answer + "... La risposta è stata annullata",
					  }
					: msg,
			),
		);
		setAbortControllers(new Map());
		setIsChatting(false);
		setIsLoading(null);
	};

	return {
		messages,
		generateResponse,
		cancelResponse,
		cancelAllResponses,
		isChatting,
		isLoading,
		// `generateResponse` drops the turn until userInfo arrives; the composer uses this to disable send.
		isReady: !loading && !!userInfo,
	};
};

export default useGenerateResponse;
