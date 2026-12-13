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
from decimal import Decimal
from unittest import mock

from module_loader import REPO_ROOT, load

contracts = load("helpers/contracts.py", "contracts")
formats = load("helpers/formats.py", "formats")
routing_jobs = load("helpers/routing_jobs.py", "routing_jobs")

PENDING_AGAIN_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "board_pending_again.json"

# The spec's 400 body (API Endpoints, Confirm a run).
INSUFFICIENT_BODY = (
    '{"statusCode": 400, "status": "failure",'
    ' "errorCode": "Board.Errors.InsufficientBalance",'
    ' "errorMessage": "This run needs 45 credits; your balance is 0 credits. Open the'
    " DeepPCB web app and accept the Terms of Service to receive your welcome"
    ' credits.", "creditsNeeded": 45.0, "balanceInCredits": 0.0}'
)
ACCEPTED_BODY = (
    '{"routingAnomalies": [], "placementAnomalies": [],'
    ' "run": {"creditsReserved": 45.0}}'
)
FREE_BODY = '{"routingAnomalies": [], "placementAnomalies": [], "run": null}'


def accepted(body: str = ACCEPTED_BODY):
    return contracts.BoardSubmitResponse.from_result(
        {"status": 200, "success": True, "response": body}
    )


def refused(status: int, body: str):
    """A non-2xx confirm answer, shaped as http_helpers.make_request shapes it."""
    try:
        error_body = contracts.parse_json(body)
    except ValueError:
        error_body = None
    if not isinstance(error_body, dict):
        error_body = None
    result = {
        "status": status,
        "success": False,
        "response": body,
        "error_code": error_body.get("errorCode") if error_body else None,
        "error_message": error_body.get("errorMessage") if error_body else None,
        "error_body": error_body,
    }
    if error_body is not None and "errorMessage" in error_body:
        result["response"] = error_body["errorMessage"]
    return contracts.BoardSubmitResponse.from_result(result)


def synthetic(status: int, text: str):
    """A timeout or network failure: make_request's answer has no error fields."""
    return contracts.BoardSubmitResponse.from_result(
        {"status": status, "success": False, "response": text}
    )


def board_text(status: str, reserved=45.0) -> str:
    entry = {"jobType": "Routing", "creditsReserved": reserved, "revisions": []}
    return json.dumps(
        {
            "boardStatus": status,
            "boardPId": "p1",
            "workflow": entry,
            "workflows": [entry],
        }
    )


def read(text: str):
    """A board read answer, the body parsed as the client parses it."""
    return contracts.BoardStatusResponse(
        status=200,
        success=True,
        board=contracts.DeepPCBBoard.from_dict(contracts.parse_json(text)),
        raw_response=text,
    )


def board_read(status: str, reserved=45.0):
    return read(board_text(status, reserved))


def failed_read():
    return contracts.BoardStatusResponse(
        status=408, success=False, error="Request timed out."
    )


