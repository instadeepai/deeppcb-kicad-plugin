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

FIXTURES = REPO_ROOT / "tests" / "fixtures"
INELIGIBLE_FIXTURE = FIXTURES / "board_pending_ineligible.json"
RUNNING_FIXTURE = FIXTURES / "board_running.json"
PAUSED_FIXTURE = FIXTURES / "board_paused.json"
CONTINUED_FIXTURE = FIXTURES / "board_continued.json"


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


def confirm_result(status: int, text: str) -> dict:
    """A confirm answer as http_helpers.make_request returns it."""
    result = {"status": status, "success": 200 <= status < 300, "response": text}
    if not result["success"]:
        body = contracts.parse_json(text) if text else None
        body = body if isinstance(body, dict) else None
        result["error_code"] = body.get("errorCode") if body else None
        result["error_message"] = body.get("errorMessage") if body else None
        result["error_body"] = body
        if body and "errorMessage" in body:
            result["response"] = body["errorMessage"]
    return result


class BoardSubmitResponseTest(unittest.TestCase):
    def test_insufficient_balance_body(self):
        # AC-2.2, AC-4.2: the spec's 400 body keeps the server's message and
        # the figures anakin puts beside errorCode, as Decimal.
        text = (
            '{"statusCode": 400, "status": "failure",'
            ' "errorCode": "Board.Errors.InsufficientBalance",'
            ' "errorMessage": "This run needs 45 credits; your balance is 0 credits.'
            " Open the DeepPCB web app and accept the Terms of Service to receive"
            ' your welcome credits.", "creditsNeeded": 45.0, "balanceInCredits": 0.0}'
        )
        response = contracts.BoardSubmitResponse.from_result(confirm_result(400, text))
        self.assertFalse(response.success)
        self.assertEqual(response.status, 400)
        self.assertEqual(response.error_code, "Board.Errors.InsufficientBalance")
        self.assertEqual(response.message, json.loads(text)["errorMessage"])
        self.assertEqual(response.credits_needed, Decimal("45.0"))
        self.assertEqual(response.balance_in_credits, Decimal("0.0"))
        self.assertIsInstance(response.credits_needed, Decimal)
        self.assertIsNone(response.credits_reserved)

    def test_accepted_body_credits_reserved(self):
        # AC-2.10: the 200 body's run.creditsReserved, exact.
        response = contracts.BoardSubmitResponse.from_result(
            confirm_result(
                200,
                '{"routingAnomalies": [], "placementAnomalies": [],'
                ' "run": {"creditsReserved": 45.0}}',
            )
        )
        self.assertTrue(response.success)
        self.assertEqual(response.credits_reserved, Decimal("45.0"))
        self.assertIsInstance(response.credits_reserved, Decimal)
        self.assertEqual(response.message, "")
        self.assertIsNone(response.error_code)

    def test_free_run_reserved_none(self):
        # AC-2.10, FR-2: a free run's 200 body carries run null. A 200 body
        # that is not the expected JSON still means the server took the
        # confirm, and never raises.
        for text in (
            '{"routingAnomalies": [], "placementAnomalies": [], "run": null}',
            "{}",
            "",
            "not json",
            '{"run": {"creditsReserved": "abc"}}',
        ):
            with self.subTest(text=text):
                response = contracts.BoardSubmitResponse.from_result(
                    confirm_result(200, text)
                )
                self.assertTrue(response.success)
                self.assertIsNone(response.credits_reserved)

    def test_conflict_codes(self):
        # AC-2.6, AC-2.8, AC-2.11: 409 answers keep their code for the start
        # to classify; a body with no errorMessage gives "", never the body.
        conflict = contracts.BoardSubmitResponse.from_result(
            confirm_result(
                409,
                '{"errorCode": "Common.Errors.ConcurrencyConflict",'
                ' "errorMessage": "Your balance changed. Try again."}',
            )
        )
        self.assertEqual(conflict.status, 409)
        self.assertEqual(conflict.error_code, "Common.Errors.ConcurrencyConflict")
        self.assertEqual(conflict.message, "Your balance changed. Try again.")
        self.assertIsNone(conflict.credits_needed)

        taken = contracts.BoardSubmitResponse.from_result(
            confirm_result(409, '{"errorCode": "Board.Errors.BoardCantBeConfirmed"}')
        )
        self.assertEqual(taken.error_code, "Board.Errors.BoardCantBeConfirmed")
        self.assertEqual(taken.message, "")

        for result in (
            confirm_result(401, ""),
            {"status": 408, "success": False, "response": "Request timed out."},
        ):
            with self.subTest(status=result["status"]):
                response = contracts.BoardSubmitResponse.from_result(result)
                self.assertFalse(response.success)
                self.assertIsNone(response.error_code)
                self.assertEqual(response.message, "")


