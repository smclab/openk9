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
import {
  Field,
  Template,
  getDefaultValue,
  isRenderableField,
  isSupportedFieldType,
  parseJsonConfig,
} from "./DynamicForm";

/** textMap: an object whose values are all texts, the only object a string map field keeps. */
export type JsonType = "list" | "object" | "textMap" | "boolean" | "number" | "text" | "null";

/** Where the saved jsonConfig and the connector form disagree, i.e. what the form silently changes. */
export type JsonConfigMismatch =
  | { kind: "invalidJson" }
  | { kind: "unknownKey"; key: string; value: unknown }
  | { kind: "invalidOption"; key: string; value: unknown; options: unknown[] }
  | { kind: "droppedOptions"; key: string; value: unknown[]; options: unknown[] }
  | { kind: "wrongType"; key: string; value: unknown; found: JsonType; expected: JsonType }
  /** A template field the form skips: its saved value, when there is one, is lost on the next edit. */
  | { kind: "unsupportedField"; key: string; reason: "type" | "label"; type: string; value?: unknown }
  | { kind: "missingField"; key: string; defaultValue: ReturnType<typeof getDefaultValue> };

function jsonTypeOf(value: unknown): JsonType {
  if (value === null) return "null";
  if (Array.isArray(value)) return "list";
  if (typeof value === "object") return "object";
  if (typeof value === "boolean") return "boolean";
  if (typeof value === "number") return "number";
  return "text";
}

function expectedType(type: Field["type"]): JsonType {
  switch (type) {
    case "list":
    case "multiselect":
      return "list";
    case "stringMap":
      return "textMap";
    case "boolean":
    case "checkbox":
      return "boolean";
    case "number":
      return "number";
    default:
      return "text";
  }
}

function hasExpectedType(type: Field["type"], value: unknown): boolean {
  if (value === null) return false;
  switch (expectedType(type)) {
    case "list":
      return Array.isArray(value);
    case "textMap":
      // the string map input turns any value that is not a text into one as soon as it mounts
      return (
        typeof value === "object" &&
        !Array.isArray(value) &&
        Object.values(value).every((entry) => typeof entry === "string")
      );
    case "boolean":
      return typeof value === "boolean";
    case "number":
      // the form saves numeric strings as numbers, and keeps an empty value as it is
      return (
        typeof value === "number" ||
        (typeof value === "string" && (value === "" || (value.trim() !== "" && Number.isFinite(Number(value)))))
      );
    default:
      return typeof value === "string" || typeof value === "number" || typeof value === "boolean";
  }
}

function fieldMismatch(field: Field, value: unknown): JsonConfigMismatch | null {
  const key = field.name;
  const options = Array.isArray(field.values) ? field.values.map((option) => option.value) : [];
  if (field.type === "select" && options.length > 0) {
    return options.some((option) => option === value) ? null : { kind: "invalidOption", key, value, options };
  }
  if (!hasExpectedType(field.type, value)) {
    return { kind: "wrongType", key, value, found: jsonTypeOf(value), expected: expectedType(field.type) };
  }
  if (field.type === "multiselect" && options.length > 0 && Array.isArray(value)) {
    const dropped = value.filter((item) => !options.some((option) => option === item));
    return dropped.length > 0 ? { kind: "droppedOptions", key, value: dropped, options } : null;
  }
  return null;
}

/**
 * Compares a saved jsonConfig with the connector form it is loaded into. Read it as the list of
 * changes the form makes on its own: what it drops, replaces or fills with a default.
 */
export function findJsonConfigMismatches(template: Template, jsonConfig: string): JsonConfigMismatch[] {
  const config = parseJsonConfig(jsonConfig);
  if (!config) return [{ kind: "invalidJson" }];

  const mismatches: JsonConfigMismatch[] = [];
  const knownKeys = new Set<string>();
  const fields: Partial<Field>[] = Array.isArray(template.fields) ? template.fields : [];

  fields.forEach((field) => {
    if (!field || typeof field.name !== "string") return;
    knownKeys.add(field.name);
    if (!isRenderableField(field)) {
      mismatches.push({
        kind: "unsupportedField",
        key: field.name,
        reason: isSupportedFieldType(field.type) ? "label" : "type",
        type: String(field.type),
        value: config[field.name],
      });
      return;
    }
    const value = config[field.name];
    if (value === undefined) {
      mismatches.push({ kind: "missingField", key: field.name, defaultValue: getDefaultValue(field) });
      return;
    }
    const mismatch = fieldMismatch(field, value);
    if (mismatch) mismatches.push(mismatch);
  });

  Object.entries(config).forEach(([key, value]) => {
    if (!knownKeys.has(key)) mismatches.push({ kind: "unknownKey", key, value });
  });

  return mismatches;
}
