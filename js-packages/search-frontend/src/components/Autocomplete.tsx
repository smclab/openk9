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
import { css } from "styled-components";
import React from "react";
import type { AutocompleteSuggestion } from "./client";

type AutocompleteProps = {
  suggestions: AutocompleteSuggestion[];
  highlightIndex: number;
  applySuggestion(s: AutocompleteSuggestion): void;
  setIsAutocompleteOpen(open: boolean): void;
  setHighlightIndex(index: number): void;
  callbackSelect?(): void;
};
export default function Autocomplete({
  suggestions,
  highlightIndex,
  applySuggestion,
  setIsAutocompleteOpen,
  setHighlightIndex,
  callbackSelect,
}: AutocompleteProps): React.ReactNode {
  const itemRefs = React.useRef<(HTMLDivElement | null)[]>([]);

  React.useEffect(() => {
    if (highlightIndex >= 0 && itemRefs.current[highlightIndex]) {
      itemRefs.current[highlightIndex]?.scrollIntoView({
        block: "nearest",
        behavior: "smooth",
      });
    }
  }, [highlightIndex, suggestions.length]);

  return (
    <div
      className="openk9--autocomplete-suggestions-container"
      css={css`
        left: 0;
        right: 0;
        width: 100vw;
        max-width: none;
        min-width: 320px;
        top: unset;
        background: var(
          --openk9-embeddable-search--primary-background-color,
          #fff
        );
        border: 1.5px solid
          var(--openk9-embeddable-search--primary-color, #c22525);
        box-shadow: 0 4px 16px rgba(0, 0, 0, 0.1);
        border-radius: var(--openk9-embeddable-search--radius-sm, 8px);
        max-height: 240px;
        overflow-y: auto;
        z-index: 1000;
        animation: fadeIn 0.18s ease;
        left: calc(50% - 50vw);
        top: 53px;

        left: 0;
        width: 100%;
        max-width: 100%;
        position: absolute;
        @keyframes fadeIn {
          from {
            opacity: 0;
            transform: translateY(-8px);
          }
          to {
            opacity: 1;
            transform: translateY(0);
          }
        }
      `}
    >
      {suggestions.map((s, index) => (
        <div
          key={index}
          ref={(el) => {
            itemRefs.current[index] = el;
          }}
          className={`openk9--autocomplete-suggestion-item ${
            highlightIndex === index
              ? "openk9--autocomplete-suggestion-item-highlighted"
              : ""
          }`}
          css={css`
            padding: var(--openk9-embeddable-search--spacing-md, 12px)
              var(--openk9-embeddable-search--spacing-xl, 20px);
            display: flex;
            align-items: center;
            gap: var(--openk9-embeddable-search--spacing-sm, 8px);
            cursor: pointer;
            font-size: 1rem;
            color: #222;
            background: transparent;
            transition:
              background 0.15s,
              color 0.15s;
            border-bottom: 1px solid #f3f3f3;
            &:last-child {
              border-bottom: none;
            }
            /* hovering highlights through onMouseEnter: no :hover, or the
               item under the mouse would stay lit while the arrows move on */
            &.openk9--autocomplete-suggestion-item-highlighted {
              color: var(--openk9-embeddable-search--primary-color, #c22525);
            }
            /* only the text: the field label keeps its look */
            &.openk9--autocomplete-suggestion-item-highlighted
              .openk9--autocomplete-suggestion-text {
              text-decoration: underline;
            }
            @media (max-width: 600px) {
              white-space: nowrap;
              overflow: hidden;
              text-overflow: ellipsis;
              max-width: 100%;
            }
          `}
          onMouseDown={(e) => {
            e.preventDefault();
            applySuggestion(s);
            setIsAutocompleteOpen(false);
            callbackSelect && callbackSelect();
          }}
          onMouseEnter={() => setHighlightIndex(index)}
        >
          <span
            className="openk9--autocomplete-suggestion-text"
            css={css`
              min-width: 0;
              overflow: hidden;
              text-overflow: ellipsis;
            `}
          >
            {s.autocomplete}
          </span>
          {s.labelDocType && (
            <span
              className="openk9--autocomplete-suggestion-label"
              css={css`
                flex-shrink: 0;
                white-space: nowrap;
                padding: var(--openk9-embeddable-search--spacing-xs, 4px)
                  var(--openk9-embeddable-search--spacing-sm, 8px);
                border: 1px solid
                  var(--openk9-embeddable-search--secondary-active-color);
                border-radius: var(--openk9-embeddable-search--radius-xl, 20px);
                background: var(
                  --openk9-embeddable-search--primary-background-color,
                  #ffffff
                );
                color: var(--openk9-embeddable-search--secondary-active-color);
                font-size: var(--openk9-embeddable-search--font-size-xs, 12px);
              `}
            >
              {s.labelDocType}
            </span>
          )}
        </div>
      ))}
    </div>
  );
}
