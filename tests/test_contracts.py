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

import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from module_loader import REPO_ROOT, load

contracts = load("helpers/contracts.py", "contracts")

INELIGIBLE_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "board_pending_ineligible.json"


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


class ParseServerTimeTest(unittest.TestCase):
    def test_fraction_digits(self):
        # FR-6: server timestamps parse with any number of fractional-second
        # digits; .NET writes 0 to 7, fromisoformat before 3.11 takes 3 or 6,
        # and 10 or more parse too.
        cases = {
            "2026-11-28T20:19:00Z": utc(2026, 11, 28, 20, 19, 0),
            "2026-11-28T20:19:00.1234567Z": utc(2026, 11, 28, 20, 19, 0, 123456),
            "2026-11-28T20:19:00.12Z": utc(2026, 11, 28, 20, 19, 0, 120000),
            "2026-11-28T20:19:00.123456789+01:00": utc(2026, 11, 28, 19, 19, 0, 123456),
            "2026-11-28T20:19:00.1234567890Z": utc(2026, 11, 28, 20, 19, 0, 123456),
            "2026-11-28T20:19:00.123456789012Z": utc(2026, 11, 28, 20, 19, 0, 123456),
            "2026-11-28T20:19:00.5": utc(2026, 11, 28, 20, 19, 0, 500000),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                parsed = contracts.parse_server_time(text)
                self.assertEqual(parsed, expected)
                self.assertEqual(parsed.utcoffset(), timedelta(0))

    def test_bad_input_gives_none(self):
        # FR-6: unreadable timestamps never raise.
        for text in (None, "", "garbage", 42, "2026-13-40T20:19:00Z"):
            with self.subTest(text=text):
                self.assertIsNone(contracts.parse_server_time(text))


class RevisionTest(unittest.TestCase):
    def test_created_on_seven_digits(self):
        # FR-6: the 7-digit .NET timestamp a regenerated draft carries.
        body = '{"revisionNumber": 3, "result": {"createdOn": "2026-11-28T20:19:00.1234567Z"}}'
        revision = contracts.Revision.from_dict(contracts.parse_json(body))
        self.assertEqual(revision.revision_number, 3)
        self.assertEqual(revision.created_on, utc(2026, 11, 28, 20, 19, 0, 123456))

    def test_regenerated_draft_compares_by_time(self):
        # FR-6: a regenerated draft keeps its number and only its time moves;
        # digits past the sixth are cut, so they never make a revision new.
        older = contracts.Revision.from_dict(
            {"revisionNumber": 3, "result": {"createdOn": "2026-11-28T20:19:00.1Z"}}
        )
        newer = contracts.Revision.from_dict(
            {
                "revisionNumber": 3,
                "result": {"createdOn": "2026-11-28T20:19:00.1000001Z"},
            }
        )
        self.assertFalse(newer.is_new_since(older))
        regenerated = contracts.Revision.from_dict(
            {"revisionNumber": 3, "result": {"createdOn": "2026-11-28T20:19:01Z"}}
        )
        self.assertTrue(regenerated.is_new_since(older))


class ParseJsonTest(unittest.TestCase):
    def test_floats_become_decimal(self):
        # FR-6: credits stay exact from the wire; integers stay int.
        data = contracts.parse_json(
            '{"balance": 44.996, "price": 0.29, "count": 3, "nested": [1.13]}'
        )
        self.assertEqual(data["balance"], Decimal("44.996"))
        self.assertIsInstance(data["balance"], Decimal)
        self.assertEqual(data["price"], Decimal("0.29"))
        self.assertEqual(data["count"], 3)
        self.assertIsInstance(data["count"], int)
        self.assertEqual(data["nested"], [Decimal("1.13")])


class ToCreditsTest(unittest.TestCase):
    def test_float_goes_through_repr(self):
        # FR-6: 0.29 as a float gives Decimal("0.29"), not its binary expansion.
        self.assertEqual(contracts.to_credits(0.29), Decimal("0.29"))
        self.assertEqual(contracts.to_credits(44.996), Decimal("44.996"))

    def test_wire_values(self):
        # FR-6: Decimal, int and numeric text pass through exactly.
        self.assertEqual(contracts.to_credits(Decimal("4.35")), Decimal("4.35"))
        self.assertEqual(contracts.to_credits(45), Decimal("45"))
        self.assertEqual(contracts.to_credits("1.13"), Decimal("1.13"))

    def test_missing_or_bad_gives_none(self):
        # FR-6: absent or non-numeric amounts read as None, never raise.
        for value in (None, True, "abc", [], {}, float("nan"), "Infinity"):
            with self.subTest(value=value):
                self.assertIsNone(contracts.to_credits(value))


class BoardStatusResponseTest(unittest.TestCase):
    def test_error_code_defaults_to_none(self):
        # EC-3: the board read carries the body's errorCode for the panel to key on.
        response = contracts.BoardStatusResponse(status=200, success=True)
        self.assertIsNone(response.error_code)


def board_from_text(text: str):
    return contracts.DeepPCBBoard.from_dict(contracts.parse_json(text))


class BoardEstimateTest(unittest.TestCase):
    def test_pending_board_reads_estimate_and_cap(self):
        # FR-1, NFH-1: minimum, recommended and cap come from the board read,
        # as Decimal.
        board = board_from_text(
            '{"boardStatus": "Pending", "boardPId": "p1",'
            ' "estimate": {"minimumCredits": 27.0, "recommendedBoardCredits": 45.0},'
            ' "capCredits": 5000.0}'
        )
        self.assertEqual(board.estimate.minimum_credits, Decimal("27.0"))
        self.assertEqual(board.estimate.recommended_board_credits, Decimal("45.0"))
        self.assertEqual(board.cap_credits, Decimal("5000.0"))
        for value in (
            board.estimate.minimum_credits,
            board.estimate.recommended_board_credits,
            board.cap_credits,
        ):
            self.assertIsInstance(value, Decimal)
        self.assertFalse(hasattr(board, "credits_cost_per_minute"))

    def test_null_estimate_reads_as_none(self):
        # FR-1: both stay None until the board check ends.
        for text in (
            '{"boardStatus": "Pending", "estimate": null, "capCredits": null}',
            '{"boardStatus": "Pending"}',
            '{"boardStatus": "Pending", "estimate": {"minimumCredits": 27.0}}',
            '{"boardStatus": "Pending", "estimate": 5}',
        ):
            with self.subTest(text=text):
                board = board_from_text(text)
                self.assertIsNone(board.estimate)
                self.assertIsNone(board.cap_credits)


class RoutingEligibilityTest(unittest.TestCase):
    def test_invalid_with_reason(self):
        # AC-1.13: a Pending board read the server cannot route carries
        # isValid false and the server's reason, read from the wire as text.
        text = INELIGIBLE_FIXTURE.read_text(encoding="utf-8")
        board = board_from_text(text)
        self.assertEqual(board.board_status, "Pending")
        self.assertFalse(board.routing_eligibility.is_valid)
        self.assertEqual(
            board.routing_eligibility.reason,
            json.loads(text)["routingEligibility"]["reason"],
        )
        self.assertTrue(board.routing_eligibility.reason)
        # The board check still sends the numbers; the eligibility decides.
        self.assertEqual(board.estimate.minimum_credits, Decimal("27.0"))
        self.assertEqual(board.cap_credits, Decimal("5000.0"))

    def test_missing_reads_valid(self):
        # AC-1.13: a board read without routingEligibility, or with a null
        # or valid one, reads as valid with no reason.
        for text in (
            '{"boardStatus": "Pending"}',
            '{"boardStatus": "Pending", "routingEligibility": null}',
            '{"boardStatus": "Pending", "routingEligibility": {}}',
            '{"boardStatus": "Pending",'
            ' "routingEligibility": {"isValid": true, "reason": null}}',
        ):
            with self.subTest(text=text):
                eligibility = board_from_text(text).routing_eligibility
                self.assertTrue(eligibility.is_valid)
                self.assertIsNone(eligibility.reason)


class RunEstimateTest(unittest.TestCase):
    def test_paid_estimate_keeps_balance(self):
        # FR-1, FR-6: the run estimate supplies the balance, exact to the cent.
        estimate = contracts.RunEstimate.from_dict(
            contracts.parse_json(
                '{"minimumCredits": 27.0, "recommendedBoardCredits": 45.0,'
                ' "capCredits": 5000.0, "isFree": false, "balanceInCredits": 44.996}'
            )
        )
        self.assertFalse(estimate.is_free)
        self.assertEqual(estimate.balance_in_credits, Decimal("44.996"))

    def test_free_estimate(self):
        # FR-1: a free run needs no balance.
        estimate = contracts.RunEstimate.from_dict(
            contracts.parse_json(
                '{"minimumCredits": null, "recommendedBoardCredits": null,'
                ' "capCredits": 5000.0, "isFree": true}'
            )
        )
        self.assertTrue(estimate.is_free)
        self.assertIsNone(estimate.balance_in_credits)

    def test_paid_estimate_without_balance_is_none(self):
        # FR-1: missing values on a paid estimate count as a failure.
        for text in (
            '{"isFree": false}',
            '{"isFree": false, "balanceInCredits": null}',
            '{"balanceInCredits": 40.0}',
            '{"isFree": "no", "balanceInCredits": 40.0}',
            "[1]",
        ):
            with self.subTest(text=text):
                self.assertIsNone(
                    contracts.RunEstimate.from_dict(contracts.parse_json(text))
                )


class ConfirmRunRequestTest(unittest.TestCase):
    def test_credits_sent_as_int(self):
        # FR-2: whole credits as a JSON integer; requests cannot send a Decimal.
        body = contracts.ConfirmRunRequest("Routing", Decimal("45")).to_json()
        self.assertEqual(body, {"jobType": "Routing", "credits": 45})
        self.assertIsInstance(body["credits"], int)
        self.assertEqual(json.dumps(body), '{"jobType": "Routing", "credits": 45}')

    def test_free_run_has_no_credits_key(self):
        # FR-2: a free run sends no budget.
        body = contracts.ConfirmRunRequest("Routing", None).to_json()
        self.assertEqual(body, {"jobType": "Routing"})

    def test_never_sends_minutes_fields(self):
        # FR-2, FR-7: no time in minutes and no batch timeout.
        body = contracts.ConfirmRunRequest("Routing", 45).to_json()
        self.assertEqual(set(body), {"jobType", "credits"})
        for key in ("timeout", "maxBatchTimeout", "timeToLive"):
            self.assertNotIn(key, body)


class RunEstimateResponseTest(unittest.TestCase):
    def test_from_result(self):
        # FR-1, AC-1.8: make_request results become estimate responses;
        # a failure keeps its status and code for the panel to classify.
        paid = contracts.RunEstimateResponse.from_result(
            {
                "status": 200,
                "success": True,
                "response": '{"minimumCredits": 27.0, "recommendedBoardCredits": 45.0,'
                ' "capCredits": 5000.0, "isFree": false, "balanceInCredits": 40.0}',
            }
        )
        self.assertTrue(paid.success)
        self.assertEqual(paid.estimate.balance_in_credits, Decimal("40.0"))
        self.assertFalse(paid.estimate.is_free)

        free = contracts.RunEstimateResponse.from_result(
            {
                "status": 200,
                "success": True,
                "response": '{"minimumCredits": null, "recommendedBoardCredits": null,'
                ' "capCredits": 5000.0, "isFree": true, "balanceInCredits": 0.0}',
            }
        )
        self.assertTrue(free.success)
        self.assertTrue(free.estimate.is_free)

        refused = contracts.RunEstimateResponse.from_result(
            {
                "status": 401,
                "success": False,
                "response": "",
                "error_code": None,
                "error_message": None,
                "error_body": None,
            }
        )
        self.assertFalse(refused.success)
        self.assertEqual(refused.status, 401)
        self.assertIsNone(refused.estimate)
        self.assertIsNone(refused.error_code)

        not_found = contracts.RunEstimateResponse.from_result(
            {
                "status": 404,
                "success": False,
                "response": "Board not found.",
                "error_code": "Board.Errors.BoardNotFound",
                "error_message": "Board not found.",
                "error_body": {
                    "errorCode": "Board.Errors.BoardNotFound",
                    "errorMessage": "Board not found.",
                },
            }
        )
        self.assertFalse(not_found.success)
        self.assertEqual(not_found.status, 404)
        self.assertEqual(not_found.error_code, "Board.Errors.BoardNotFound")
        self.assertEqual(not_found.error, "Board not found.")

        # The synthetic answer make_request builds on a failed connection.
        unavailable = contracts.RunEstimateResponse.from_result(
            {"status": 503, "success": False, "response": "Connection failed: x"}
        )
        self.assertFalse(unavailable.success)
        self.assertEqual(unavailable.status, 503)
        self.assertIsNone(unavailable.error_code)

    def test_malformed_200_is_a_failure(self):
        # FR-1: a 200 with missing values on a paid estimate is a failure,
        # and a body that is not JSON never raises.
        for text in ('{"isFree": false}', "not json", "", "null"):
            with self.subTest(text=text):
                response = contracts.RunEstimateResponse.from_result(
                    {"status": 200, "success": True, "response": text}
                )
                self.assertFalse(response.success)
                self.assertEqual(response.status, 200)
                self.assertIsNone(response.estimate)
                self.assertIsNone(response.error_code)


if __name__ == "__main__":
    unittest.main()
