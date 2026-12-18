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
import { describe, expect, test } from "vitest";
import { customSettingsToSend, parseCustomSettings, searchEngineReason } from "./customSettings";

describe("parseCustomSettings", () => {
  test.each(["", "   ", "{}", "{ }", "\n{\n}\n"])("asks for nothing with %j", (value) => {
    expect(parseCustomSettings(value)).toEqual({ kind: "empty" });
  });

  test("asks for nothing when there is no value", () => {
    expect(parseCustomSettings(null)).toEqual({ kind: "empty" });
    expect(parseCustomSettings(undefined)).toEqual({ kind: "empty" });
  });

  test("keeps an object with settings as it was written", () => {
    expect(parseCustomSettings(' {"index.number_of_replicas": 0} ')).toEqual({
      kind: "valid",
      settings: '{"index.number_of_replicas": 0}',
    });
  });

  test.each(["[1]", "[]", "0", '"text"', "null", "{not json"])("refuses %j", (value) => {
    expect(parseCustomSettings(value)).toEqual({ kind: "invalid" });
  });
});

describe("customSettingsToSend", () => {
  test("sends only an object with settings", () => {
    expect(customSettingsToSend('{"index.number_of_replicas": 0}')).toBe('{"index.number_of_replicas": 0}');
    expect(customSettingsToSend("{}")).toBeUndefined();
    expect(customSettingsToSend("{not json")).toBeUndefined();
  });
});

// messages as the backend sends them when the search engine refuses the custom settings
describe("searchEngineReason", () => {
  test.each([
    {
      message:
        "io.smallrye.mutiny.CompositeException: Multiple exceptions caught:\n\t[Exception 0] io.openk9.datasource.index.exception.CannotCreateIndexTemplateException: OpenSearchStatusException[OpenSearch exception [type=invalid_index_template_exception, reason=index_template [demo-web-template] invalid, cause [Validation Failed: 1: unknown setting [index.foo] please check that any required plugins are installed;2: expected [index.foo] to be private but it was not;]]]",
      reason:
        "1: unknown setting [index.foo] please check that any required plugins are installed;2: expected [index.foo] to be private but it was not",
    },
    {
      message:
        'io.smallrye.mutiny.CompositeException: Multiple exceptions caught:\n\t[Exception 0] io.openk9.datasource.index.exception.CannotCreateIndexTemplateException: OpenSearchStatusException[OpenSearch exception [type=settings_exception, reason=Failed to parse int setting [index.number_of_replicas] with value [abc]]]; nested: OpenSearchException[OpenSearch exception [type=number_format_exception, reason=For input string: "abc"]];',
      reason: 'Failed to parse int setting [index.number_of_replicas] with value [abc]: For input string: "abc"',
    },
    {
      message:
        "io.smallrye.mutiny.CompositeException: Multiple exceptions caught:\n\t[Exception 0] io.openk9.datasource.index.exception.CannotCreateIndexTemplateException: OpenSearchStatusException[OpenSearch exception [type=illegal_argument_exception, reason=composable template [demo-web-template] template after composition is invalid]]; nested: OpenSearchException[OpenSearch exception [type=illegal_argument_exception, reason=Custom Analyzer [mine] failed to find tokenizer under name [nope]]];\n\t[Exception 1] io.openk9.datasource.service.util.K9EntityServiceException: io.openk9.datasource.index.exception.CannotCreateIndexTemplateException: OpenSearchStatusException[OpenSearch exception [type=illegal_argument_exception, reason=composable template [demo-web-template] template after composition is invalid]]; nested: OpenSearchException[OpenSearch exception [type=illegal_argument_exception, reason=Custom Analyzer [mine] failed to find tokenizer under name [nope]]];",
      reason:
        "composable template [demo-web-template] template after composition is invalid: Custom Analyzer [mine] failed to find tokenizer under name [nope]",
    },
    { message: "the service is down", reason: "the service is down" },
  ])("keeps only $reason", ({ message, reason }) => {
    expect(searchEngineReason(message)).toBe(reason);
  });
});
