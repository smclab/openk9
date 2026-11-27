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
import { render, screen } from "@testing-library/react";
import React from "react";
import { describe, expect, test, vi } from "vitest";
import i18n from "../i18n";
import { OpenK9ClientContext, SearchToken } from "./client";
import GenerateResponse from "./GenerateResponse";
import { RangeProvider } from "./useRange";

type Client = NonNullable<React.ContextType<typeof OpenK9ClientContext>>;

function sse(events: Array<Record<string, unknown>>): Response {
  return new Response(
    events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(""),
  );
}

function widget(client: Client, searchQuery: SearchToken[]) {
  return (
    <OpenK9ClientContext.Provider value={client}>
      <RangeProvider>
        <GenerateResponse
          question="Chi ha acquisito SMC"
          searchQuery={searchQuery}
          language="it_IT"
          sortAfterKey=""
        />
      </RangeProvider>
    </OpenK9ClientContext.Provider>
  );
}

describe("the generative widget", () => {
  test("lists the sources of the answer under it", async () => {
    const document = {
      title: "SMC acquisita",
      url: "https://www.smc.it/news/1",
      ordinal: 1,
    };
    const client = {
      getGenerateResponse: vi.fn(async () =>
        sse([
          { type: "CHUNK", chunk: "SMC è stata acquisita." },
          { type: "DOCUMENT", chunk: document },
          { type: "END" },
        ]),
      ),
    } as unknown as Client;
    const search = {
      tokenType: "TEXT",
      values: ["Chi ha acquisito SMC"],
      filter: false,
    } as SearchToken;

    // the widget answers on a change of the search, as after a search
    const { rerender } = render(widget(client, []));
    rerender(widget(client, [search]));

    expect(await screen.findByText(i18n.t("copilot-sources"))).toBeTruthy();
    const link = screen.getByRole("link", { name: document.title });
    expect(link.getAttribute("href")).toBe(document.url);
  });
});
