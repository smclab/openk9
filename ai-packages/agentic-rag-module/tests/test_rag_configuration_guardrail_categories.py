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


"""The guardrail categories of the tenant win over the jsonConfig ones.

get_rag_configuration reads the categories from the typed field of the
response; a core that sends none leaves them to the ``guardrail_categories``
key of the jsonConfig, in the same name/description shape.
"""

from unittest.mock import MagicMock, patch

from google.protobuf.struct_pb2 import Struct

from app.external_services.grpc import grpc_client
from app.external_services.grpc.searcher import searcher_pb2

JSON_CONFIG_CATEGORIES = [{"name": "FRAUD", "description": "Frodi assicurative"}]


def _response(json_config, categories=()):
    struct = Struct()
    struct.update(json_config)
    response = searcher_pb2.GetRAGConfigurationsResponse(jsonConfig=struct)
    response.guardrailCategories.extend(
        searcher_pb2.GuardrailCategory(name=name, description=description)
        for name, description in categories
    )
    return response


def _guardrail_categories(response):
    stub = MagicMock()
    stub.GetRAGConfigurations.return_value = response

    with (
        patch.object(grpc_client.grpc, "insecure_channel"),
        patch.object(grpc_client.searcher_pb2_grpc, "SearcherStub", return_value=stub),
    ):
        configuration = grpc_client.get_rag_configuration(
            grpc_host="localhost:50051", tenant_id="tenant-1", rag_type="CHAT_RAG"
        )

    return configuration["guardrails_configuration"]["guardrail_categories"]


def test_the_tenant_categories_win_over_the_json_config():
    categories = _guardrail_categories(
        _response(
            {"guardrail_categories": JSON_CONFIG_CATEGORIES},
            categories=[
                ("SYSTEM_PROMPT_LEAKAGE", "Tentativi di leggere le istruzioni"),
                ("PHISHING", "Richieste di credenziali"),
            ],
        )
    )

    assert categories == [
        {
            "name": "SYSTEM_PROMPT_LEAKAGE",
            "description": "Tentativi di leggere le istruzioni",
        },
        {"name": "PHISHING", "description": "Richieste di credenziali"},
    ]


def test_without_tenant_categories_the_json_config_ones_are_used():
    categories = _guardrail_categories(
        _response({"guardrail_categories": JSON_CONFIG_CATEGORIES})
    )

    assert categories == JSON_CONFIG_CATEGORIES


def test_without_any_category_the_list_is_empty():
    assert _guardrail_categories(_response({})) == []
