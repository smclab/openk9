import { beforeEach, describe, expect, test, vi } from "vitest";
import { TextDecoder, TextEncoder } from "util";
import { renderHook, act, waitFor } from "@testing-library/react";
import useGenerateResponse from "./useGenerateResponse";

// jsdom non espone TextEncoder/TextDecoder: qui si colma il buco.
const globalWithEncoding = globalThis as typeof globalThis & {
	TextEncoder?: typeof TextEncoder;
	TextDecoder?: typeof TextDecoder;
};
globalWithEncoding.TextEncoder = globalWithEncoding.TextEncoder || TextEncoder;
globalWithEncoding.TextDecoder = globalWithEncoding.TextDecoder || TextDecoder;

let mockUuidCounter = 0;
vi.mock("uuid", () => ({
	v4: () => `test-uuid-${++mockUuidCounter}`,
}));

vi.mock("./ChatInfoContext", () => ({
	useUser: () => ({
		userInfo: { name: "test-user" },
		loading: false,
		language: "en",
	}),
}));

vi.mock("../context/HistoryChatContext", () => ({
	useChatContext: () => ({ dispatch: vi.fn() }),
}));

// Reads the variable on every call, not a fixed value: the authenticated body has a different shape.
vi.mock("../auth/oauth2", () => ({
	isAuthenticated: () => mockAuthenticated,
}));
let mockAuthenticated = false;

vi.mock("react-i18next", () => ({
	useTranslation: () => ({ t: (key: string) => key }),
}));

const mockPrepareQueryImageCached = vi.fn();

vi.mock("../../../shared/image-query/imageQuery", () => ({
	prepareQueryImageCached: (...args: unknown[]) => mockPrepareQueryImageCached(...args),
}));

const mockGenerateResponse = vi.fn();

vi.mock("./client", () => ({
	OpenK9Client: () => ({
		GenerateResponse: (...args: unknown[]) => mockGenerateResponse(...args),
	}),
}));

function createAttachment(filename = "pompa.png") {
	return {
		attachmentId: "attachment-1",
		file: new File(["binary"], filename, { type: "image/png" }),
		previewUrl: "blob:http://localhost/preview-1",
		filename,
	};
}

function sentSearchQuery(): Record<string, unknown> {
	return mockGenerateResponse.mock.calls[0][0].searchQuery;
}

// `closed`, when given, keeps the stream open after the events until it resolves.
function createSSEResponse(events: Array<Record<string, unknown>>, closed?: Promise<void>) {
	const encoder = new TextEncoder();
	const lines = events.map((event) => `data: ${JSON.stringify(event)}\n`);
	let index = 0;
	return {
		ok: true,
		body: {
			getReader: () => ({
				read: async () => {
					if (index < lines.length) {
						return { value: encoder.encode(lines[index++]), done: false };
					}
					await closed;
					return { value: undefined, done: true };
				},
			}),
		},
	};
}

const initialMessages: never[] = [];

