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

export const EMPTY_CUSTOM_SETTINGS = "{}";

export type CustomSettings = { kind: "empty" } | { kind: "valid"; settings: string } | { kind: "invalid" };

/** The custom settings of a new data index are a JSON object; an empty one asks for nothing. */
export function parseCustomSettings(value: string | null | undefined): CustomSettings {
  const text = value?.trim() ?? "";
  if (text === "") return { kind: "empty" };
  try {
    const parsed: unknown = JSON.parse(text);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return { kind: "invalid" };
    return Object.keys(parsed).length === 0 ? { kind: "empty" } : { kind: "valid", settings: text };
  } catch {
    return { kind: "invalid" };
  }
}

/** What goes in the `settings` of the data index to create: nothing unless some setting is asked for. */
export function customSettingsToSend(value: string | null | undefined): string | undefined {
  const parsed = parseCustomSettings(value);
  return parsed.kind === "valid" ? parsed.settings : undefined;
}

/** The backend wraps a search engine refusal, such as a custom setting it does not know, in Java exceptions: keep only its reasons. */
export function searchEngineReason(message: string): string {
  const validation = /Validation Failed: (.+?);\]/.exec(message);
  if (validation) return validation[1];
  // the real cause can be in a nested exception, and the backend repeats each exception
  const reasons = new Set(
    Array.from(message.matchAll(/OpenSearch exception \[type=[^,\]]+, reason=(.+?)\]\](?!\])/g), (match) => match[1]),
  );
  return reasons.size > 0 ? Array.from(reasons).join(": ") : message;
}
