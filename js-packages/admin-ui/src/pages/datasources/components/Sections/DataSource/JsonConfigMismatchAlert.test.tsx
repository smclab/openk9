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
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";
import { JsonConfigMismatchAlert } from "./JsonConfigMismatchAlert";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key.split(".").pop()} ${Object.values(options).join(" ")}` : key.split(".").pop(),
  }),
}));

describe("JsonConfigMismatchAlert", () => {
  test("shows nothing when the jsonConfig matches the form", () => {
    const { container } = render(<JsonConfigMismatchAlert mismatches={[]} readOnly={false} />);
    expect(container).toBeEmptyDOMElement();
  });

  test("starts closed and, opened, lists the unknown key with its value and what happens on save", () => {
    render(
      <JsonConfigMismatchAlert
        mismatches={[{ kind: "unknownKey", key: "sitemapUrls", value: ["a"] }]}
        readOnly={false}
      />,
    );

    const toggle = screen.getByRole("button", { name: "show-details" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("status")).toHaveTextContent("title-warning");
    // saving what the form holds would drop the key
    expect(screen.getByRole("status").className).toMatch(/Error/);
    expect(screen.queryByText("sitemapUrls")).not.toBeVisible();

    fireEvent.click(toggle);

    expect(screen.getByRole("button", { name: "hide-details" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("sitemapUrls")).toBeVisible();
    expect(screen.getByText(/unknown-key/)).toHaveTextContent('["a"]');
    expect(screen.getByText("save-note")).toBeVisible();
  });

  test("is only informative for connector fields the jsonConfig has no value for", () => {
    render(
      <JsonConfigMismatchAlert
        mismatches={[
          { kind: "missingField", key: "depth", defaultValue: 2 },
          { kind: "unsupportedField", key: "color", reason: "type", type: "color" },
        ]}
        readOnly={false}
      />,
    );

    expect(screen.getByRole("status")).toHaveTextContent("title-info");
    expect(screen.getByRole("status").className).toMatch(/Info/);
    fireEvent.click(screen.getByRole("button", { name: "show-details" }));
    expect(screen.queryByText("missing-title")).not.toBeInTheDocument();
    expect(screen.getByText("color")).toBeVisible();
    expect(screen.queryByText("save-note")).not.toBeInTheDocument();
  });

  test("warns that saving writes the form when it already rewrote a string map on opening", () => {
    render(
      <JsonConfigMismatchAlert
        mismatches={[
          { kind: "wrongType", key: "headers", value: { retries: 0 }, found: "object", expected: "textMap" },
        ]}
        readOnly={false}
      />,
    );

    expect(screen.getByRole("status").className).toMatch(/Error/);
    fireEvent.click(screen.getByRole("button", { name: "show-details" }));
    expect(screen.getByText("save-note-rewritten")).toBeVisible();
    expect(screen.queryByText("save-note")).not.toBeInTheDocument();
  });

  test("is a warning when the form only shows other values in place of the saved ones", () => {
    render(
      <JsonConfigMismatchAlert
        mismatches={[
          { kind: "invalidOption", key: "waitUntil", value: "networkidle", options: ["load"] },
          { kind: "wrongType", key: "domains", value: "smc.it", found: "text", expected: "list" },
        ]}
        readOnly={false}
      />,
    );

    expect(screen.getByRole("status").className).toMatch(/Warning/);
  });

  test("leaves out what happens on save when the datasource is only viewed", () => {
    render(<JsonConfigMismatchAlert mismatches={[{ kind: "invalidJson" }]} readOnly />);

    fireEvent.click(screen.getByRole("button", { name: "show-details" }));
    expect(screen.getByText("invalid-json")).toBeVisible();
    expect(screen.queryByText("save-note")).not.toBeInTheDocument();
  });
});
