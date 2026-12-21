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
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, test, vi } from "vitest";
import Autocomplete from "./Autocomplete";
import type { AutocompleteSuggestion } from "./client";

const LABEL_SELECTOR = ".openk9--autocomplete-suggestion-label";

beforeAll(() => {
  // jsdom does not implement scrollIntoView, used for the highlighted item.
  Element.prototype.scrollIntoView = vi.fn();
});

afterEach(cleanup);

function renderAutocomplete(
  suggestions: AutocompleteSuggestion[],
  highlightIndex = -1,
) {
  const applySuggestion = vi.fn();
  const setIsAutocompleteOpen = vi.fn();
  const { container } = render(
    <Autocomplete
      suggestions={suggestions}
      highlightIndex={highlightIndex}
      applySuggestion={applySuggestion}
      setIsAutocompleteOpen={setIsAutocompleteOpen}
      setHighlightIndex={vi.fn()}
    />,
  );
  const items = Array.from(
    container.querySelectorAll<HTMLElement>(
      ".openk9--autocomplete-suggestion-item",
    ),
  );
  return { items, applySuggestion, setIsAutocompleteOpen };
}

describe("Autocomplete", () => {
  test("ogni suggerimento mostra il testo e la label del suo campo", () => {
    const { items } = renderAutocomplete([
      { autocomplete: "Carta d'identità", labelDocType: "faq" },
      {
        autocomplete: "Carta d'identità elettronica",
        labelDocType: "servizio",
      },
    ]);

    expect(items).toHaveLength(2);
    expect(items[0].firstChild?.textContent).toBe("Carta d'identità");
    expect(items[0].querySelector(LABEL_SELECTOR)?.textContent).toBe("faq");
    expect(items[1].firstChild?.textContent).toBe(
      "Carta d'identità elettronica",
    );
    expect(items[1].querySelector(LABEL_SELECTOR)?.textContent).toBe(
      "servizio",
    );
  });

  test("un suggerimento senza label mostra solo il testo", () => {
    const { items } = renderAutocomplete([
      { autocomplete: "Tributi", labelDocType: "" },
      { autocomplete: "Anagrafe" } as AutocompleteSuggestion,
    ]);

    expect(items[0].textContent).toBe("Tributi");
    expect(items[0].querySelector(LABEL_SELECTOR)).toBeNull();
    expect(items[1].textContent).toBe("Anagrafe");
    expect(items[1].querySelector(LABEL_SELECTOR)).toBeNull();
  });

  test("scegliere un suggerimento passa il suggerimento senza la label", () => {
    const suggestion = {
      autocomplete: "Mensa scolastica",
      labelDocType: "servizio",
    };
    const { applySuggestion, setIsAutocompleteOpen } = renderAutocomplete([
      suggestion,
    ]);

    fireEvent.mouseDown(screen.getByText("Mensa scolastica"));

    expect(applySuggestion).toHaveBeenCalledWith(suggestion);
    expect(applySuggestion.mock.calls[0][0].autocomplete).toBe(
      "Mensa scolastica",
    );
    expect(setIsAutocompleteOpen).toHaveBeenCalledWith(false);
  });

  test("l'evidenziazione resta sulla voce giusta con la label", () => {
    const { items } = renderAutocomplete(
      [
        { autocomplete: "Eventi in città", labelDocType: "evento" },
        { autocomplete: "Notizie dal Comune", labelDocType: "notizia" },
      ],
      1,
    );

    const highlighted = "openk9--autocomplete-suggestion-item-highlighted";
    expect(items[0].classList.contains(highlighted)).toBe(false);
    expect(items[1].classList.contains(highlighted)).toBe(true);
  });

  test("la voce evidenziata ha il colore primario e il testo sottolineato, la label no", () => {
    const { items } = renderAutocomplete(
      [
        { autocomplete: "Eventi in città", labelDocType: "evento" },
        { autocomplete: "Notizie dal Comune", labelDocType: "notizia" },
      ],
      0,
    );
    const textOf = (item: HTMLElement) => item.firstElementChild as HTMLElement;
    const labelOf = (item: HTMLElement) =>
      item.querySelector<HTMLElement>(LABEL_SELECTOR) as HTMLElement;

    expect(getComputedStyle(items[0]).color).toContain(
      "--openk9-embeddable-search--primary-color",
    );
    expect(getComputedStyle(items[1]).color).not.toContain("primary-color");
    expect(getComputedStyle(textOf(items[0])).textDecoration).toBe("underline");
    expect(getComputedStyle(labelOf(items[0])).textDecoration).not.toBe(
      "underline",
    );
    expect(getComputedStyle(textOf(items[1])).textDecoration).not.toBe(
      "underline",
    );
  });
});
