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
from decimal import ROUND_DOWN, Decimal

from module_loader import REPO_ROOT, load

run_card = load("helpers/run_card.py", "run_card")
contracts = load("helpers/contracts.py", "contracts")

FIXTURES = REPO_ROOT / "tests" / "fixtures"

# Every run in these tests starts here.
T0 = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def entry(
    entry_id="A",
    start=0,
    length=1200,
    reserved=20.0,
    continues=None,
    started=True,
):
    """A workflow entry as the server writes it: `start` and `length` in
    seconds from T0; `reserved` None leaves creditsReserved out."""
    body = {
        "id": entry_id,
        "jobType": "Routing",
        "startedOn": at(start).isoformat() if started else None,
        "endsOn": at(start + length).isoformat() if started else None,
        "continuesWorkflowId": continues,
        "revisions": [],
    }
    if reserved is not None:
        body["creditsReserved"] = reserved
    return body


def board(status, *entries, awaits=None):
    """A board read parsed from JSON text, so values arrive as Decimal, as
    on the wire."""
    workflows = list(entries)
    text = json.dumps(
        {
            "boardStatus": status,
            "awaitsSystemResumeUntil": awaits.isoformat() if awaits else None,
            "workflow": workflows[-1] if workflows else None,
            "workflows": workflows,
        }
    )
    return contracts.DeepPCBBoard.from_dict(contracts.parse_json(text))


def fixture(name):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return contracts.DeepPCBBoard.from_dict(contracts.parse_json(text))


