"""
Copyright (c) 2020-present SMC Treviso s.r.l. All rights reserved.

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""

import json
import os
import sys

import pytest
import requests

APP_DIR = os.path.join(os.path.dirname(__file__), "..", "app")

sys.path.insert(0, APP_DIR)

from rest_api import data_extraction  # noqa: E402
from rest_api.data_extraction import DataExtraction  # noqa: E402
from rest_api.util import utility  # noqa: E402

API_URL = "http://rest.example/items"


def make_response(url: str, content_type: str, body: str) -> requests.Response:
    response = requests.Response()
    response.status_code = 200
    response._content = body.encode("utf-8")
    response.headers["content-type"] = content_type
    response.url = url
    response.request = requests.Request("GET", url).prepare()
    return response


@pytest.fixture
def api(monkeypatch):
    """Serves one canned response and records what is posted to ingestion.

    Payloads go through json.dumps exactly as requests does with ``json=``,
    so anything that is not JSON-serializable fails here as it would live.
    """
    state = {"response": None, "posted": []}

    def fake_request(method, url, auth=None, params=None):
        return state["response"]

    def fake_post(url, **kwargs):
        state["posted"].append(json.loads(json.dumps(kwargs["json"], allow_nan=False)))
        ok = requests.Response()
        ok.status_code = 200
        return ok

    monkeypatch.setattr(data_extraction.requests, "request", fake_request)
    monkeypatch.setattr(utility.requests, "post", fake_post)
    return state


def run_extraction(request) -> None:
    DataExtraction([request], None, 0, 1, "schedule", "tenant").extract_recent()


def documents(posted: list[dict]) -> list[dict]:
    return [payload for payload in posted if payload.get("type") is None]


def types(posted: list[dict]) -> list:
    return [payload.get("type") for payload in posted]


def test_item_list_of_objects_sends_one_document_per_item(api):
    api["response"] = make_response(API_URL, "application/json", json.dumps({"results": [{"id": 1}, {"id": 2}]}))

    run_extraction({"requestUrl": API_URL, "requestItemList": "results"})

    docs = documents(api["posted"])
    assert [doc["datasourcePayload"]["restApiData"]["item"] for doc in docs] == [{"id": 1}, {"id": 2}]
    assert len({doc["contentId"] for doc in docs}) == 2
    assert types(api["posted"]) == [None, None, "LAST"]


def test_item_list_of_strings_is_serializable(api):
    api["response"] = make_response(API_URL, "application/json", json.dumps({"results": ["alpha", "beta"]}))

    run_extraction({"requestUrl": API_URL, "requestItemList": "results"})

    docs = documents(api["posted"])
    assert [doc["datasourcePayload"]["restApiData"]["item"] for doc in docs] == ["alpha", "beta"]
    assert len({doc["contentId"] for doc in docs}) == 2


def test_empty_item_list_key_reads_top_level_array(api):
    api["response"] = make_response(API_URL, "application/json", json.dumps([{"id": 1}, {"id": 2}, {"id": 3}]))

    run_extraction({"requestUrl": API_URL, "requestItemList": ""})

    docs = documents(api["posted"])
    assert [doc["datasourcePayload"]["restApiData"]["item"] for doc in docs] == [{"id": 1}, {"id": 2}, {"id": 3}]
    assert len({doc["contentId"] for doc in docs}) == 3
    assert types(api["posted"]) == [None, None, None, "LAST"]


def test_item_content_ids_are_stable_between_runs(api):
    body = json.dumps({"results": [{"id": 1}, {"id": 2}]})

    api["response"] = make_response(API_URL, "application/json", body)
    run_extraction({"requestUrl": API_URL, "requestItemList": "results"})
    first = [doc["contentId"] for doc in documents(api["posted"])]

    api["posted"].clear()
    api["response"] = make_response(API_URL, "application/json", body)
    run_extraction({"requestUrl": API_URL, "requestItemList": "results"})
    second = [doc["contentId"] for doc in documents(api["posted"])]

    assert first == second


def test_item_content_ids_differ_between_pages(api):
    body = json.dumps({"results": [{"id": 1}]})

    api["response"] = make_response(API_URL + "?page=1", "application/json", body)
    run_extraction({"requestUrl": API_URL, "requestItemList": "results"})
    api["response"] = make_response(API_URL + "?page=2", "application/json", body)
    run_extraction({"requestUrl": API_URL, "requestItemList": "results"})

    docs = documents(api["posted"])
    assert len({doc["contentId"] for doc in docs}) == 2


def test_text_plain_response_is_sent_as_text(api):
    api["response"] = make_response(API_URL, "text/plain", "hello world")

    run_extraction(API_URL)

    docs = documents(api["posted"])
    assert [doc["datasourcePayload"]["restApiData"]["item"] for doc in docs] == ["hello world"]
    assert types(api["posted"]) == [None, "LAST"]


def test_whole_object_response_is_unchanged(api):
    api["response"] = make_response(API_URL, "application/json", json.dumps({"name": "single"}))

    run_extraction(API_URL)

    docs = documents(api["posted"])
    assert [doc["datasourcePayload"]["restApiData"]["item"] for doc in docs] == [{"name": "single"}]
    assert docs[0]["contentId"] == utility.hash_string(API_URL)