class BoardStopResponseTest(unittest.TestCase):
    def test_from_result(self):
        # AC-3.8, AC-3.13, F-6: the Stop's answer keeps the status, the code
        # and the server's message, and never raises.
        accepted = contracts.BoardStopResponse.from_result(confirm_result(202, ""))
        self.assertTrue(accepted.success)
        self.assertEqual(accepted.status, 202)
        self.assertIsNone(accepted.error_code)
        self.assertEqual(accepted.message, "")

        # The spec's 3 refusal codes, bodies as JSON text (API Endpoints, Stop
        # a run).
        for code in (
            "Board.Errors.BoardRunHasNotStarted",
            "Board.Errors.BoardIsAboutToFinishProcessing",
            "Board.Errors.BoardWorkflowMustBeRunning",
        ):
            with self.subTest(code=code):
                text = json.dumps({"errorCode": code, "errorMessage": "Refused."})
                response = contracts.BoardStopResponse.from_result(
                    confirm_result(409, text)
                )
                self.assertFalse(response.success)
                self.assertEqual(response.status, 409)
                self.assertEqual(response.error_code, code)
                self.assertEqual(response.message, "Refused.")

        # eqx X-4: a board the key cannot see keeps the server's sentence.
        refused = contracts.BoardStopResponse.from_result(
            confirm_result(
                403,
                '{"errorCode": "Common.Errors.NotAuthorized",'
                ' "errorMessage": "User is not allowed to perform this action"}',
            )
        )
        self.assertEqual(refused.error_code, "Common.Errors.NotAuthorized")
        self.assertEqual(refused.message, "User is not allowed to perform this action")

        # Review C-2: a code that is not text reads None, and the message
        # stays, so stop_run maps a refusal instead of raising on its lookup.
        for code in ({"a": 1}, ["a"], 5):
            with self.subTest(code=code):
                text = json.dumps({"errorCode": code, "errorMessage": "Refused."})
                response = contracts.BoardStopResponse.from_result(
                    confirm_result(409, text)
                )
                self.assertFalse(response.success)
                self.assertIsNone(response.error_code)
                self.assertEqual(response.message, "Refused.")

        # A gateway 504 with no body, and the synthetic answers make_request
        # builds for a timeout or a dead network: no error_code key at all.
        for result in (
            confirm_result(504, ""),
            {"status": 408, "success": False, "response": "Request timed out."},
            {"status": 503, "success": False, "response": "Connection failed: x"},
        ):
            with self.subTest(status=result["status"]):
                response = contracts.BoardStopResponse.from_result(result)
                self.assertFalse(response.success)
                self.assertEqual(response.status, result["status"])
                self.assertIsNone(response.error_code)
                self.assertEqual(response.message, "")


class WorkflowTest(unittest.TestCase):
    def test_credits_reserved_decimal(self):
        # AC-2.10, FR-6: the entry's reserved credits stay exact; an entry
        # with no number reads None.
        board = board_from_text(
            '{"boardStatus": "Starting", "workflow": {"jobType": "Routing",'
            ' "creditsReserved": 44.996, "revisions": []}, "workflows": []}'
        )
        self.assertEqual(board.workflow.credits_reserved, Decimal("44.996"))
        self.assertIsInstance(board.workflow.credits_reserved, Decimal)
        empty = contracts.Workflow.from_dict({"jobType": "Routing"})
        self.assertIsNone(empty.credits_reserved)

    def test_new_fields(self):
        # AC-3.1, AC-3.2, AC-3.6, R-7: the entry's id, its start and end as
        # aware UTC times from 7 fraction digits, and the entry it continues;
        # the batch timeout is gone (FR-7).
        board = board_from_text(RUNNING_FIXTURE.read_text(encoding="utf-8"))
        entry = board.newest_workflow()
        self.assertEqual(entry.id, "00000000-0000-0000-0000-000000000001")
        self.assertEqual(entry.started_on, utc(2026, 12, 13, 10, 0, 0, 123456))
        self.assertEqual(entry.ends_on, utc(2026, 12, 13, 10, 20, 0, 123456))
        self.assertEqual((entry.ends_on - entry.started_on).total_seconds(), 1200)
        self.assertIsNone(entry.continues_workflow_id)
        self.assertEqual(entry.credits_reserved, Decimal("20.0"))
        self.assertFalse(hasattr(entry, "workflow_timeout"))
        self.assertIsNone(board.awaits_system_resume_until)

        continued = board_from_text(CONTINUED_FIXTURE.read_text(encoding="utf-8"))
        head, continuation = continued.workflows
        self.assertEqual(continuation.continues_workflow_id, head.id)
        self.assertEqual(continuation.credits_reserved, Decimal("0.0"))
        self.assertIs(continued.newest_workflow(), continuation)

        # AC-3.4: no start reported yet.
        pending = contracts.Workflow.from_dict(
            {"jobType": "Routing", "startedOn": None, "endsOn": None}
        )
        self.assertIsNone(pending.started_on)
        self.assertIsNone(pending.ends_on)
        self.assertIsNone(pending.id)