def to_4(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.0001"), rounding=ROUND_DOWN)


class RunProgressTest(unittest.TestCase):
    def test_spec_example(self):
        # AC-3.1, AC-3.2: a 20-minute run at 1 credit per minute with 505 s
        # left; a fraction of a second never adds a second.
        running = board("Running", entry(length=1200, reserved=20.0))
        for now in (at(695), at(694.6)):
            with self.subTest(now=now):
                progress = run_card.run_progress(running, now)
                self.assertEqual(progress.seconds_left, 505)
                self.assertEqual(progress.budget, Decimal("20"))
                self.assertIsInstance(progress.credits_left, Decimal)
                self.assertEqual(to_4(progress.credits_left), Decimal("8.4166"))
        # ReceivingRevisions is a running status too.
        receiving = board("ReceivingRevisions", entry())
        self.assertEqual(run_card.run_progress(receiving, at(695)).seconds_left, 505)

    def test_fixtures(self):
        # AC-3.1, AC-3.6: the running read, and the same run continued after
        # a deployment, read their credits from the head (20 over 1200 s).
        running = fixture("board_running.json")
        start = running.newest_workflow().started_on
        progress = run_card.run_progress(running, start + timedelta(seconds=695))
        self.assertEqual(progress.seconds_left, 505)
        self.assertEqual(to_4(progress.credits_left), Decimal("8.4166"))

        continued = fixture("board_continued.json")
        now = continued.newest_workflow().ends_on - timedelta(seconds=300)
        progress = run_card.run_progress(continued, now)
        self.assertEqual(progress.seconds_left, 300)
        self.assertEqual(progress.budget, Decimal("20"))
        self.assertEqual(progress.credits_left, Decimal("5"))

    def test_free_run_time_only(self):
        # AC-3.3: a run that took no budget (0, or no number) shows the time
        # left only.
        for reserved in (0.0, None):
            with self.subTest(reserved=reserved):
                progress = run_card.run_progress(
                    board("Running", entry(reserved=reserved)), at(695)
                )
                self.assertEqual(progress, run_card.RunProgress(505, None, None))

    def test_no_end_time_no_line(self):
        # AC-3.4: before the server reports the start there is no line; a
        # board that is not running has none either.
        self.assertIsNone(
            run_card.run_progress(board("Running", entry(started=False)), at(10))
        )
        self.assertIsNone(run_card.run_progress(board("Running"), at(10)))
        for status in ("Starting", "Pending", "StopRequested", "Stopped", "Done"):
            with self.subTest(status=status):
                self.assertIsNone(run_card.run_progress(board(status, entry()), at(10)))
        self.assertIsNone(run_card.run_progress(None, at(10)))

    def test_past_end_clamps_to_zero(self):
        # EC-4: a run still going at its end time shows 0 left.
        progress = run_card.run_progress(board("Running", entry()), at(1300))
        self.assertEqual(progress.seconds_left, 0)
        self.assertEqual(progress.credits_left, Decimal("0"))

    def test_continued_run_uses_head_budget(self):
        # AC-3.6, F-2: the head holds 50 credits over 3000 s, the
        # continuation reserves 0; 600 s left gives 10 credits.
        continued = board(
            "Running",
            entry("A", start=0, length=3000, reserved=50.0),
            entry("B", start=2000, length=1500, reserved=0.0, continues="A"),
        )
        progress = run_card.run_progress(continued, at(3500 - 600))
        self.assertEqual(progress.seconds_left, 600)
        self.assertEqual(progress.budget, Decimal("50"))
        self.assertEqual(progress.credits_left, Decimal("10"))

    def test_earlier_run_not_used(self):
        # AC-3.5, AC-3.6: an earlier run on the board never gives the budget.
        paid = board(
            "Running",
            entry("X", start=-5000, length=2700, reserved=45.0),
            entry("A", start=0, length=1200, reserved=20.0),
        )
        progress = run_card.run_progress(paid, at(695))
        self.assertEqual(progress.budget, Decimal("20"))
        self.assertEqual(to_4(progress.credits_left), Decimal("8.4166"))
        free = board(
            "Running",
            entry("X", start=-5000, length=2700, reserved=45.0),
            entry("A", start=0, length=1200, reserved=0.0),
        )
        self.assertEqual(
            run_card.run_progress(free, at(695)), run_card.RunProgress(505, None, None)
        )

    def test_broken_chain_time_only(self):
        # AC-3.6: a continuation whose head the board does not hold shows the
        # time only, and never raises.
        broken = board(
            "Running", entry("B", length=600, reserved=0.0, continues="missing")
        )
        self.assertEqual(
            run_card.run_progress(broken, at(100)),
            run_card.RunProgress(500, None, None),
        )

    def test_zero_length_head_time_only(self):
        # AC-3.6: a head of zero length, or with a timestamp missing, gives
        # no credits clause.
        zero = board("Running", entry(length=0, reserved=20.0))
        self.assertEqual(
            run_card.run_progress(zero, at(-10)),
            run_card.RunProgress(10, Decimal("20"), None),
        )
        no_start = board(
            "Running",
            entry("A", reserved=20.0, started=False),
            entry("B", start=0, length=600, reserved=0.0, continues="A"),
        )
        progress = run_card.run_progress(no_start, at(100))
        self.assertEqual(progress.seconds_left, 500)
        self.assertIsNone(progress.credits_left)


class CardStateTest(unittest.TestCase):
    def test_paused(self):
        # AC-3.11, F-1, EC-5: "Paused" with its date, no New Job, no run line.
        paused = fixture("board_paused.json")
        until = datetime(2026, 12, 13, 12, 8, 35, 123456, tzinfo=timezone.utc)
        card = run_card.card_state(paused, until - timedelta(hours=1))
        self.assertEqual(card.status_word, "Paused")
        self.assertEqual(card.button_action, run_card.NONE)
        self.assertFalse(card.button_enabled)
        self.assertEqual(card.paused_until, until)
        self.assertEqual(card.line, run_card.CardLine(run_card.PAUSED_LINE, until))
        self.assertFalse(card.budget_note)
        self.assertIsNone(card.tooltip)
        # EC-5: once the field is gone the Stopped board offers New Job.
        paused.awaits_system_resume_until = None
        card = run_card.card_state(paused, until)
        self.assertEqual(card.status_word, "Stopped")
        self.assertEqual(card.button_action, run_card.NEW_JOB)

    def test_stopfailed_offers_new_job(self):
        # AC-3.10, D-2: StopFailed behaves like Stopped: New Job, no Stop,
        # no line.
        for status in ("StopFailed", "Stopped"):
            with self.subTest(status=status):
                card = run_card.card_state(board(status, entry()), at(10))
                self.assertEqual(card.status_word, status)
                self.assertEqual(card.button_action, run_card.NEW_JOB)
                self.assertTrue(card.button_enabled)
                self.assertIsNone(card.line)

    def test_budget_note_only_with_budget(self):
        # AC-3.7: the do-not-edit note adds the credits sentence only while a
        # run that took a budget goes; AC-3.8: not while it starts, since
        # Stop is off until then (story 5 review S-3).
        cases = {
            "running, paid": (board("Running", entry(reserved=20.0)), True),
            "starting, paid": (
                board("Starting", entry(reserved=20.0, started=False)),
                False,
            ),
            "continued, head paid": (
                fixture("board_continued.json"),
                True,
            ),
            "running, free": (board("Running", entry(reserved=0.0)), False),
            "running, broken chain": (
                board("Running", entry("B", reserved=0.0, continues="missing")),
                False,
            ),
            "stopped, paid": (board("Stopped", entry(reserved=20.0)), False),
            "paused, paid": (fixture("board_paused.json"), False),
        }
        for name, (read, expected) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(
                    run_card.card_state(read, at(10)).budget_note, expected
                )

    def test_button_action(self):
        # AC-3.10, AC-3.11, D-2, challenge I-5: one action labels the shared
        # button and drives its click.
        cases = {
            "Running": (run_card.STOP, True),
            "ReceivingRevisions": (run_card.STOP, True),
            "Done": (run_card.NEW_JOB, True),
            "Stopped": (run_card.NEW_JOB, True),
            "StopFailed": (run_card.NEW_JOB, True),
            "Failed": (run_card.NEW_JOB, True),
            "Pending": (run_card.NONE, False),
            "Starting": (run_card.STOP, False),
            "StopRequested": (run_card.STOP, False),
            "SomethingNew": (run_card.STOP, False),
        }
        for status, (action, enabled) in cases.items():
            with self.subTest(status=status):
                card = run_card.card_state(board(status, entry()), at(10))
                self.assertEqual(
                    (card.button_action, card.button_enabled), (action, enabled)
                )
        paused = run_card.card_state(fixture("board_paused.json"), at(10))
        self.assertEqual(paused.button_action, run_card.NONE)
        # Story 8's unreadable board offers New Job whatever the last read
        # said, also with no read at all.
        for status in ("Running", "Pending", "Stopped", "Starting"):
            with self.subTest(status=status, unreadable=True):
                card = run_card.card_state(
                    board(status, entry()), at(10), unreadable="NOT_FOUND"
                )
                self.assertEqual(
                    (card.button_action, card.button_enabled), (run_card.NEW_JOB, True)
                )
        unread = run_card.card_state(None, at(10), unreadable="NOT_FOUND")
        self.assertEqual(unread.button_action, run_card.NEW_JOB)
        # PU-2: no board read yet hides the button.
        nothing = run_card.card_state(None, at(10))
        self.assertEqual(
            (nothing.button_action, nothing.button_enabled), (run_card.NONE, False)
        )
        self.assertIsNone(nothing.status_word)
        self.assertIsNone(nothing.line)

    def test_line_precedence(self):
        # AC-3.11, story AC: the Paused line beats the run line; the run line
        # is run_progress's, and no tooltip gives None.
        until = at(7200)
        both = board("Running", entry(), awaits=until)
        card = run_card.card_state(both, at(695))
        self.assertEqual(card.line, run_card.CardLine(run_card.PAUSED_LINE, until))
        self.assertEqual(card.status_word, "Paused")
        self.assertIsNone(card.tooltip)

        running = board("Running", entry())
        card = run_card.card_state(running, at(695))
        self.assertEqual(
            card.line,
            run_card.CardLine(
                run_card.RUN_LINE, run_card.run_progress(running, at(695))
            ),
        )
        self.assertIsNone(card.tooltip)
        # AC-3.4: no end time yet, no line.
        card = run_card.card_state(board("Running", entry(started=False)), at(10))
        self.assertIsNone(card.line)
        self.assertEqual(card.button_action, run_card.STOP)

        # Story AC: the Stop outcome line beats the run line, and the Paused
        # line beats the Stop outcome line.
        stop = run_card.LastStop("STOP_STILL_RUNNING", "", "Running", "A")
        card = run_card.card_state(running, at(695), last_stop=stop)
        self.assertEqual(
            card.line, run_card.CardLine(run_card.STOP_LINE, ("STOP_STILL_RUNNING", ""))
        )
        card = run_card.card_state(both, at(695), last_stop=stop)
        self.assertEqual(card.line, run_card.CardLine(run_card.PAUSED_LINE, until))

    def test_starting_disables_stop_with_tooltip(self):
        # AC-3.8: while the board is Starting, Stop is disabled with the
        # tooltip; R-18: Windows shows no tooltip on a disabled button, so the
        # card's line says the same sentence.
        sentence = (
            "You can stop the run once it starts. A run that never starts returns "
            "its whole budget."
        )
        self.assertEqual(run_card.STARTING_STOP_TEXT, sentence)
        starting = board("Starting", entry(reserved=20.0, started=False))
        for in_flight in (False, True):
            with self.subTest(stop_in_flight=in_flight):
                card = run_card.card_state(starting, at(10), stop_in_flight=in_flight)
                self.assertEqual(card.status_word, "Starting")
                self.assertEqual(card.button_action, run_card.STOP)
                self.assertFalse(card.button_enabled)
                self.assertEqual(card.tooltip, sentence)
                self.assertEqual(
                    card.line, run_card.CardLine(run_card.STARTING_LINE, sentence)
                )
                self.assertFalse(card.budget_note)
        # Every other card clears the tooltip.
        for status in ("Running", "StopRequested", "Done", "Pending"):
            with self.subTest(status=status):
                card = run_card.card_state(board(status, entry()), at(10))
                self.assertIsNone(card.tooltip)

    def test_stop_requested_reads_stopping(self):
        # AC-3.9: StopRequested reads "Stopping…" with no time or credits
        # line, Stop disabled, no credits clause; no Stop outcome line either.
        stopping = board("StopRequested", entry(reserved=20.0))
        for last_stop in (
            None,
            run_card.LastStop("STOP_STILL_RUNNING", "", "StopRequested", "A"),
            run_card.LastStop("STOP_ACCEPTED", "", "StopRequested", "A"),
        ):
            with self.subTest(last_stop=last_stop):
                card = run_card.card_state(stopping, at(695), last_stop=last_stop)
                self.assertEqual(card.status_word, "Stopping…")
                self.assertEqual(card.status_word, run_card.STOPPING_STATUS_WORD)
                self.assertEqual(card.button_action, run_card.STOP)
                self.assertFalse(card.button_enabled)
                self.assertIsNone(card.line)
                self.assertFalse(card.budget_note)
                self.assertIsNone(card.tooltip)

    def test_stop_in_flight_disables_stop(self):
        # AC-3.13: Stop is disabled from the click until its answer; the run
        # line and the credits clause stay; New Job is not affected.
        for status in ("Running", "ReceivingRevisions"):
            with self.subTest(status=status):
                running = board(status, entry(reserved=20.0))
                card = run_card.card_state(running, at(695), stop_in_flight=True)
                self.assertEqual(card.button_action, run_card.STOP)
                self.assertFalse(card.button_enabled)
                self.assertEqual(card.line.kind, run_card.RUN_LINE)
                self.assertTrue(card.budget_note)
                self.assertTrue(run_card.card_state(running, at(695)).button_enabled)
        done = run_card.card_state(board("Done", entry()), at(10), stop_in_flight=True)
        self.assertEqual(
            (done.button_action, done.button_enabled), (run_card.NEW_JOB, True)
        )

    def test_stop_in_flight_hides_last_outcome(self):
        # AC-3.13, review C-1 and D-1: while the next Stop is in flight the
        # card shows the run line, never the last answer's "Try Stop again"
        # under the disabled Stop; the answer brings the new line.
        running = board("Running", entry(reserved=20.0))
        for outcome in ("STOP_STILL_RUNNING", "STOP_NOT_STARTED_YET", "STOP_REFUSED"):
            with self.subTest(outcome=outcome):
                last_stop = run_card.LastStop(outcome, "Not allowed.", "Running", "A")
                card = run_card.card_state(
                    running, at(695), stop_in_flight=True, last_stop=last_stop
                )
                self.assertFalse(card.button_enabled)
                self.assertEqual(
                    card.line,
                    run_card.CardLine(
                        run_card.RUN_LINE, run_card.run_progress(running, at(695))
                    ),
                )
                card = run_card.card_state(running, at(695), last_stop=last_stop)
                self.assertTrue(card.button_enabled)
                self.assertEqual(card.line.kind, run_card.STOP_LINE)

    def test_accepted_stop_keeps_stop_disabled(self):
        # Review S-2, D-4: after an accepted Stop, Stop stays disabled on the
        # card the panel still holds until a read shows the board moved; the
        # run line stays, and no other outcome disables Stop.
        running = board("Running", entry(reserved=20.0))
        accepted = run_card.LastStop("STOP_ACCEPTED", "", "Running", "A")
        card = run_card.card_state(running, at(695), last_stop=accepted)
        self.assertEqual(card.button_action, run_card.STOP)
        self.assertFalse(card.button_enabled)
        self.assertEqual(card.line.kind, run_card.RUN_LINE)
        self.assertTrue(card.budget_note)
        moved = {
            "ReceivingRevisions": board("ReceivingRevisions", entry()),
            "next run": board("Running", entry("A"), entry("B", start=1300)),
        }
        for name, read in moved.items():
            with self.subTest(read=name):
                card = run_card.card_state(read, at(1400), last_stop=accepted)
                self.assertTrue(card.button_enabled)
        for outcome in (
            "STOP_STILL_RUNNING",
            "STOP_ALREADY_ENDED",
            "STOP_RELOAD",
            "STOP_REFUSED",
        ):
            with self.subTest(outcome=outcome):
                card = run_card.card_state(
                    running,
                    at(695),
                    last_stop=run_card.LastStop(outcome, "", "Running", "A"),
                )
                self.assertTrue(card.button_enabled)

    def test_stop_line_only_while_status_unchanged(self):
        # Story AC, AC-3.8, AC-3.13: the outcome line shows only while the
        # run the Stop was sent for goes on (DEV-31), so "The run is about to
        # end." shows on Running, stays on ReceivingRevisions of the same run
        # (review D-2) and is gone on Done.
        about_to_end = run_card.LastStop("STOP_ABOUT_TO_END", "", "Running", "A")
        running = board("Running", entry())
        stop_line = run_card.CardLine(run_card.STOP_LINE, ("STOP_ABOUT_TO_END", ""))
        card = run_card.card_state(running, at(695), last_stop=about_to_end)
        self.assertEqual(card.line, stop_line)
        self.assertTrue(card.button_enabled)
        receiving = board("ReceivingRevisions", entry())
        card = run_card.card_state(receiving, at(695), last_stop=about_to_end)
        self.assertEqual(card.line, stop_line)
        for status in ("Done", "Stopped", "StopRequested", "Starting"):
            with self.subTest(status=status):
                card = run_card.card_state(
                    board(status, entry()), at(695), last_stop=about_to_end
                )
                self.assertNotEqual(
                    getattr(card.line, "kind", None), run_card.STOP_LINE
                )
        # The refusal keeps the server's message for formats to show.
        refused = run_card.LastStop("STOP_REFUSED", "Not allowed.", "Running", "A")
        card = run_card.card_state(running, at(695), last_stop=refused)
        self.assertEqual(card.line.value, ("STOP_REFUSED", "Not allowed."))
        # An outcome with no sentence shows no line, so a newer answer clears
        # an earlier warning and the run line comes back.
        for outcome in ("STOP_ACCEPTED", "STOP_ALREADY_ENDED", "STOP_RELOAD"):
            with self.subTest(outcome=outcome):
                card = run_card.card_state(
                    running,
                    at(695),
                    last_stop=run_card.LastStop(outcome, "", "Running", "A"),
                )
                self.assertEqual(card.line.kind, run_card.RUN_LINE)

    def test_stop_line_gone_for_the_next_run(self):
        # Story AC: the panel drops the last Stop once its run stopped or
        # ended, so the line never comes back on the next run of the same
        # board.
        about_to_end = run_card.LastStop("STOP_ABOUT_TO_END", "", "Running", "A")
        kept = run_card.keep_last_stop(about_to_end, board("Running", entry()))
        self.assertIs(kept, about_to_end)
        self.assertIsNone(run_card.keep_last_stop(kept, board("Done", entry())))
        self.assertIsNone(run_card.keep_last_stop(None, board("Running", entry())))
        # No board read: nothing to compare, the answer stays.
        self.assertIs(run_card.keep_last_stop(about_to_end, None), about_to_end)
        # Review D-2: the same run moving to ReceivingRevisions keeps it;
        # StopRequested and Starting drop it.
        self.assertIs(
            run_card.keep_last_stop(about_to_end, board("ReceivingRevisions", entry())),
            about_to_end,
        )
        for status in ("StopRequested", "Starting", "Pending"):
            with self.subTest(status=status):
                self.assertIsNone(
                    run_card.keep_last_stop(about_to_end, board(status, entry()))
                )
        # Review S-1: the next run reaches Running before any read caught the
        # gap (a Cooper resume inside one poll interval, or reads that failed
        # meanwhile). Its newest entry differs, so the answer goes and the
        # card shows the next run's own line.
        next_run = board("Running", entry("A"), entry("B", start=1300))
        self.assertIsNone(run_card.keep_last_stop(about_to_end, next_run))
        for outcome in ("STOP_ABOUT_TO_END", "STOP_STILL_RUNNING"):
            with self.subTest(outcome=outcome):
                card = run_card.card_state(
                    next_run,
                    at(1400),
                    last_stop=run_card.LastStop(outcome, "", "Running", "A"),
                )
                self.assertEqual(card.line.kind, run_card.RUN_LINE)
                self.assertTrue(card.button_enabled)

    def test_last_stop_from_answer(self):
        # Review S-1: the panel stores the status and the newest workflow
        # entry id of its last applied read with the answer.
        read = board("Running", entry("A"), entry("B", start=1300))
        self.assertEqual(
            run_card.LastStop.from_answer("STOP_REFUSED", "Not allowed.", read),
            run_card.LastStop("STOP_REFUSED", "Not allowed.", "Running", "B"),
        )
        self.assertEqual(
            run_card.LastStop.from_answer("STOP_STILL_RUNNING", "", board("Running")),
            run_card.LastStop("STOP_STILL_RUNNING", "", "Running", None),
        )
        self.assertEqual(
            run_card.LastStop.from_answer("STOP_ACCEPTED", "", None),
            run_card.LastStop("STOP_ACCEPTED", "", None, None),
        )


class RatingGateTest(unittest.TestCase):
    def feed(self, gate, *reads):
        return [gate.update(status, paused) for status, paused in reads]

    def test_transition_only(self):
        # AC-3.10: the prompt opens on a transition into a finished status,
        # never for a board already finished when the panel opens.
        self.assertEqual(self.feed(run_card.RatingGate(), ("Done", False)), [False])
        self.assertEqual(
            self.feed(
                run_card.RatingGate(),
                ("Running", False),
                ("Running", False),
                ("Done", False),
            ),
            [False, False, True],
        )
        self.assertEqual(
            self.feed(run_card.RatingGate(), ("Running", False), ("Failed", False)),
            [False, False],
        )

    def test_waits_for_pause_end(self):
        # AC-3.11, F-1: the prompt waits while paused, then opens once the
        # field is gone on a board still Stopped.
        self.assertEqual(
            self.feed(
                run_card.RatingGate(),
                ("Running", False),
                ("Stopped", True),
                ("Stopped", True),
                ("Stopped", False),
                ("Stopped", False),
            ),
            [False, False, False, True, False],
        )

    def test_continued_run_drops_owed_prompt(self):
        # AC-3.11, EC-5: a run the server continues drops the owed prompt;
        # the usual rule then waits for its next status change.
        self.assertEqual(
            self.feed(
                run_card.RatingGate(),
                ("Running", False),
                ("Stopped", True),
                ("Running", False),
                ("Running", False),
                ("Done", False),
            ),
            [False, False, False, False, True],
        )

    def test_opened_during_pause_prompts_when_it_clears(self):
        # AC-3.11: a panel opened during the pause owes the prompt too.
        self.assertEqual(
            self.feed(run_card.RatingGate(), ("Stopped", True), ("Stopped", False)),
            [False, True],
        )

    def test_stopfailed_prompts(self):
        # AC-3.10: StopFailed behaves like Stopped.
        self.assertEqual(
            self.feed(run_card.RatingGate(), ("Running", False), ("StopFailed", False)),
            [False, True],
        )

    def test_once_per_panel(self):
        # AC-3.10: at most once per panel, as v1.3.0.
        self.assertEqual(
            self.feed(
                run_card.RatingGate(),
                ("Running", False),
                ("Done", False),
                ("Running", False),
                ("Stopped", False),
                ("Stopped", True),
                ("Stopped", False),
            ),
            [False, True, False, False, False, False],
        )

    def test_rating_states_are_finished(self):
        # AC-3.10, FR-7: the prompt's statuses come from the finished ones in
        # contracts; a Failed run asks for no rating, as in v1.3.0.
        self.assertTrue(set(run_card.RATING_STATES) <= set(contracts.TERMINAL_STATES))
        self.assertEqual(set(run_card.RATING_STATES), {"Done", "Stopped", "StopFailed"})


if __name__ == "__main__":
    unittest.main()