class FakeClock:
    """A monotonic clock that only `sleep` (and a slow read) moves."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeClient:
    """Scripted answers and call counters. The last board answer repeats once
    the script runs out; each read moves the clock by `read_seconds`."""

    def __init__(self, confirm, reads=(), clock=None, read_seconds=0, stop=None):
        self.confirm = confirm
        self.reads = list(reads)
        self.clock = clock
        self.read_seconds = read_seconds
        self.stop = stop
        self.submits = []
        self.stops = []
        self.read_calls = []

    def submit_board(self, board_id, credits, job_type):
        self.submits.append((board_id, credits, job_type))
        return self.confirm

    def stop_board(self, board_id):
        self.stops.append(board_id)
        return self.stop

    def check_board_status(self, board_id, **kwargs):
        self.read_calls.append(kwargs)
        if self.clock is not None:
            self.clock.now += self.read_seconds
        if len(self.reads) > 1:
            return self.reads.pop(0)
        return self.reads[0]


class StartRoutingJobTest(unittest.TestCase):
    def start(self, confirm, reads=(), credits=45, read_seconds=0):
        """Run one start; F-6: every case sends exactly 1 confirm."""
        clock = FakeClock()
        client = FakeClient(confirm, reads, clock, read_seconds)
        progress = []
        result = routing_jobs.start_routing_job(
            client,
            "b1",
            credits,
            "Routing",
            on_progress=lambda percent, text: progress.append((percent, text)),
            sleep=clock.sleep,
            clock=clock.clock,
        )
        self.assertEqual(len(client.submits), 1)
        self.assertEqual(client.submits[0], ("b1", credits, "Routing"))
        return result, client, clock, progress

    def test_confirm_sent_once(self):
        # F-6, AC-2.9, R-3: a lost confirm answer leads to one board read,
        # never a second send, whatever the read shows.
        for reads in ([board_read("Pending")], [failed_read()]):
            with self.subTest(reads=reads[0].success):
                result, client, _, _ = self.start(
                    synthetic(504, "Gateway Timeout"), reads
                )
                self.assertEqual(result.outcome, routing_jobs.UNCONFIRMED)
                self.assertEqual(len(client.read_calls), 1)

    def test_started_after_starting(self):
        # AC-2.10, D-10: the wait reads every second and ends on Running.
        result, client, clock, progress = self.start(
            accepted(),
            [board_read("Starting"), board_read("Starting"), board_read("Running")],
        )
        self.assertEqual(result.outcome, routing_jobs.STARTED)
        self.assertEqual(result.board_status, "Running")
        self.assertEqual(result.credits_reserved, Decimal("45.0"))
        self.assertTrue(result.submitted)
        self.assertTrue(result.accepted)
        self.assertEqual(len(client.read_calls), 3)
        self.assertEqual(clock.sleeps, [1, 1])
        # Update(100) hides the panel's dialog: only once the run started.
        self.assertEqual(progress[-1], (100, "Run started"))

    def test_receiving_revisions_counts_as_started(self):
        # AC-2.10: Running or ReceivingRevisions both mean the run started.
        result, _, _, _ = self.start(
            accepted(), [board_read("Starting"), board_read("ReceivingRevisions")]
        )
        self.assertEqual(result.outcome, routing_jobs.STARTED)
        self.assertEqual(result.board_status, "ReceivingRevisions")

    def test_ended_statuses(self):
        # AC-2.10: Failed, Stopped, StopFailed or Done end the wait; the
        # card shows the status, and the dialog never reaches 100.
        for status in ("Failed", "Stopped", "StopFailed", "Done"):
            with self.subTest(status=status):
                result, _, _, progress = self.start(
                    accepted(), [board_read("Starting"), board_read(status)]
                )
                self.assertEqual(result.outcome, routing_jobs.ENDED)
                self.assertEqual(result.board_status, status)
                self.assertTrue(result.submitted)
                self.assertNotIn(100, [percent for percent, _ in progress])

    def test_pending_again_returns_credits(self):
        # AC-2.10: a board that turns Pending again (the synthetic fixture)
        # never started; the confirm's reserved credits come back. The
        # fixture's given-up entry reserves another amount, so the test fails
        # if the refund line ever reads it instead of the confirm.
        text = PENDING_AGAIN_FIXTURE.read_text(encoding="utf-8")
        result, _, _, progress = self.start(
            accepted('{"run": {"creditsReserved": 30.0}}'),
            [board_read("Starting"), read(text)],
        )
        self.assertEqual(result.outcome, routing_jobs.NOT_STARTED)
        self.assertEqual(result.board_status, "Pending")
        self.assertEqual(result.credits_reserved, Decimal("30.0"))
        self.assertNotEqual(
            result.credits_reserved,
            contracts.parse_json(text)["workflow"]["creditsReserved"],
        )
        self.assertFalse(result.submitted)
        self.assertTrue(result.accepted)
        self.assertNotIn(100, [percent for percent, _ in progress])
        self.assertEqual(
            formats.start_outcome_text(result.outcome, result.credits_reserved),
            "The run could not start. Its 30 credits are back in your balance.",
        )

    def test_free_run_has_no_credits_clause(self):
        # AC-2.10, FR-2: a free run sends no budget and reserves nothing
        # (run is null, the entry reserves 0), so no credits clause shows.
        result, client, _, _ = self.start(
            accepted(FREE_BODY),
            [board_read("Starting", reserved=0.0), board_read("Pending", 0.0)],
            credits=None,
        )
        self.assertEqual(result.outcome, routing_jobs.NOT_STARTED)
        self.assertIsNone(result.credits_reserved)
        self.assertEqual(
            formats.start_outcome_text(result.outcome, result.credits_reserved),
            "The run could not start.",
        )

    def test_still_starting_after_300_seconds(self):
        # AC-2.10, R-8: the wait gives up at 300 s on the monotonic clock; a
        # failed or slow read counts as still Starting until then.
        result, client, clock, progress = self.start(
            accepted(), [board_read("Starting")]
        )
        self.assertEqual(result.outcome, routing_jobs.STILL_STARTING)
        self.assertEqual(result.board_status, "Starting")
        self.assertEqual(result.credits_reserved, Decimal("45.0"))
        self.assertTrue(result.submitted)
        self.assertEqual(clock.now - 1000.0, 300)
        self.assertEqual(len(client.read_calls), 301)
        self.assertNotIn(100, [percent for percent, _ in progress])

        result, client, clock, _ = self.start(
            accepted(), [failed_read()], read_seconds=10
        )
        self.assertEqual(result.outcome, routing_jobs.STILL_STARTING)
        # Every read failed, so no status was read.
        self.assertIsNone(result.board_status)
        self.assertEqual(result.credits_reserved, Decimal("45.0"))
        self.assertGreaterEqual(clock.now - 1000.0, 300)
        self.assertLess(clock.now - 1000.0, 300 + 11)
        self.assertEqual(len(client.read_calls), 28)

    def test_uncertain_confirm_pending_is_unconfirmed(self):
        # AC-2.9: a timeout, a network or TLS failure or a server error, then
        # a board still Pending: nothing started, nothing is assumed.
        for confirm in (
            synthetic(408, "Request timed out."),
            synthetic(495, "Could not verify the TLS certificate."),
            synthetic(503, "Connection failed: refused"),
            refused(500, "<html>Internal Server Error</html>"),
            refused(502, "Bad Gateway"),
        ):
            with self.subTest(status=confirm.status):
                result, client, clock, _ = self.start(confirm, [board_read("Pending")])
                self.assertEqual(result.outcome, routing_jobs.UNCONFIRMED)
                self.assertEqual(result.board_status, "Pending")
                self.assertEqual(result.message, "")
                self.assertFalse(result.submitted)
                self.assertFalse(result.accepted)
                self.assertEqual(len(client.read_calls), 1)
                self.assertEqual(clock.sleeps, [])

    def test_uncertain_confirm_failed_read_is_unconfirmed(self):
        # AC-2.9: the read-back fails too, so the start stays unconfirmed.
        result, client, _, _ = self.start(
            synthetic(408, "Request timed out."), [failed_read()]
        )
        self.assertEqual(result.outcome, routing_jobs.UNCONFIRMED)
        self.assertIsNone(result.board_status)
        self.assertEqual(len(client.read_calls), 1)

    def test_uncertain_confirm_starting_enters_wait(self):
        # AC-2.9: a board that left Pending counts as started, and AC-2.10
        # applies; the reserved credits come from the first Starting read.
        result, client, _, _ = self.start(
            synthetic(503, "Connection failed: reset"),
            [board_read("Starting", 40.0), board_read("Running", 40.0)],
        )
        self.assertEqual(result.outcome, routing_jobs.STARTED)
        self.assertEqual(result.credits_reserved, Decimal("40.0"))
        self.assertEqual(len(client.read_calls), 2)

        for status, outcome in (
            ("Running", routing_jobs.STARTED),
            ("Done", routing_jobs.ENDED),
        ):
            with self.subTest(status=status):
                result, client, _, _ = self.start(
                    synthetic(504, "Gateway Timeout"), [board_read(status)]
                )
                self.assertEqual(result.outcome, outcome)
                self.assertTrue(result.submitted)
                self.assertEqual(len(client.read_calls), 1)

    def test_definitive_refusal_reads_no_board(self):
        # AC-1.8, AC-2.2, AC-2.5, AC-2.6, AC-2.8, AC-2.11: a definitive
        # answer maps through classify_confirm and reads no board.
        cases = (
            (refused(400, INSUFFICIENT_BODY), routing_jobs.INSUFFICIENT_CREDITS),
            (
                refused(
                    400,
                    '{"errorCode": "Board.Errors.InvalidRunBudget", "errorMessage":'
                    ' "Choose between 5 and 5,000 credits for this run."}',
                ),
                routing_jobs.INVALID_BUDGET,
            ),
            (
                refused(
                    409,
                    '{"errorCode": "Common.Errors.ConcurrencyConflict",'
                    ' "errorMessage": "Your balance changed. Try again."}',
                ),
                routing_jobs.BALANCE_CHANGED,
            ),
            (
                refused(
                    409,
                    '{"errorCode": "Board.Errors.BoardCantBeConfirmed",'
                    ' "errorMessage": "The board cannot be confirmed."}',
                ),
                routing_jobs.ALREADY_STARTED,
            ),
            (refused(401, ""), routing_jobs.KEY_REFUSED),
            (
                refused(
                    400,
                    '{"errorCode": "Board.Errors.BudgetRequired",'
                    ' "errorMessage": "Send a budget."}',
                ),
                routing_jobs.REFUSED,
            ),
            (refused(403, ""), routing_jobs.KEY_REFUSED),
        )
        for confirm, outcome in cases:
            with self.subTest(outcome=outcome, status=confirm.status):
                result, client, clock, progress = self.start(
                    confirm, [board_read("Running")]
                )
                self.assertEqual(result.outcome, outcome)
                self.assertEqual(client.read_calls, [])
                self.assertEqual(clock.sleeps, [])
                self.assertEqual(len(progress), 1)
        already, _, _, _ = self.start(cases[3][0], [board_read("Running")])
        self.assertTrue(already.submitted)
        self.assertTrue(already.accepted)
        for confirm, _ in cases[:3] + cases[4:]:
            with self.subTest(code=confirm.error_code):
                result, _, _, _ = self.start(confirm, [board_read("Running")])
                self.assertFalse(result.submitted)
                self.assertFalse(result.accepted)

    def test_message_never_holds_code(self):
        # AC-2.11: the message is the server's errorMessage only, "" when the
        # body has none; never a status, a code or a raw body.
        result, _, _, _ = self.start(refused(401, ""), [board_read("Running")])
        self.assertEqual(result.message, "")
        result, _, _, _ = self.start(
            refused(403, "<html><body>Forbidden</body></html>"),
            [board_read("Running")],
        )
        self.assertEqual(result.message, "")
        result, _, _, _ = self.start(
            refused(
                400,
                '{"errorCode": "Board.Errors.TimeoutNotSupported",'
                ' "errorMessage": "Runs take a credit budget."}',
            ),
            [board_read("Running")],
        )
        self.assertEqual(result.message, "Runs take a credit budget.")
        self.assertNotIn("Board.Errors", result.message)
        self.assertNotIn("400", result.message)

    def test_terms_sentence_sets_terms_pending(self):
        # AC-2.2, AC-2.3, AC-4.1, AC-4.2: the refusal keeps the server's
        # message and figures, and the Terms sentence flags the account.
        result, _, _, _ = self.start(
            refused(400, INSUFFICIENT_BODY), [board_read("Running")]
        )
        self.assertEqual(result.outcome, routing_jobs.INSUFFICIENT_CREDITS)
        self.assertTrue(result.terms_pending)
        self.assertEqual(result.credits_needed, Decimal("45.0"))
        self.assertEqual(result.balance_in_credits, Decimal("0.0"))
        self.assertEqual(
            result.message,
            "This run needs 45 credits; your balance is 0 credits. Open the DeepPCB"
            " web app and accept the Terms of Service to receive your welcome"
            " credits.",
        )
        plain = INSUFFICIENT_BODY.replace(
            " Open the DeepPCB web app and accept the Terms of Service to receive"
            " your welcome credits.",
            "",
        )
        result, _, _, _ = self.start(refused(400, plain), [board_read("Running")])
        self.assertEqual(result.outcome, routing_jobs.INSUFFICIENT_CREDITS)
        self.assertFalse(result.terms_pending)

    def test_on_progress_called_each_read(self):
        # D-10, R-8: the dialog hears from every read, so it updates every
        # second; the first text is the submit text, and the gauge only grows.
        result, client, _, progress = self.start(
            accepted(),
            [
                board_read("Starting"),
                board_read("Starting"),
                board_read("Starting"),
                board_read("Running"),
            ],
        )
        self.assertEqual(result.outcome, routing_jobs.STARTED)
        self.assertEqual(progress[0], (25, "Submitting your Routing job…"))
        # An accepted confirm switches to the wait text before the first
        # read, as v1.3.0 did, so a slow read never shows the submit text.
        self.assertEqual(progress[1], (60, "Waiting for run to start…"))
        # 1 submit, 1 wait text, 1 per read, then 100 once the run started.
        self.assertEqual(len(progress), 2 + len(client.read_calls) + 1)
        percents = [percent for percent, _ in progress]
        self.assertEqual(percents, sorted(percents))

        result, client, _, progress = self.start(
            synthetic(504, "Gateway Timeout"), [board_read("Pending")]
        )
        self.assertEqual(len(progress), 1 + len(client.read_calls))

    def test_reads_use_short_timeout_without_retry(self):
        # R-8, F-6: the read-back and every wait read give up after 10 s on
        # the session that never replays.
        _, client, _, _ = self.start(
            synthetic(503, "Connection failed: reset"),
            [board_read("Starting"), failed_read(), board_read("Running")],
        )
        self.assertEqual(len(client.read_calls), 3)
        for kwargs in client.read_calls:
            self.assertEqual(kwargs, {"timeout": 10, "retry": False})


class ClassifyConfirmTest(unittest.TestCase):
    def test_codes(self):
        # AC-2.2, AC-2.5, AC-2.6, AC-2.8, AC-2.11: the status and the code
        # together pick the outcome; anything else is a plain refusal.
        def answer(status, code):
            body = json.dumps({"errorCode": code, "errorMessage": "x"})
            return refused(status, body)

        cases = (
            (
                400,
                "Board.Errors.InsufficientBalance",
                routing_jobs.INSUFFICIENT_CREDITS,
            ),
            (400, "Board.Errors.InvalidRunBudget", routing_jobs.INVALID_BUDGET),
            (409, "Common.Errors.ConcurrencyConflict", routing_jobs.BALANCE_CHANGED),
            (409, "Board.Errors.BoardCantBeConfirmed", routing_jobs.ALREADY_STARTED),
            (409, "Board.Errors.InsufficientBalance", routing_jobs.REFUSED),
            (400, "Common.Errors.ConcurrencyConflict", routing_jobs.REFUSED),
            (400, "Board.Errors.MinutesNotAllowed", routing_jobs.REFUSED),
            (404, "Board.Errors.BoardNotFound", routing_jobs.REFUSED),
        )
        for status, code, outcome in cases:
            with self.subTest(status=status, code=code):
                self.assertEqual(
                    routing_jobs.classify_confirm(answer(status, code)), outcome
                )
        # AC-1.8 (review D-4): a 401 or 403 refuses the key, empty body or
        # not, whatever its code.
        for status in (401, 403):
            with self.subTest(status=status):
                self.assertEqual(
                    routing_jobs.classify_confirm(refused(status, "")),
                    routing_jobs.KEY_REFUSED,
                )
                self.assertEqual(
                    routing_jobs.classify_confirm(
                        answer(status, "Board.Errors.CantGetBoard")
                    ),
                    routing_jobs.KEY_REFUSED,
                )


class StartOutcomeTest(unittest.TestCase):
    def board(self, status: str):
        return contracts.DeepPCBBoard.from_dict(
            contracts.parse_json(board_text(status))
        )

    def test_follows_contracts_vocabulary(self):
        # FR-7, AC-2.10 (review S-3, D-5): the wait reads the status through
        # the board's predicates, so contracts' tuples are the only list.
        cases = (
            [(status, None) for status in contracts.STARTING_STATES]
            + [(status, routing_jobs.STARTED) for status in contracts.RUNNING_STATES]
            + [
                (status, routing_jobs.NOT_STARTED)
                for status in contracts.PRE_RUN_STATES
            ]
            + [(status, routing_jobs.ENDED) for status in contracts.TERMINAL_STATES]
            + [("StopRequested", routing_jobs.ENDED)]
        )
        for status, outcome in cases:
            with self.subTest(status=status):
                self.assertEqual(
                    routing_jobs.start_outcome(self.board(status)), outcome
                )

    def test_new_running_status_reaches_the_wait(self):
        # Review D-5: a running status added to contracts alone reads as
        # STARTED, never ENDED.
        running = contracts.RUNNING_STATES + ("Resuming",)
        with mock.patch.object(contracts, "RUNNING_STATES", running):
            self.assertEqual(
                routing_jobs.start_outcome(self.board("Resuming")),
                routing_jobs.STARTED,
            )
        self.assertEqual(
            routing_jobs.start_outcome(self.board("Resuming")), routing_jobs.ENDED
        )


def stop_answer(status: int, body: str = ""):
    """A Stop answer, shaped as http_helpers.make_request shapes it."""
    try:
        error_body = contracts.parse_json(body) if body else None
    except ValueError:
        error_body = None
    if not isinstance(error_body, dict):
        error_body = None
    result = {"status": status, "success": 200 <= status < 300, "response": body}
    if not result["success"]:
        result["error_code"] = error_body.get("errorCode") if error_body else None
        result["error_message"] = error_body.get("errorMessage") if error_body else None
        result["error_body"] = error_body
    return contracts.BoardStopResponse.from_result(result)


def stop_conflict(code: str, message: str = "Refused."):
    return stop_answer(409, json.dumps({"errorCode": code, "errorMessage": message}))


def synthetic_stop(status: int, text: str):
    """A timeout or network failure: make_request's answer has no error fields."""
    return contracts.BoardStopResponse.from_result(
        {"status": status, "success": False, "response": text}
    )


