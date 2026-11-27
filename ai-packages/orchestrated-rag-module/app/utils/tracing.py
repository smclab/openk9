#
# Copyright (c) 2020-present SMC Treviso s.r.l. All rights reserved.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#

from pydantic_ai.models.instrumented import InstrumentationSettings


class PhoenixInstrumentationSettings(InstrumentationSettings):
    """Instrumentation settings that write the tool results as Phoenix reads them.

    PydanticAI puts all the tool results of a request in one ``user`` message,
    with the content under ``result``. Phoenix follows the GenAI conventions: it
    reads the content under ``response`` and keeps one tool result per message,
    the last one. Here every tool result becomes a ``tool`` message of its own,
    with its id and its content under ``response``.

    The rewrite happens while the span attributes are written, not in a span
    processor: the provider ``phoenix.otel.register`` builds exports each span
    as soon as it ends, before any processor added later could see it. Only
    the telemetry changes, the messages sent to the model are untouched.
    """

    def messages_to_otel_messages(self, messages):
        result = []
        for message in super().messages_to_otel_messages(messages):
            parts = message["parts"]
            if message["role"] != "user" or not any(
                part.get("type") == "tool_call_response" for part in parts
            ):
                result.append(message)
                continue
            others = []
            for part in parts:
                if part.get("type") != "tool_call_response":
                    others.append(part)
                    continue
                if others:
                    result.append({**message, "parts": others})
                    others = []
                part = dict(part)
                if "result" in part:
                    part["response"] = part.pop("result")
                result.append({"role": "tool", "parts": [part]})
            if others:
                result.append({**message, "parts": others})
        return result
