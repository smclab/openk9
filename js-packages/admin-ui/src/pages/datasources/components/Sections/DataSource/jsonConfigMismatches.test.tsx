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
import { renderHook } from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";
import useDynamicForm, { Field, Template } from "./DynamicForm";
import { findJsonConfigMismatches } from "./jsonConfigMismatches";

// the Form barrel never finishes loading in Vitest, and the form inputs are not rendered here
vi.mock("@components/Form", () => ({}));
vi.mock("@components/Form/Form/AutoComplete", () => ({ default: () => null }));
vi.mock("@components/Form/Select/AutocompleteDropdown", () => ({ AutocompleteDropdownWithOptions: () => null }));
vi.mock("@components/Form/utils/informationField", () => ({ InformationField: () => null }));
vi.mock("./StringMap/StringMap", () => ({ StringMapInput: () => null }));

function field(overrides: Partial<Field> & Pick<Field, "name" | "type">): Field {
  return {
    info: "",
    label: overrides.name,
    size: 12,
    required: false,
    values: [],
    validator: { min: 0, max: 0, regex: "" },
    ...overrides,
  };
}

const template: Template = {
  fields: [
    field({ name: "title", type: "text" }),
    field({ name: "depth", type: "number", values: [{ value: 2, isDefault: true }] }),
    field({ name: "follow", type: "boolean" }),
    field({ name: "startUrls", type: "list" }),
    field({ name: "headers", type: "stringMap" }),
    field({
      name: "mode",
      type: "select",
      values: [
        { value: "fast", isDefault: true },
        { value: "full", isDefault: false },
      ],
    }),
    field({
      name: "formats",
      type: "multiselect",
      values: [
        { value: "pdf", isDefault: false },
        { value: "doc", isDefault: false },
      ],
    }),
  ],
};

const matching = {
  title: "Site",
  depth: 3,
  follow: true,
  startUrls: ["https://example.org"],
  headers: { accept: "text/html" },
  mode: "full",
  formats: ["pdf"],
};

function mismatchesFor(config: Record<string, unknown>, onTemplate: Template = template) {
  return findJsonConfigMismatches(onTemplate, JSON.stringify(config));
}

describe("findJsonConfigMismatches", () => {
  test("finds nothing when the jsonConfig has exactly the form fields, with valid values", () => {
    expect(mismatchesFor(matching)).toEqual([]);
  });

  test("accepts a numeric string for a number field, as the form saves it as a number", () => {
    expect(mismatchesFor({ ...matching, depth: "5" })).toEqual([]);
  });

  test("reports a key the form does not know", () => {
    expect(mismatchesFor({ ...matching, sitemapUrls: ["https://example.org/sitemap.xml"] })).toEqual([
      { kind: "unknownKey", key: "sitemapUrls", value: ["https://example.org/sitemap.xml"] },
    ]);
  });

  test("reports a select value that is not among the options", () => {
    expect(mismatchesFor({ ...matching, mode: "deep" })).toEqual([
      { kind: "invalidOption", key: "mode", value: "deep", options: ["fast", "full"] },
    ]);
  });

  test("reports the multiselect values the form drops", () => {
    expect(mismatchesFor({ ...matching, formats: ["pdf", "xls"] })).toEqual([
      { kind: "droppedOptions", key: "formats", value: ["xls"], options: ["pdf", "doc"] },
    ]);
  });

  test("reports a text where the form wants a list", () => {
    expect(mismatchesFor({ ...matching, startUrls: "https://example.org" })).toEqual([
      { kind: "wrongType", key: "startUrls", value: "https://example.org", found: "text", expected: "list" },
    ]);
  });

  test("reports a value of the wrong type for boolean, number and string map fields", () => {
    expect(mismatchesFor({ ...matching, follow: "yes", depth: "many", headers: ["accept"] })).toEqual([
      { kind: "wrongType", key: "depth", value: "many", found: "text", expected: "number" },
      { kind: "wrongType", key: "follow", value: "yes", found: "text", expected: "boolean" },
      { kind: "wrongType", key: "headers", value: ["accept"], found: "list", expected: "textMap" },
    ]);
  });

  test("reports a form field the jsonConfig does not have, with the default the form uses", () => {
    const { depth: _depth, ...withoutDepth } = matching;
    expect(mismatchesFor(withoutDepth)).toEqual([{ kind: "missingField", key: "depth", defaultValue: 2 }]);
  });

  test("reports a template field the form skips, with its saved value when there is one", () => {
    const withSkipped: Template = {
      fields: [
        ...template.fields,
        { ...field({ name: "color", type: "text" }), type: "color" } as unknown as Field,
        { ...field({ name: "host", type: "text" }), label: undefined } as unknown as Field,
      ],
    };
    expect(mismatchesFor({ ...matching, color: "#fff" }, withSkipped)).toEqual([
      { kind: "unsupportedField", key: "color", reason: "type", type: "color", value: "#fff" },
      { kind: "unsupportedField", key: "host", reason: "label", type: "text" },
    ]);
  });

  test("reports a string map with values that are not texts, which the form rewrites", () => {
    expect(mismatchesFor({ ...matching, headers: { retries: 0 } })).toEqual([
      { kind: "wrongType", key: "headers", value: { retries: 0 }, found: "object", expected: "textMap" },
    ]);
  });

  test("reports a blank number and a null text, which the form replaces", () => {
    expect(mismatchesFor({ ...matching, title: null, depth: " " })).toEqual([
      { kind: "wrongType", key: "title", value: null, found: "null", expected: "text" },
      { kind: "wrongType", key: "depth", value: " ", found: "text", expected: "number" },
    ]);
  });

  test("reports only that the jsonConfig is not a JSON object", () => {
    expect(findJsonConfigMismatches(template, "{not json")).toEqual([{ kind: "invalidJson" }]);
    expect(findJsonConfigMismatches(template, "[1, 2]")).toEqual([{ kind: "invalidJson" }]);
  });
});

describe("dynamic form with a jsonConfig without mismatches", () => {
  test("rebuilds exactly the saved jsonConfig, so no mismatch means no silent change", () => {
    const { result } = renderHook(() => useDynamicForm({ template, jsonConfig: JSON.stringify(matching) }));
    expect(JSON.parse(result.current.dynamicFormJson ?? "{}")).toEqual(matching);
  });
});

describe("dynamic form with a jsonConfig that is not JSON", () => {
  test("starts from the template defaults instead of throwing", () => {
    const { result } = renderHook(() => useDynamicForm({ template, jsonConfig: "{not json" }));
    expect(result.current.dynamicTemplate?.fields.map((f) => f.name)).toEqual(template.fields.map((f) => f.name));
    expect(JSON.parse(result.current.dynamicFormJson ?? "{}")).toMatchObject({ depth: 2, mode: "fast" });
  });
});