class BoardPauseTest(unittest.TestCase):
    def test_awaits_system_resume_until(self):
        # AC-3.11: the pause deadline as an aware UTC time; a board read with
        # the field null or missing reads None.
        paused = board_from_text(PAUSED_FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(paused.board_status, "Stopped")
        self.assertEqual(
            paused.awaits_system_resume_until, utc(2026, 12, 13, 12, 8, 35, 123456)
        )
        for text in (
            '{"boardStatus": "Running", "awaitsSystemResumeUntil": null}',
            '{"boardStatus": "Running"}',
        ):
            with self.subTest(text=text):
                self.assertIsNone(board_from_text(text).awaits_system_resume_until)


def chain_board(*entries):
    """A Running board whose workflows are (id, continuesWorkflowId) pairs,
    oldest first, each reserving 10 credits unless it continues another."""
    workflows = [
        {
            "id": entry_id,
            "jobType": "Routing",
            "creditsReserved": 0.0 if continues else 10.0,
            "continuesWorkflowId": continues,
            "revisions": [],
        }
        for entry_id, continues in entries
    ]
    return board_from_text(
        json.dumps({"boardStatus": "Running", "workflows": workflows})
    )


class BudgetWorkflowTest(unittest.TestCase):
    def test_chain_head(self):
        # AC-3.6, F-2: the budget comes from the head of the newest entry's
        # continuesWorkflowId chain, never workflows[0] or an earlier run.
        cases = {
            "single": ([("A", None)], "A"),
            "A then B": ([("A", None), ("B", "A")], "A"),
            "A, B, C": ([("A", None), ("B", "A"), ("C", "B")], "A"),
            "an earlier unrelated run": ([("X", None), ("A", None)], "A"),
            "an earlier run, then A and B": (
                [("X", None), ("A", None), ("B", "A")],
                "A",
            ),
        }
        for name, (entries, head_id) in cases.items():
            with self.subTest(case=name):
                head = chain_board(*entries).budget_workflow()
                self.assertEqual(head.id, head_id)
        # A broken chain, a loop and a board with no entry give None.
        for name, entries in {
            "broken chain": [("B", "A")],
            "broken after an earlier run": [("X", None), ("C", "B")],
            "loop": [("A", "B"), ("B", "A")],
            "self loop": [("A", "A")],
            "no entry": [],
        }.items():
            with self.subTest(case=name):
                self.assertIsNone(chain_board(*entries).budget_workflow())


class BoardPredicatesTest(unittest.TestCase):
    def test_statuses(self):
        # FR-7, AC-2.10, AC-3.9, AC-3.10: each server status answers one
        # predicate; a status this plugin does not know answers none.
        expected = {
            "Pending": "is_pre_run",
            "Starting": "is_starting",
            "Running": "is_running",
            "ReceivingRevisions": "is_running",
            "Stopped": "is_finished",
            "StopFailed": "is_finished",
            "Failed": "is_finished",
            "Done": "is_finished",
            "StopRequested": "is_stopping",
            "SomethingNew": None,
        }
        predicates = (
            "is_pre_run",
            "is_starting",
            "is_running",
            "is_finished",
            "is_stopping",
        )
        for status, true_one in expected.items():
            board = board_from_text(json.dumps({"boardStatus": status}))
            for name in predicates:
                with self.subTest(status=status, predicate=name):
                    self.assertEqual(getattr(board, name)(), name == true_one)


class StatusTuplesTest(unittest.TestCase):
    def test_vocabulary(self):
        # FR-7: no "Created" (the server never sends it), StopFailed is a
        # finished state, Starting is its own tuple, and ACTIVE_STATES keeps
        # its members so auto-render is unchanged.
        self.assertIn("StopFailed", contracts.TERMINAL_STATES)
        for states in (
            contracts.PRE_RUN_STATES,
            contracts.STARTING_STATES,
            contracts.RUNNING_STATES,
            contracts.ACTIVE_STATES,
            contracts.TERMINAL_STATES,
        ):
            self.assertNotIn("Created", states)
        self.assertEqual(contracts.PRE_RUN_STATES, ("Pending",))
        self.assertIn("Starting", contracts.STARTING_STATES)
        self.assertEqual(
            set(contracts.RUNNING_STATES), {"Running", "ReceivingRevisions"}
        )
        self.assertEqual(
            set(contracts.ACTIVE_STATES), {"Running", "ReceivingRevisions", "Starting"}
        )

    def test_stopping_polls_fast(self):
        # AC-3.9: StopRequested joins the fast poll tuple, which story 6
        # points poll_interval_seconds at, yet stays out of ACTIVE_STATES,
        # which also enables Stop and auto-render.
        self.assertEqual(contracts.STOPPING_STATES, ("StopRequested",))
        self.assertIn("StopRequested", contracts.FAST_POLL_STATES)
        self.assertNotIn("StopRequested", contracts.ACTIVE_STATES)
        self.assertEqual(
            set(contracts.FAST_POLL_STATES),
            set(contracts.ACTIVE_STATES) | {"StopRequested"},
        )


if __name__ == "__main__":
    unittest.main()