# A lost Stop answer: a gateway 5xx, a timeout, a TLS or network failure.
LOST_STOP_ANSWERS = (
    stop_answer(504, ""),
    stop_answer(500, "<html>Internal Server Error</html>"),
    synthetic_stop(408, "Request timed out."),
    synthetic_stop(495, "Could not verify the TLS certificate."),
    synthetic_stop(503, "Connection failed: refused"),
)


class StopRunTest(unittest.TestCase):
    def stop(self, answer, reads=()):
        """Run one Stop; F-6: every case sends exactly 1 Stop."""
        client = FakeClient(None, reads or [failed_read()], stop=answer)
        result = routing_jobs.stop_run(client, "b1")
        self.assertEqual(client.stops, ["b1"])
        self.assertEqual(client.submits, [])
        return result, client

    def test_codes(self):
        # AC-3.8, AC-3.13: a 2xx and the 3 409 codes map to their outcomes
        # and read no board; no outcome carries a code or a status.
        cases = (
            (stop_answer(202), routing_jobs.STOP_ACCEPTED),
            (stop_answer(200, "{}"), routing_jobs.STOP_ACCEPTED),
            (
                stop_conflict("Board.Errors.BoardRunHasNotStarted"),
                routing_jobs.STOP_NOT_STARTED_YET,
            ),
            (
                stop_conflict("Board.Errors.BoardIsAboutToFinishProcessing"),
                routing_jobs.STOP_ABOUT_TO_END,
            ),
            (
                stop_conflict("Board.Errors.BoardWorkflowMustBeRunning"),
                routing_jobs.STOP_ALREADY_ENDED,
            ),
        )
        for answer, outcome in cases:
            with self.subTest(outcome=outcome, status=answer.status):
                result, client = self.stop(answer, [board_read("Running")])
                self.assertEqual(result, routing_jobs.StopResult(outcome))
                self.assertEqual(client.read_calls, [])

    def test_refusals_keep_the_server_message(self):
        # AC-3.13, eqx X-4: any other answer is STOP_REFUSED with the
        # server's errorMessage only, "" when the body has none; a board the
        # key cannot see answers Common.Errors.NotAuthorized.
        cases = (
            (
                stop_answer(
                    403,
                    '{"errorCode": "Common.Errors.NotAuthorized",'
                    ' "errorMessage": "User is not allowed to perform this action"}',
                ),
                "User is not allowed to perform this action",
            ),
            (stop_conflict("Board.Errors.SomethingNew", "Not now."), "Not now."),
            (
                stop_answer(
                    400,
                    '{"errorCode": "Board.Errors.BadInput", "errorMessage": "Bad."}',
                ),
                "Bad.",
            ),
            (stop_answer(401, ""), ""),
            (stop_answer(404, "<html><body>Not Found</body></html>"), ""),
            # Review C-2: a 409 whose code is not text maps as a refusal
            # with its message instead of raising.
            (
                stop_answer(409, '{"errorCode": {"a": 1}, "errorMessage": "Busy."}'),
                "Busy.",
            ),
            (
                stop_answer(409, '{"errorCode": ["a"], "errorMessage": "Busy."}'),
                "Busy.",
            ),
            (
                stop_answer(409, '{"errorCode": "Board.Errors.BoardRunHasNotStarted"}'),
                "",
            ),
        )
        for answer, message in cases[:-1]:
            with self.subTest(status=answer.status, code=answer.error_code):
                result, client = self.stop(answer, [board_read("Running")])
                self.assertEqual(result.outcome, routing_jobs.STOP_REFUSED)
                self.assertEqual(result.message, message)
                self.assertNotIn("Errors.", result.message)
                self.assertEqual(client.read_calls, [])
        # A known code with no message still maps by its code.
        result, _ = self.stop(cases[-1][0], [board_read("Running")])
        self.assertEqual(
            result, routing_jobs.StopResult(routing_jobs.STOP_NOT_STARTED_YET)
        )

    def test_uncertain_reads_board_once(self):
        # AC-3.13, R-3: a lost answer reads the board once, on the 10 s
        # no-retry read. StopRequested, a finished status or Pending (the run
        # is over) count as stopped; Running, ReceivingRevisions or a failed
        # read leave it running; Starting or an unknown status reload.
        expected = {
            "StopRequested": routing_jobs.STOP_ACCEPTED,
            "Done": routing_jobs.STOP_ACCEPTED,
            "Stopped": routing_jobs.STOP_ACCEPTED,
            "StopFailed": routing_jobs.STOP_ACCEPTED,
            "Failed": routing_jobs.STOP_ACCEPTED,
            "Pending": routing_jobs.STOP_ACCEPTED,
            "Running": routing_jobs.STOP_STILL_RUNNING,
            "ReceivingRevisions": routing_jobs.STOP_STILL_RUNNING,
            "Starting": routing_jobs.STOP_RELOAD,
            "SomethingNew": routing_jobs.STOP_RELOAD,
        }
        for answer in LOST_STOP_ANSWERS:
            for status, outcome in expected.items():
                with self.subTest(answer=answer.status, board=status):
                    result, client = self.stop(answer, [board_read(status)])
                    self.assertEqual(result, routing_jobs.StopResult(outcome))
                    self.assertEqual(
                        client.read_calls, [{"timeout": 10, "retry": False}]
                    )
            with self.subTest(answer=answer.status, board="failed read"):
                result, client = self.stop(answer, [failed_read()])
                self.assertEqual(
                    result, routing_jobs.StopResult(routing_jobs.STOP_STILL_RUNNING)
                )
                self.assertEqual(len(client.read_calls), 1)

    def test_stop_sent_once(self):
        # F-6, R-3: exactly one stop_board call per stop_run, read-back cases
        # included; a lost answer never sends a second Stop.
        answers = LOST_STOP_ANSWERS + (
            stop_answer(202),
            stop_conflict("Board.Errors.BoardWorkflowMustBeRunning"),
            stop_answer(401, ""),
        )
        for answer in answers:
            for reads in (
                [board_read("Running")],
                [board_read("StopRequested")],
                [board_read("Starting")],
                [failed_read()],
            ):
                with self.subTest(answer=answer.status, read=reads[0].success):
                    _, client = self.stop(answer, reads)
                    self.assertEqual(len(client.stops), 1)
                    self.assertLessEqual(len(client.read_calls), 1)


class IsUncertainTest(unittest.TestCase):
    def test_statuses(self):
        # AC-2.9: a timeout, a TLS or network failure, a server error or no
        # status leaves the start unknown; a 4xx answer is definitive.
        for status in (408, 495, 500, 502, 503, 504, None):
            with self.subTest(status=status):
                self.assertTrue(routing_jobs.is_uncertain(status))
        for status in (400, 401, 404, 409):
            with self.subTest(status=status):
                self.assertFalse(routing_jobs.is_uncertain(status))


if __name__ == "__main__":
    unittest.main()
