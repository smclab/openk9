/*
 * Copyright (c) 2020-present SMC Treviso s.r.l. All rights reserved.
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU Affero General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with this program.  If not, see <http://www.gnu.org/licenses/>.
 */
import isEqual from "lodash/isEqual";
import React from "react";
import { useTranslation } from "react-i18next";
import styled, { keyframes } from "styled-components";
import { css } from "styled-components";
import { DeleteLogo } from "./DeleteLogo";
import useGenerateResponse, { Message } from "./useGenerateResponse";
import { CitedAnswer } from "./CitationMarker";
import { toCitations } from "./chatSources";
import { useRange } from "./useRange";
import { SearchToken, SortField } from "./client";

type Props = {
  question: string;
  searchQuery: SearchToken[];
  language: string;
  sortAfterKey: string;
  sort?: SortField[];
};

export default function GenerateResponse({
  question,
  searchQuery,
  language,
  sortAfterKey,
  sort,
}: Props) {
  const sortData = sort && sort.length > 0 ? sort[0] : undefined;
  const { range } = useRange();
  const [loadingSearch, setLoadingSearch] = React.useState<boolean>(false);
  const { t } = useTranslation();

  const { generateResponse, message, isChatting, cancelAllResponses } =
    useGenerateResponse({
      initialMessages: [] as Message[],
      setIsRequestLoading: setLoadingSearch,
    });

  const [prevSearchQuery, setPrevSearchQuery] =
    React.useState<SearchToken[]>(searchQuery);
  const [prevRange, setPrevRange] = React.useState<[number, number]>(
    range as [number, number],
  );

  React.useEffect(() => {
    if (!isEqual(searchQuery, prevSearchQuery) || !isEqual(range, prevRange)) {
      setLoadingSearch(true);
      setPrevSearchQuery(searchQuery);
      setPrevRange(range as [number, number]);

      // I campi di sola UI non vanno inviati al backend. La union e' composta
      // da varianti diverse, quindi si scartano le chiavi per nome.
      const UI_ONLY_KEYS = [
        "search",
        "isTab",
        "filter",
        "goToSuggestion",
        "count",
      ];
      // Il backend riceve gli stessi token privati dei campi di sola UI.
      const clearSearchQuery = searchQuery.map(
        (token) =>
          Object.fromEntries(
            Object.entries(token).filter(
              ([key]) => !UI_ONLY_KEYS.includes(key),
            ),
          ) as SearchToken,
      );

      cancelAllResponses();
      generateResponse(
        question,
        clearSearchQuery,
        language,
        sortAfterKey,
        sortData,
      );
    }
  }, [
    searchQuery,
    range,
    generateResponse,
    question,
    language,
    sortAfterKey,
    sortData,
    prevSearchQuery,
    prevRange,
    cancelAllResponses,
  ]);

  const citations = toCitations(message?.sources);

  return (
    <>
      {question && (
        <Container>
          <ContainerBox>
            <Question>{t("generate-answer")}</Question>

            {message?.status === "ERROR" ? (
              <div
                role="alert"
                css={css`
                  display: flex;
                  align-items: stretch;
                  border-radius: var(
                    --openk9-embeddable-search--radius-md,
                    12px
                  );
                  overflow: hidden;
                  width: 100%;
                `}
              >
                <div
                  css={css`
                    padding: var(--openk9-embeddable-search--spacing-md, 12px);
                    background: var(--openk9-embeddable-search--primary-color);
                    border: 2px solid
                      var(--openk9-embeddable-search--primary-color);
                    display: flex;
                    justify-content: center;
                    align-items: center;
                    border-top-left-radius: var(
                      --openk9-embeddable-search--radius-md,
                      12px
                    );
                    border-bottom-left-radius: var(
                      --openk9-embeddable-search--radius-md,
                      12px
                    );
                    min-width: 48px;
                  `}
                >
                  <DeleteLogo colorSvg={"white"} />
                </div>
                <div
                  css={css`
                    padding: var(--openk9-embeddable-search--spacing-md, 12px);
                    border: 2px solid
                      var(--openk9-embeddable-search--primary-color);
                    border-left: none;
                    width: 100%;
                    display: flex;
                    align-items: center;
                    font-size: 0.95rem;
                    color: var(--openk9-embeddable-search--primary-color);
                    font-weight: var(
                      --openk9-embeddable-search--font-weight-bold,
                      700
                    );
                    background-color: var(
                      --openk9-embeddable-search--primary-background-color,
                      #ffffff
                    );
                    border-top-right-radius: var(
                      --openk9-embeddable-search--radius-md,
                      12px
                    );
                    border-bottom-right-radius: var(
                      --openk9-embeddable-search--radius-md,
                      12px
                    );
                  `}
                >
                  {message.answer}
                </div>
              </div>
            ) : (
              <>
                {(isChatting || loadingSearch) && <SmallLoader />}
                {(message?.answer || isChatting) && (
                  <Answer>
                    <CitedAnswer
                      answer={message?.answer ?? ""}
                      citedSources={message?.citedSources}
                      sources={message?.sources}
                    />
                  </Answer>
                )}
                {citations.length > 0 && (
                  <Sources className="openk9-embeddable-search--generate-sources">
                    <div className="openk9-embeddable-search--generate-sources-header">
                      {t("copilot-sources")}
                    </div>
                    <ul>
                      {citations.map((citation) => (
                        <li key={citation.url}>
                          <a
                            href={citation.url}
                            target="_blank"
                            rel="noreferrer"
                          >
                            {citation.label}
                          </a>
                        </li>
                      ))}
                    </ul>
                  </Sources>
                )}
              </>
            )}
          </ContainerBox>
        </Container>
      )}
    </>
  );
}

