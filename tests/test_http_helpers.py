# Copyright 2026 InstaDeep Ltd. All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import sys
import unittest
from decimal import Decimal
from unittest import mock

import requests

from package_loader import ROOT_PACKAGE, load_package_module

http = load_package_module("helpers.http_helpers")
client_module = load_package_module("helpers.client")

URL = "https://api.example.test/api/v1"


class FakeSession:
    """Records each request and answers with one canned response or error."""

    def __init__(self, status=200, text="", error=None):
        self.status = status
        self.text = text
        self.error = error
        self.calls = []

    def request(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return mock.Mock(status_code=self.status, text=self.text)


def get(session, **kwargs):
    return http.make_request(
        "GET", f"{URL}/boards/b1", headers={}, session=session, **kwargs
    )


class PackageLoaderTest(unittest.TestCase):
    def test_no_wx_pcbnew_or_package_init(self):
        # NFH-1: package modules load for tests with no wx, no pcbnew, and
        # without running helpers/__init__.py (which imports the wx panels).
        self.assertNotIn("wx", sys.modules)
        self.assertNotIn("pcbnew", sys.modules)
        helpers_package = sys.modules[f"{ROOT_PACKAGE}.helpers"]
        self.assertFalse(hasattr(helpers_package, "DeepPCBClient"))


class MakeRequestTest(unittest.TestCase):
    def test_error_fields(self):
        # EC-3, FR-5: a non-2xx answer keeps the body's code, message and
        # fields, credits as Decimal; `response` keeps today's message text.
        body = (
            '{"errorCode": "Board.Errors.InsufficientBalance",'
            ' "errorMessage": "This run needs 45 credits.", "balance": 44.996}'
        )
        result = get(FakeSession(400, body))
        self.assertEqual(result["status"], 400)
        self.assertFalse(result["success"])
        self.assertEqual(result["response"], "This run needs 45 credits.")
        self.assertEqual(result["error_code"], "Board.Errors.InsufficientBalance")
        self.assertEqual(result["error_message"], "This run needs 45 credits.")
        self.assertEqual(result["error_body"]["balance"], Decimal("44.996"))

    def test_error_fields_without_json_body(self):
        # EC-3: a gateway 503 with a plain-text body has no code to key on.
        result = get(FakeSession(503, "Service Unavailable"))
        self.assertEqual(result["response"], "Service Unavailable")
        self.assertIsNone(result["error_code"])
        self.assertIsNone(result["error_message"])
        self.assertIsNone(result["error_body"])

    def test_success_has_no_error_fields(self):
        # EC-3: a 2xx answer keeps today's three keys.
        result = get(FakeSession(200, '{"boardStatus": "Pending"}'))
        self.assertEqual(
            result,
            {"status": 200, "response": '{"boardStatus": "Pending"}', "success": True},
        )

    def test_timeout_dict(self):
        # NFH-3: a read that times out returns the synthetic 408, never raises.
        result = get(FakeSession(error=requests.exceptions.Timeout()))
        self.assertEqual(
            result, {"status": 408, "response": "Request timed out.", "success": False}
        )

    def test_none_timeout_uses_default(self):
        # NFH-3: requests waits forever on timeout=None; make_request never
        # passes it on.
        session = FakeSession(200, "{}")
        get(session, timeout=None)
        self.assertEqual(session.calls[0]["timeout"], http.DEFAULT_TIMEOUT)

    def test_given_session_replaces_shared_one(self):
        # F-6: callers pick the session, so a money call can avoid replays.
        session = FakeSession(200, "{}")
        with mock.patch.object(http, "get_session") as shared:
            get(session)
        shared.assert_not_called()
        self.assertEqual(len(session.calls), 1)


class CheckBoardStatusTest(unittest.TestCase):
    def test_defaults_keep_shared_session_and_30_seconds(self):
        # NFH-3: the board read keeps today's session and timeout by default.
        session = FakeSession(200, "{}")
        with mock.patch.object(http, "get_session", return_value=session):
            http.check_board_status("b1", URL, "key")
        self.assertEqual(session.calls[0]["timeout"], 30)
        self.assertEqual(session.calls[0]["url"], f"{URL}/boards/b1")

    def test_passes_session_and_timeout(self):
        # NFH-3: the start flow reads with its own session and a short timeout.
        session = FakeSession(200, "{}")
        http.check_board_status("b1", URL, "key", session=session, timeout=10)
        self.assertEqual(session.calls[0]["timeout"], 10)


class ClientCheckBoardStatusTest(unittest.TestCase):
    def read(self, session, **kwargs):
        client = client_module.DeepPCBClient(URL, "key")
        with mock.patch.object(http, "get_session", return_value=session):
            return client.check_board_status("b1", **kwargs)

    def test_parses_credits_as_decimal(self):
        # FR-6: the board body goes through parse_json.
        body = '{"boardStatus": "Pending", "boardPId": "p1", "capCredits": 0.29}'
        response = self.read(FakeSession(200, body))
        self.assertTrue(response.success)
        self.assertEqual(response.board.board_status, "Pending")
        self.assertEqual(response.board.cap_credits, Decimal("0.29"))
        self.assertEqual(response.board.raw["capCredits"], Decimal("0.29"))

    def test_malformed_body_is_a_failed_read(self):
        # NFH-3: a bad 200 body fails the read instead of raising into the tick.
        bodies = (
            "not json",
            "[1, 2]",
            "null",
            '{"workflows": [null]}',
            '{"capCredits": 1e999999999999999999999}',
        )
        for body in bodies:
            with self.subTest(body=body):
                response = self.read(FakeSession(200, body))
                self.assertFalse(response.success)
                self.assertIsNone(response.board)
                self.assertTrue(response.error.startswith("Failed to parse board data"))

    def test_passes_error_code(self):
        # EC-3: the panel keys on the board read's error code.
        body = (
            '{"errorCode": "Board.Errors.BoardNotFound", "errorMessage": "Not found."}'
        )
        response = self.read(FakeSession(404, body))
        self.assertFalse(response.success)
        self.assertEqual(response.status, 404)
        self.assertEqual(response.error_code, "Board.Errors.BoardNotFound")
        self.assertEqual(response.error, "Not found.")

    def test_none_timeout_reads_with_default(self):
        # NFH-3: the client's timeout=None never reaches requests.
        session = FakeSession(200, "{}")
        self.read(session, timeout=None)
        self.assertEqual(session.calls[0]["timeout"], http.DEFAULT_TIMEOUT)

    def test_no_retry_reads_on_no_retry_session(self):
        # F-6: retry=False reads on the session that never replays.
        no_retry = FakeSession(200, "{}")
        shared = FakeSession(200, "{}")
        with mock.patch.object(http, "get_no_retry_session", return_value=no_retry):
            self.read(shared, retry=False, timeout=10)
        self.assertEqual(len(no_retry.calls), 1)
        self.assertEqual(no_retry.calls[0]["timeout"], 10)
        self.assertEqual(shared.calls, [])


class SubmitBoardTest(unittest.TestCase):
    def test_uses_no_retry_session(self):
        # F-6, FR-2: confirm goes out once, on the session that never replays,
        # with the credits body and nothing else.
        no_retry = FakeSession(200, "{}")
        shared = FakeSession(200, "{}")
        with mock.patch.object(
            http, "get_no_retry_session", return_value=no_retry
        ), mock.patch.object(http, "get_session", return_value=shared):
            result = http.submit_board(
                "b1", {"jobType": "Routing", "credits": 45}, URL, "key"
            )
        self.assertTrue(result["success"])
        self.assertEqual(shared.calls, [])
        self.assertEqual(len(no_retry.calls), 1)
        call = no_retry.calls[0]
        self.assertEqual(call["method"], "PATCH")
        self.assertEqual(call["url"], f"{URL}/boards/b1/confirm")
        self.assertEqual(call["json"], {"jobType": "Routing", "credits": 45})

    def test_client_sends_whole_credits_without_minutes(self):
        # FR-2, FR-7: the client builds the confirm body from whole credits
        # and stops reading the recommended batch timeout.
        no_retry = FakeSession(200, "{}")
        client = client_module.DeepPCBClient(URL, "key")
        with mock.patch.object(
            http, "get_no_retry_session", return_value=no_retry
        ), mock.patch.object(http, "get_recommended_max_batch_timeout") as batch:
            response = client.submit_board("b1", Decimal("45"), "Routing")
        batch.assert_not_called()
        self.assertTrue(response.success)
        body = no_retry.calls[0]["json"]
        self.assertEqual(body, {"jobType": "Routing", "credits": 45})
        self.assertIsInstance(body["credits"], int)


class StopBoardTest(unittest.TestCase):
    def test_uses_no_retry_session(self):
        # F-6, R-3, AC-3.13: Stop goes out once, on the session that never
        # replays, with no body; the client parses the answer through
        # BoardStopResponse.from_result.
        no_retry = FakeSession(202, "")
        shared = FakeSession(202, "")
        client = client_module.DeepPCBClient(URL, "key")
        with mock.patch.object(
            http, "get_no_retry_session", return_value=no_retry
        ), mock.patch.object(http, "get_session", return_value=shared):
            response = client.stop_board("b1")
        self.assertTrue(response.success)
        self.assertEqual(shared.calls, [])
        self.assertEqual(len(no_retry.calls), 1)
        call = no_retry.calls[0]
        self.assertEqual(call["method"], "PATCH")
        self.assertEqual(call["url"], f"{URL}/boards/b1/stop")
        self.assertIsNone(call["json"])

        body = (
            '{"errorCode": "Board.Errors.BoardWorkflowMustBeRunning",'
            ' "errorMessage": "Board workflow must be running"}'
        )
        with mock.patch.object(
            http, "get_no_retry_session", return_value=FakeSession(409, body)
        ):
            refused = client.stop_board("b1")
        self.assertFalse(refused.success)
        self.assertEqual(refused.error_code, "Board.Errors.BoardWorkflowMustBeRunning")
        self.assertEqual(refused.message, "Board workflow must be running")


class GetRunEstimateTest(unittest.TestCase):
    def test_reads_routing_estimate_on_shared_session(self):
        # FR-1: a GET for the Routing job, which the shared session may replay.
        body = '{"isFree": false, "balanceInCredits": 44.996, "capCredits": 5000.0}'
        shared = FakeSession(200, body)
        client = client_module.DeepPCBClient(URL, "key")
        with mock.patch.object(http, "get_session", return_value=shared):
            response = client.get_run_estimate("b1")
        call = shared.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], f"{URL}/boards/b1/run-estimate")
        self.assertEqual(call["params"], {"jobType": "Routing"})
        self.assertTrue(response.success)
        self.assertEqual(response.estimate.balance_in_credits, Decimal("44.996"))

    def test_refusal_keeps_status_and_code(self):
        # AC-1.8: the panel tells a refused key from a missing board.
        body = '{"errorCode": "Board.Errors.BoardNotFound", "errorMessage": "Gone."}'
        client = client_module.DeepPCBClient(URL, "key")
        with mock.patch.object(
            http, "get_session", return_value=FakeSession(404, body)
        ):
            response = client.get_run_estimate("b1")
        self.assertFalse(response.success)
        self.assertEqual(response.status, 404)
        self.assertEqual(response.error_code, "Board.Errors.BoardNotFound")


if __name__ == "__main__":
    unittest.main()