describe("useGenerateResponse", () => {
	beforeEach(() => {
		mockGenerateResponse.mockReset();
		mockPrepareQueryImageCached.mockReset();
		mockAuthenticated = false;
	});

	test("blocked query shows the guardrail block message", async () => {
		mockGenerateResponse.mockResolvedValue(
			createSSEResponse([
				{ type: "GUARDRAIL", chunk: "Guardrail violation - (CATEGORY)" },
				{ type: "END", chunk: "" },
			]),
		);

		const { result } = renderHook(() => useGenerateResponse({ initialMessages }));

		await act(async () => {
			await result.current.generateResponse("blocked query", "chat-1");
		});

		await waitFor(() => {
			const lastMessage = result.current.messages[result.current.messages.length - 1];
			expect(lastMessage.answer).toBe("guardrail-violation");
			expect(lastMessage.status).toBe("END");
		});
	});

	test("loading and chatting stop on guardrail block even without START event", async () => {
		mockGenerateResponse.mockResolvedValue(
			createSSEResponse([
				{ type: "GUARDRAIL", chunk: "Guardrail violation - (CATEGORY)" },
				{ type: "END", chunk: "" },
			]),
		);

		const { result } = renderHook(() => useGenerateResponse({ initialMessages }));

		await act(async () => {
			await result.current.generateResponse("blocked query", "chat-1");
		});

		await waitFor(() => {
			expect(result.current.isLoading).toBeNull();
			expect(result.current.isChatting).toBe(false);
		});
	});

	test("STATUS events update the phase shown by the loading indicator", async () => {
		// the phase is read while the stream is open: once it closes the indicator goes away
		let closeStream = () => {};
		const closed = new Promise<void>((resolve) => {
			closeStream = resolve;
		});
		mockGenerateResponse.mockResolvedValue(
			createSSEResponse(
				[
					{ type: "STATUS", chunk: "discovering" },
					{ type: "STATUS", chunk: "generating" },
				],
				closed,
			),
		);

		const { result } = renderHook(() => useGenerateResponse({ initialMessages }));

		let generating: Promise<boolean> = Promise.resolve(true);
		act(() => {
			generating = result.current.generateResponse("normal query", "chat-1");
		});

		await waitFor(() => {
			expect(result.current.isLoading?.phase).toBe("generating");
		});

		await act(async () => {
			closeStream();
			await generating;
		});

		expect(result.current.isLoading).toBeNull();
	});

	test("START clears the phase together with the loading indicator", async () => {
		mockGenerateResponse.mockResolvedValue(
			createSSEResponse([
				{ type: "STATUS", chunk: "discovering" },
				{ type: "START", chunk: "" },
				{ type: "CHUNK", chunk: "Hello" },
				{ type: "END", chunk: "" },
			]),
		);

		const { result } = renderHook(() => useGenerateResponse({ initialMessages }));

		await act(async () => {
			await result.current.generateResponse("normal query", "chat-1");
		});

		await waitFor(() => {
			expect(result.current.isLoading).toBeNull();
		});
	});

	test("STATUS after START does not reopen the loading indicator", async () => {
		mockGenerateResponse.mockResolvedValue(
			createSSEResponse([
				{ type: "START", chunk: "" },
				{ type: "STATUS", chunk: "generating" },
				{ type: "CHUNK", chunk: "Hello" },
				{ type: "END", chunk: "" },
			]),
		);

		const { result } = renderHook(() => useGenerateResponse({ initialMessages }));

		await act(async () => {
			await result.current.generateResponse("normal query", "chat-1");
		});

		await waitFor(() => {
			expect(result.current.isLoading).toBeNull();
			const lastMessage = result.current.messages[result.current.messages.length - 1];
			expect(lastMessage.answer).toBe("Hello");
		});
	});

	test("regular stream still accumulates chunks and completes", async () => {
		mockGenerateResponse.mockResolvedValue(
			createSSEResponse([
				{ type: "START", chunk: "" },
				{ type: "CHUNK", chunk: "Hello " },
				{ type: "CHUNK", chunk: "world" },
				{ type: "END", chunk: "" },
			]),
		);

		const { result } = renderHook(() => useGenerateResponse({ initialMessages }));

		await act(async () => {
			await result.current.generateResponse("normal query", "chat-1");
		});

		await waitFor(() => {
			const lastMessage = result.current.messages[result.current.messages.length - 1];
			expect(lastMessage.answer).toBe("Hello world");
			expect(lastMessage.status).toBe("END");
			expect(result.current.isLoading).toBeNull();
			expect(result.current.isChatting).toBe(false);
		});
	});

	test("an ERROR event without a message shows the translated error, not the chunk", async () => {
		mockGenerateResponse.mockResolvedValue(
			createSSEResponse([
				{ type: "START", chunk: "" },
				{ type: "ERROR", chunk: "openai.APIConnectionError: Connection error." },
			]),
		);

		const { result } = renderHook(() => useGenerateResponse({ initialMessages }));

		await act(async () => {
			await result.current.generateResponse("query", "chat-1");
		});

		const lastMessage = result.current.messages[result.current.messages.length - 1];
		expect(lastMessage.status).toBe("ERROR");
		expect(lastMessage.answer).toBe("error");
	});

	test("a CANCEL from the output guardrail shows its message instead of the partial answer", async () => {
		mockGenerateResponse.mockResolvedValue(
			createSSEResponse([
				{ type: "START", chunk: "" },
				{ type: "CHUNK", chunk: "Parte della risposta" },
				{ type: "CANCEL", chunk: "Posso rispondere solo su questo sito." },
			]),
		);

		const { result } = renderHook(() => useGenerateResponse({ initialMessages }));

		await act(async () => {
			await result.current.generateResponse("query", "chat-1");
		});

		const lastMessage = result.current.messages[result.current.messages.length - 1];
		expect(lastMessage.status).toBe("END");
		expect(lastMessage.answer).toBe("Posso rispondere solo su questo sito.");
	});

	test.each(["Inappropriate content", "  "])(
		"the CANCEL chunk %j becomes the translated guardrail text",
		async (chunk) => {
			mockGenerateResponse.mockResolvedValue(
				createSSEResponse([
					{ type: "START", chunk: "" },
					{ type: "CHUNK", chunk: "Testo bloccato" },
					{ type: "CANCEL", chunk },
				]),
			);

			const { result } = renderHook(() => useGenerateResponse({ initialMessages }));

			await act(async () => {
				await result.current.generateResponse("query", "chat-1");
			});

			const lastMessage = result.current.messages[result.current.messages.length - 1];
			expect(lastMessage.status).toBe("END");
			expect(lastMessage.answer).toBe("guardrail-violation");
		},
	);

	test("a stream that closes without content shows the error and stops loading", async () => {
		mockGenerateResponse.mockResolvedValue(createSSEResponse([]));

		const { result } = renderHook(() => useGenerateResponse({ initialMessages }));

		await act(async () => {
			await result.current.generateResponse("query", "chat-1");
		});

		const lastMessage = result.current.messages[result.current.messages.length - 1];
		expect(lastMessage.status).toBe("ERROR");
		expect(lastMessage.answer).toBe("error");
		expect(result.current.isLoading).toBeNull();
		expect(result.current.isChatting).toBe(false);
	});

	describe("id del documento nelle fonti di chatHistory", () => {
		// SOURCES dopo il testo, con le sole fonti citate: l'ordine con le fonti
		// numerate per conversazione. Il DOCUMENT non porta il document_id.
		const firstTurn = [
			{ type: "START", chunk: "" },
			{ type: "CHUNK", chunk: "SMC opera dal 1995 [1] e ha sede a Treviso [3]." },
			{
				type: "SOURCES",
				chunk: [
					{ ordinal: 1, document_id: "doc-uno", title: "Primo", url: "https://smc.it/uno" },
					{ ordinal: 3, document_id: "doc-tre", title: "Terzo", url: "https://smc.it/tre" },
				],
			},
			{ type: "DOCUMENT", chunk: { ordinal: 1, title: "Primo", url: "https://smc.it/uno", citations: [] } },
			{ type: "DOCUMENT", chunk: { ordinal: 3, title: "Terzo", url: "https://smc.it/tre", citations: [] } },
			{ type: "END", chunk: "" },
		];

		async function twoTurns() {
			mockGenerateResponse
				.mockResolvedValueOnce(createSSEResponse(firstTurn))
				.mockResolvedValueOnce(createSSEResponse([{ type: "END", chunk: "" }]));
			const { result } = renderHook(() => useGenerateResponse({ initialMessages }));
			await act(async () => {
				await result.current.generateResponse("chi e' SMC?", "chat-1");
			});
			await act(async () => {
				await result.current.generateResponse("e dove?", "chat-1");
			});
			return result;
		}

		test("l'utente anonimo rimanda il document_id di ogni fonte, preso da SOURCES", async () => {
			await twoTurns();

			const secondQuery = mockGenerateResponse.mock.calls[1][0].searchQuery;
			expect(secondQuery.chatHistory[0].sources).toEqual([
				{ ordinal: 1, title: "Primo", url: "https://smc.it/uno", citations: [], document_id: "doc-uno" },
				{ ordinal: 3, title: "Terzo", url: "https://smc.it/tre", citations: [], document_id: "doc-tre" },
			]);
		});

		test("SOURCES arrivato dopo il testo dà comunque le fonti ai marcatori", async () => {
			const result = await twoTurns();

			const firstMessage = result.current.messages[0];
			expect(firstMessage.citedSources?.map((source) => source.ordinal)).toEqual([1, 3]);
		});

		test("una fonte senza numero corrispondente in SOURCES resta come il DOCUMENT", async () => {
			mockGenerateResponse
				.mockResolvedValueOnce(
					createSSEResponse([
						{ type: "CHUNK", chunk: "Una frase [2]." },
						{ type: "DOCUMENT", chunk: { ordinal: 2, title: "Secondo" } },
						{ type: "END", chunk: "" },
					]),
				)
				.mockResolvedValueOnce(createSSEResponse([{ type: "END", chunk: "" }]));
			const { result } = renderHook(() => useGenerateResponse({ initialMessages }));
			await act(async () => {
				await result.current.generateResponse("prima", "chat-1");
			});
			await act(async () => {
				await result.current.generateResponse("seconda", "chat-1");
			});

			const secondQuery = mockGenerateResponse.mock.calls[1][0].searchQuery;
			expect(secondQuery.chatHistory[0].sources).toEqual([{ ordinal: 2, title: "Secondo" }]);
		});

		test("per l'utente loggato la richiesta non porta chatHistory", async () => {
			mockAuthenticated = true;
			await twoTurns();

			const secondQuery = mockGenerateResponse.mock.calls[1][0].searchQuery;
			expect(secondQuery).not.toHaveProperty("chatHistory");
			expect(secondQuery.chatId).toBe("chat-1");
		});
	});

	describe("immagine come input della domanda", () => {
		const prepared = {
			data: "BASE64BYTES",
			contentType: "image/jpeg" as const,
			width: 1568,
			height: 1176,
			bytes: 421_000,
		};

		function okStream() {
			return createSSEResponse([
				{ type: "START", chunk: "" },
				{ type: "CHUNK", chunk: "risposta" },
				{ type: "END", chunk: "" },
			]);
		}

		test("il corpo porta media { data, contentType: image/jpeg }", async () => {
			mockPrepareQueryImageCached.mockResolvedValue(prepared);
			mockGenerateResponse.mockResolvedValue(okStream());

			const { result } = renderHook(() => useGenerateResponse({ initialMessages }));
			await act(async () => {
				await result.current.generateResponse("che pompa e'?", "chat-1", undefined, undefined, createAttachment());
			});

			expect(sentSearchQuery().media).toEqual({ data: "BASE64BYTES", contentType: "image/jpeg" });
			expect(String((sentSearchQuery().media as { data: string }).data)).not.toContain("data:");
		});

		test("il messaggio con la sola immagine invia searchText vuoto, non assente", async () => {
			mockPrepareQueryImageCached.mockResolvedValue(prepared);
			mockGenerateResponse.mockResolvedValue(okStream());

			const { result } = renderHook(() => useGenerateResponse({ initialMessages }));
			await act(async () => {
				await result.current.generateResponse("", "chat-1", undefined, undefined, createAttachment());
			});

			const body = sentSearchQuery();
			expect(body).toHaveProperty("searchText");
			expect(body.searchText).toBe("");
			expect(body.searchText).not.toBeNull();
		});

		test("un'immagine allegata esclude il retrieval dai documenti caricati", async () => {
			mockPrepareQueryImageCached.mockResolvedValue(prepared);
			mockGenerateResponse.mockResolvedValue(okStream());
			mockAuthenticated = true;

			const { result } = renderHook(() => useGenerateResponse({ initialMessages }));
			await act(async () => {
				await result.current.generateResponse("domanda", "chat-1", true, undefined, createAttachment());
			});

			expect(sentSearchQuery().retrieveFromUploadedDocuments).toBe(false);
		});

		test("il flag resta invariato quando non c'e' un'immagine", async () => {
			mockGenerateResponse.mockResolvedValue(okStream());
			mockAuthenticated = true;

			const { result } = renderHook(() => useGenerateResponse({ initialMessages }));
			await act(async () => {
				await result.current.generateResponse("domanda", "chat-1", true);
			});

			expect(sentSearchQuery().retrieveFromUploadedDocuments).toBe(true);
			expect(sentSearchQuery()).not.toHaveProperty("media");
		});

		test("media viaggia anche sul corpo anonimo, che porta chatHistory e non chatId", async () => {
			mockPrepareQueryImageCached.mockResolvedValue(prepared);
			mockGenerateResponse.mockResolvedValue(okStream());
			mockAuthenticated = false;

			const { result } = renderHook(() => useGenerateResponse({ initialMessages }));
			await act(async () => {
				await result.current.generateResponse("domanda", "chat-1", undefined, undefined, createAttachment());
			});

			const body = sentSearchQuery();
			expect(body.media).toEqual({ data: "BASE64BYTES", contentType: "image/jpeg" });
			expect(body).toHaveProperty("chatHistory");
			expect(body).not.toHaveProperty("chatId");
		});

		test("l'immagine non entra in chatHistory", async () => {
			mockPrepareQueryImageCached.mockResolvedValue(prepared);
			mockGenerateResponse.mockResolvedValue(okStream());

			const previousTurn = [
				{ question: "prima domanda", answer: "prima risposta", chat_sequence_number: 1, timestamp: "1" },
			];
			const { result } = renderHook(() => useGenerateResponse({ initialMessages: previousTurn }));
			await act(async () => {
				await result.current.generateResponse("seconda", "chat-1", undefined, undefined, createAttachment());
			});

			const history = sentSearchQuery().chatHistory as Array<Record<string, unknown>>;
			expect(history).toHaveLength(1);
			for (const turn of history) {
				expect(turn).not.toHaveProperty("media");
				expect(turn).not.toHaveProperty("questionImage");
			}
		});

		test("il turno porta l'anteprima per la miniatura, senza i byte", async () => {
			mockPrepareQueryImageCached.mockResolvedValue(prepared);
			mockGenerateResponse.mockResolvedValue(okStream());

			const { result } = renderHook(() => useGenerateResponse({ initialMessages }));
			await act(async () => {
				await result.current.generateResponse("domanda", "chat-1", undefined, undefined, createAttachment("targa.png"));
			});

			const lastMessage = result.current.messages[result.current.messages.length - 1];
			expect(lastMessage.questionImage).toEqual({
				url: "blob:http://localhost/preview-1",
				filename: "targa.png",
			});
			expect(JSON.stringify(lastMessage)).not.toContain("BASE64BYTES");
		});

		test("una preparazione fallita marca il turno ERROR invece di lasciare i caricamenti accesi", async () => {
			mockPrepareQueryImageCached.mockRejectedValue(new Error("decode-failed"));
			mockGenerateResponse.mockResolvedValue(okStream());

			const { result } = renderHook(() => useGenerateResponse({ initialMessages }));
			await act(async () => {
				await result.current.generateResponse("domanda", "chat-1", undefined, undefined, createAttachment());
			});

			await waitFor(() => {
				const lastMessage = result.current.messages[result.current.messages.length - 1];
				expect(lastMessage.status).toBe("ERROR");
				expect(lastMessage.answer).toBe("error");
				expect(result.current.isLoading).toBeNull();
				expect(result.current.isChatting).toBe(false);
			});
			expect(mockGenerateResponse).not.toHaveBeenCalled();
		});
	});
});