const Container = styled.div`
  background: white;
  border-bottom-right-radius: var(--openk9-embeddable-search--radius-md, 12px);
  border-bottom-left-radius: var(--openk9-embeddable-search--radius-md, 12px);
  padding: var(--openk9-embeddable-search--spacing-lg, 16px);
`;

const ContainerBox = styled.div`
  padding: var(--openk9-embeddable-search--spacing-xs, 4px);
`;

const Question = styled.div`
  font-size: 1.2rem;
  font-weight: var(--openk9-embeddable-search--font-weight-bold, 700);
  color: #333;
  margin-bottom: var(--openk9-embeddable-search--spacing-md, 12px);
`;

const Answer = styled.div`
  font-size: 1rem;
  color: #555;
  margin-top: var(--openk9-embeddable-search--spacing-sm, 8px);
  white-space: pre-wrap;
`;

const Sources = styled.div`
  margin-top: var(--openk9-embeddable-search--spacing-md, 12px);
  font-size: var(--openk9-embeddable-search--font-size-xs, 12px);
  color: var(--openk9-embeddable-search--secondary-text-color, #3e4244);

  > div {
    font-weight: 600;
  }

  ul {
    margin: 4px 0 0;
    padding-left: 18px;
  }

  a {
    color: var(--openk9-embeddable-search--primary-color);
    overflow-wrap: anywhere;
  }
`;

const spVortex = keyframes`
  from { transform: rotate(0deg); }
  to { transform: rotate(359deg); }
`;

const SmallLoader = styled.div`
  width: 1rem;
  height: 1rem;
  clear: both;
  margin: 1rem left;
  border: 2px black solid;
  border-radius: 100%;
  overflow: hidden;
  position: relative;

  &:before,
  &:after {
    content: "";
    border-radius: var(--openk9-embeddable-search--radius-circle, 50%);
    position: absolute;
    width: inherit;
    height: inherit;
    animation: ${spVortex} 2s infinite linear;
  }

  &:before {
    border-top: 0.5rem black solid;
    top: -0.1875rem;
    left: calc(-50% - 0.1875rem);
    transform-origin: right center;
  }

  &:after {
    border-bottom: 0.5rem black solid;
    top: 0.1875rem;
    right: calc(-50% - 0.1875rem);
    transform-origin: left center;
  }
`;
