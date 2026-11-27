import { useState, useEffect, useCallback } from "react";
import {
  type CitedSource,
  parseSourcesEvent,
} from "../../../shared/inline-citations/inlineCitations";
import { useTranslation } from "react-i18next";
import {
  ChatSource,
  GenerateRequest,
  SearchToken,
  SortField,
  useOpenK9Client,
} from "./client";
import { sourceKey, toChatSource } from "./chatSources";

export interface Message {
  question: string;
  answer: string;
  sendTime?: string | null;
  status?: "END" | "CHUNK" | "ERROR";
  sources?: ChatSource[];
  /**
   * The sources the answer may mark, by the number it marks them with.
   * Arrives on `SOURCES` before the first token, so a marker inside the
   * answer can become a link while it is still being written; `sources`
   * above arrives at the end and holds only the ones actually cited.
   */
  citedSources?: CitedSource[];
}

type UseArgs = {
  initialMessages: Message[];
  isMockEnabled?: boolean;
  setIsRequestLoading?: (loading: boolean) => void;
};

type GenerateFn = (
  query: string,
  searchQuery: SearchToken[],
  language: string,
  sortAfterKey: string,
  sort: SortField | undefined,
) => Promise<void>;

type Client = ReturnType<typeof useOpenK9Client>;

const useGenerateResponse = ({
  initialMessages,
  isMockEnabled = false,
  setIsRequestLoading,
}: UseArgs) => {
  const [message, setMessage] = useState<Message | null>(null);
  const [abortController, setAbortController] =
    useState<AbortController | null>(null);
  const [isChatting, setIsChatting] = useState<boolean>(false);
  const client: Client = useOpenK9Client();
  const { t } = useTranslation();

  useEffect(() => {
    if (initialMessages.length > 0) {
      setMessage(initialMessages[0]);
      setIsChatting(false);
      setIsRequestLoading?.(false);
    }
  }, [initialMessages, setIsRequestLoading]);

  const generateResponse: GenerateFn = useCallback(
    async (query, searchQuery, language, sortAfterKey, sort) => {
      const newMessage: Message = {
        question: query,
        answer: "",
        sendTime: new Date().toISOString(),
        status: "CHUNK",
        sources: [],
      };

      setMessage(newMessage);
      setIsChatting(true);
      setIsRequestLoading?.(true);

      const controller = new AbortController();
      setAbortController(controller);

      const showError = () =>
        setMessage((prev) =>
          prev
            ? { ...prev, status: "ERROR", answer: t("generate-error") }
            : prev,
        );
      // a newer request may have set its own controller in the meantime
      const releaseController = () =>
        setAbortController((current) =>
          current === controller ? null : current,
        );

      const searchQueryT: GenerateRequest = {
        searchText: query,
        language,
        // Il backend RAG dichiara `sort` come lista: qui arriva un solo criterio.
        sort: sort ? [sort] : [],
        sortAfterKey,
        searchQuery,
        chatSequenceNumber: 1,
        timestamp: new Date().toISOString(),
      };

      try {
        const response = await client.getGenerateResponse({
          searchQuery: searchQueryT,
          controller,
        });

        // fetch does not throw on 4xx/5xx: an error body is not the stream
        const stream = response.ok ? response.body : null;
        if (!stream) {
          setIsChatting(false);
          setIsRequestLoading?.(false);
          showError();
          releaseController();
          return;
        }

        const reader = stream.getReader();
        const decoder = new TextDecoder("utf-8");

        let buffer = "";
        let sawAnyChunk = false;
        let done = false;

        const flushEvent = (raw: string) => {
          const clean = raw.replace(/\r/g, "");
          const lines = clean.split("\n");
          const dataLines = lines
            .filter((l) => l.startsWith("data: "))
            .map((l) => l.slice(6));
          if (dataLines.length === 0) return;
          const dataStr = dataLines.join("");
          try {
            const data = JSON.parse(dataStr) as {
              type?: string;
              // the cited document on `DOCUMENT`, the numbering on `SOURCES`
              chunk?: unknown;
              message?: string;
            };
            switch (data.type) {
              case "START":
                setIsRequestLoading?.(false);
                break;
              case "CHUNK":
                if (!sawAnyChunk) {
                  sawAnyChunk = true;
                  setIsRequestLoading?.(false);
                }
                setMessage((prev) =>
                  prev
                    ? {
                        ...prev,
                        answer:
                          prev.answer +
                          (typeof data.chunk === "string" ? data.chunk : ""),
                        status: "CHUNK",
                      }
                    : prev,
                );
                break;
              case "END":
                setMessage((prev) =>
                  prev ? { ...prev, status: "END" } : prev,
                );
                setIsChatting(false);
                setIsRequestLoading?.(false);
                break;
              case "ERROR":
                setMessage((prev) =>
                  prev
                    ? {
                        ...prev,
                        status: "ERROR",
                        // the chunk may carry the raw backend exception
                        answer: data.message || t("generate-error"),
                      }
                    : prev,
                );
                setIsChatting(false);
                setIsRequestLoading?.(false);
                break;
              case "GUARDRAIL":
                setMessage((prev) =>
                  prev
                    ? {
                        ...prev,
                        answer: t("guardrail-violation"),
                        status: "CHUNK",
                      }
                    : prev,
                );
                setIsChatting(false);
                setIsRequestLoading?.(false);
                break;
              case "CANCEL": {
                // the output guardrail stopped the answer: its types 1 and 2
                // send a fixed English marker, the scope gate a text to show
                const text =
                  typeof data.chunk === "string" ? data.chunk.trim() : "";
                setMessage((prev) =>
                  prev
                    ? {
                        ...prev,
                        status: "END",
                        answer:
                          text && text !== "Inappropriate content"
                            ? text
                            : t("guardrail-violation"),
                      }
                    : prev,
                );
                setIsChatting(false);
                setIsRequestLoading?.(false);
                break;
              }
              case "SOURCES": {
                // the numbering the answer will use, sent ahead of it
                const citedSources = parseSourcesEvent(data.chunk);
                if (citedSources.length === 0) break;
                setMessage((prev) => (prev ? { ...prev, citedSources } : prev));
                break;
              }
              case "DOCUMENT": {
                const source = toChatSource(data.chunk);
                if (!source) break;
                const key = sourceKey(source);
                setMessage((prev) => {
                  if (!prev) return prev;
                  const sources = prev.sources ?? [];
                  // the same document cited twice stays at its first mention
                  return sources.some((cited) => sourceKey(cited) === key)
                    ? prev
                    : { ...prev, sources: [...sources, source] };
                });
                break;
              }
              case "STATUS":
                // the phase of the turn before the answer starts: not answer text
                break;
              default:
                if (typeof data.chunk === "string") {
                  if (!sawAnyChunk) {
                    sawAnyChunk = true;
                    setIsRequestLoading?.(false);
                  }
                  setMessage((prev) =>
                    prev
                      ? {
                          ...prev,
                          answer: prev.answer + data.chunk,
                          status: "CHUNK",
                        }
                      : prev,
                  );
                }
                break;
            }
          } catch {}
        };

        while (!done) {
          const { value, done: readerDone } = await reader.read();
          done = readerDone;
          buffer += decoder.decode(value || new Uint8Array(), {
            stream: !done,
          });

          let idx: number;
          while ((idx = buffer.indexOf("\n")) !== -1) {
            const line = buffer.slice(0, idx);
            buffer = buffer.slice(idx + 1);

            if (line.trim() === "") {
              continue;
            }

            if (line.startsWith("data: ")) {
              flushEvent(line);
            } else {
              const possible = line.split("\r").join("");
              if (possible.startsWith("data: ")) flushEvent(possible);
            }

            let dblIdx: number;
            while ((dblIdx = buffer.indexOf("\n\n")) !== -1) {
              const rawEvent = buffer.slice(0, dblIdx);
              buffer = buffer.slice(dblIdx + 2);
              flushEvent(rawEvent);
            }
          }

          let dblIdx: number;
          while ((dblIdx = buffer.indexOf("\n\n")) !== -1) {
            const rawEvent = buffer.slice(0, dblIdx);
            buffer = buffer.slice(dblIdx + 2);
            flushEvent(rawEvent);
          }
        }

        const tail = buffer.trim();
        if (tail.length) flushEvent(tail);

        // a stream that closed without any content would leave the panel blank
        setMessage((prev) =>
          prev && !prev.answer && prev.status !== "ERROR"
            ? { ...prev, status: "ERROR", answer: t("generate-error") }
            : prev,
        );
        setIsRequestLoading?.(false);
        setIsChatting(false);
      } catch {
        // a cancelled request was already reset by cancelAllResponses,
        // and the state may belong to a newer request by now
        if (controller.signal.aborted) return;
        setIsChatting(false);
        setIsRequestLoading?.(false);
        showError();
      }

      releaseController();
    },
    [client, setIsRequestLoading, t],
  );

  const cancelAllResponses = useCallback(() => {
    if (abortController) {
      abortController.abort();
      setMessage((prev) =>
        prev
          ? {
              ...prev,
              status: "END",
              answer: prev.answer + "... Response was cancelled",
            }
          : prev,
      );
      setAbortController(null);
      setIsChatting(false);
      setIsRequestLoading?.(false);
    }
  }, [abortController, setIsRequestLoading]);

  return {
    message,
    generateResponse,
    cancelAllResponses,
    isChatting,
  };
};

export default useGenerateResponse;
export type { GenerateFn };
