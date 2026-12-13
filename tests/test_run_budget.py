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
from dataclasses import fields
from decimal import Decimal

from module_loader import REPO_ROOT, load

contracts = load("helpers/contracts.py", "contracts")
run_budget = load("helpers/run_budget.py", "run_budget")

INELIGIBLE_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "board_pending_ineligible.json"
FR6_FLOOR = REPO_ROOT / "tests" / "fixtures" / "fr6_floor.json"

PENDING_BOARD = (
    '{"boardStatus": "Pending", "boardPId": "p1",'
    ' "estimate": {"minimumCredits": 27.0, "recommendedBoardCredits": 45.0},'
    ' "capCredits": 5000.0}'
)
PAID_ESTIMATE = (
    '{"minimumCredits": 27.0, "recommendedBoardCredits": 45.0,'
    ' "capCredits": 5000.0, "isFree": false, "balanceInCredits": 44.996}'
)
FREE_ESTIMATE = (
    '{"minimumCredits": null, "recommendedBoardCredits": null,'
    ' "capCredits": 5000.0, "isFree": true}'
)


def board(text: str = PENDING_BOARD):
    return contracts.DeepPCBBoard.from_dict(contracts.parse_json(text))


def estimate(text: str = PAID_ESTIMATE):
    return contracts.RunEstimate.from_dict(contracts.parse_json(text))


def numbers(recommended="45.0", cap="5000.0", minimum="27.0", is_free=False):
    return run_budget.BudgetNumbers(
        minimum=Decimal(minimum),
        recommended=Decimal(recommended),
        cap=Decimal(cap),
        balance=None if is_free else Decimal("44.996"),
        is_free=is_free,
    )


def loaded_view(held=None):
    view = run_budget.EstimateView()
    view.on_begin()
    view.on_result(held or estimate())
    return view


def loading_view():
    """A first estimate read in flight: nothing held."""
    view = run_budget.EstimateView()
    view.on_begin()
    return view


def failed_view(failure=run_budget.FAILED):
    """A first estimate read that failed: nothing held."""
    view = run_budget.EstimateView()
    view.on_begin()
    view.on_failure(failure)
    return view


def ineligible_board():
    """The recorded Pending board the server cannot route (AC-1.13)."""
    return board(INELIGIBLE_FIXTURE.read_text(encoding="utf-8"))


def too_large():
    """AC-1.6: a minimum of 5001 against a cap of 5000."""
    return numbers(recommended="6000", minimum="5001", cap="5000")


def layout(**shown):
    """A BudgetView with the named rows shown and every other row hidden."""
    flags = {flag.name: False for flag in fields(run_budget.BudgetView)}
    flags.update(shown)
    return run_budget.BudgetView(**flags)


class BudgetNumbersTest(unittest.TestCase):
    def test_loading_without_board_estimate(self):
        # FR-1: no numbers (loading) while the board read has no estimate or
        # cap, or no run estimate has loaded.
        self.assertIsNone(
            run_budget.budget_numbers(
                board(
                    '{"boardStatus": "Pending", "estimate": null, "capCredits": null}'
                ),
                estimate(),
            )
        )
        self.assertIsNone(
            run_budget.budget_numbers(
                board(
                    '{"boardStatus": "Pending", "capCredits": null, "estimate":'
                    ' {"minimumCredits": 27.0, "recommendedBoardCredits": 45.0}}'
                ),
                estimate(),
            )
        )
        self.assertIsNone(run_budget.budget_numbers(board(), None))
        self.assertIsNone(run_budget.budget_numbers(None, estimate()))

    def test_numbers_from_board_and_estimate(self):
        # FR-1: minimum, recommended and cap from the board read; balance and
        # isFree from the run estimate, all as Decimal.
        result = run_budget.budget_numbers(board(), estimate())
        self.assertEqual(result.minimum, Decimal("27.0"))
        self.assertEqual(result.recommended, Decimal("45.0"))
        self.assertEqual(result.cap, Decimal("5000.0"))
        self.assertEqual(result.balance, Decimal("44.996"))
        self.assertFalse(result.is_free)
        free = run_budget.budget_numbers(board(), estimate(FREE_ESTIMATE))
        self.assertTrue(free.is_free)
        self.assertIsNone(free.balance)

    def test_board_with_no_airwires_priced_by_run_estimate(self):
        # DEV-28 (eqx X-7): a board read with 0 airwires has no estimate or
        # cap after its check. The run estimate prices it from its floors
        # (anakin's defaults: 5 and 15 credits), as the web app does, so the
        # block leaves its loading state and Start enables.
        no_airwires = board(
            '{"boardStatus": "Pending", "totalAirWires": 0,'
            ' "estimate": null, "capCredits": null}'
        )
        floors = estimate(
            '{"minimumCredits": 5.0, "recommendedBoardCredits": 15.0,'
            ' "capCredits": 5000.0, "isFree": false, "balanceInCredits": 44.996}'
        )
        result = run_budget.budget_numbers(no_airwires, floors)
        self.assertEqual(
            result,
            run_budget.BudgetNumbers(
                minimum=Decimal("5.0"),
                recommended=Decimal("15.0"),
                cap=Decimal("5000.0"),
                balance=Decimal("44.996"),
                is_free=False,
            ),
        )
        view = loaded_view(floors)
        mode = run_budget.block_mode(no_airwires, result, view)
        self.assertEqual(mode, run_budget.FIELD)
        check = run_budget.check_budget(
            result, view, run_budget.BudgetFieldState(), "", False, mode
        )
        self.assertEqual((check.write, check.credits, check.start), ("15", 15, True))
        # A run estimate with no numbers (a free board's first run) still
        # loads, and so does a board read with airwires and no estimate.
        self.assertIsNone(
            run_budget.budget_numbers(no_airwires, estimate(FREE_ESTIMATE))
        )
        self.assertIsNone(
            run_budget.budget_numbers(
                board(
                    '{"boardStatus": "Pending", "totalAirWires": 183,'
                    ' "estimate": null, "capCredits": null}'
                ),
                floors,
            )
        )


class DefaultBudgetTest(unittest.TestCase):
    def test_min_of_recommended_and_cap(self):
        # AC-1.2: the smaller of the recommended credits and the cap.
        self.assertEqual(run_budget.default_budget(numbers("45", "5000")), 45)
        self.assertEqual(run_budget.default_budget(numbers("6000", "5000")), 5000)
        self.assertIsInstance(run_budget.default_budget(numbers("45.0")), int)

    def test_fractional_amounts_stay_whole(self):
        # AC-1.2, AC-1.4: the default is always a whole budget within range.
        self.assertEqual(run_budget.default_budget(numbers("45.5", "5000")), 46)
        self.assertEqual(run_budget.default_budget(numbers("6000", "4999.5")), 4999)


class ValidateBudgetTest(unittest.TestCase):
    def test_message_order(self):
        # AC-1.4: not a number, then not whole, then out of range.
        minimum, cap = Decimal("27.0"), Decimal("5000.0")
        cases = (
            ("", (None, run_budget.NOT_A_NUMBER)),
            ("abc", (None, run_budget.NOT_A_NUMBER)),
            ("-5", (None, run_budget.NOT_A_NUMBER)),
            ("+5", (None, run_budget.NOT_A_NUMBER)),
            ("1e3", (None, run_budget.NOT_A_NUMBER)),
            ("1,00", (None, run_budget.NOT_A_NUMBER)),
            # Full-width and Arabic-Indic "45": the web app's \d takes ASCII
            # digits only, and Decimal() would read both as 45.
            ("４５", (None, run_budget.NOT_A_NUMBER)),
            ("٤٥", (None, run_budget.NOT_A_NUMBER)),
            ("12.5", (None, run_budget.NOT_WHOLE)),
            ("26", (None, run_budget.OUT_OF_RANGE)),
            ("5001", (None, run_budget.OUT_OF_RANGE)),
            ("26.5", (None, run_budget.NOT_WHOLE)),
            ("27", (27, None)),
            (" 45 ", (45, None)),
            ("45.0", (45, None)),
            ("1,000", (1000, None)),
            ("5000", (5000, None)),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(
                    run_budget.validate_budget(text, minimum, cap), expected
                )

    def test_valid_budget_is_int(self):
        # FR-2: the run request carries whole credits as an int.
        credits, code = run_budget.validate_budget(
            "45.0", Decimal("27"), Decimal("5000")
        )
        self.assertIsNone(code)
        self.assertIsInstance(credits, int)


class BudgetFieldStateTest(unittest.TestCase):
    def test_typed_text_survives_reads(self):
        # AC-1.10: background refreshes keep a typed budget.
        state = run_budget.BudgetFieldState()
        state.on_status("Pending")
        self.assertEqual(state.text_for(45), "45")
        state.on_user_text("30")
        for _ in range(3):
            state.on_status("Pending")
            self.assertIsNone(state.text_for(45))

    def test_survives_estimate_reload_and_revalidates(self):
        # AC-1.10, EC-2: a typed "30" stays when a reload moves the minimum
        # to 35 and the default to 50, and the check now fails the typed
        # text, not the default, as out of range.
        state = run_budget.BudgetFieldState()
        view = loaded_view()
        state.on_status("Pending")
        state.on_user_text("30")
        kept = run_budget.check_budget(
            numbers(), view, state, "30", False, run_budget.FIELD
        )
        self.assertEqual(kept, run_budget.BudgetCheck(None, 30, None, True))
        state.on_status("Pending")
        moved = run_budget.check_budget(
            numbers(recommended="50", minimum="35"),
            view,
            state,
            "30",
            False,
            run_budget.FIELD,
        )
        self.assertEqual(
            moved, run_budget.BudgetCheck(None, None, run_budget.OUT_OF_RANGE, False)
        )

    def test_untyped_field_follows_new_default(self):
        # EC-2, AC-1.2: a field the user never typed in shows each new
        # default as the numbers move.
        state = run_budget.BudgetFieldState()
        state.on_status("Pending")
        self.assertEqual(state.text_for(45), "45")
        state.on_status("Pending")
        self.assertEqual(state.text_for(60), "60")

    def test_lowered_counts_as_typed(self):
        # AC-1.10, AC-2.4: "Lower the budget" writes its value once, then
        # keeps it like typed text.
        state = run_budget.BudgetFieldState()
        state.on_status("Pending")
        state.set_lowered(40)
        self.assertEqual(state.text_for(45), "40")
        state.on_status("Pending")
        self.assertIsNone(state.text_for(45))

    def test_default_after_leaving_pending(self):
        # AC-1.10: the typed budget drops when the board leaves Pending,
        # whoever started the run, and the default returns with Pending.
        state = run_budget.BudgetFieldState()
        state.on_status("Pending")
        state.on_user_text("120")
        state.on_status("Starting")
        state.on_status("Pending")
        self.assertEqual(state.text_for(45), "45")

    def test_default_on_panel_open(self):
        # AC-1.10: a new panel starts from the default.
        self.assertEqual(run_budget.BudgetFieldState().text_for(45), "45")

    def test_run_attempt_restores_default(self):
        # AC-1.10: after a start the server accepted, the default returns
        # even when no read saw the board leave Pending.
        state = run_budget.BudgetFieldState()
        state.on_status("Pending")
        state.on_user_text("120")
        state.on_run_attempt()
        state.on_status("Pending")
        self.assertEqual(state.text_for(45), "45")


class EstimateGateTest(unittest.TestCase):
    def test_latest_read_wins(self):
        # FR-1: only the newest read's result applies.
        gate = run_budget.EstimateGate()
        first = gate.begin("k1", automatic=False)
        second = gate.begin("k1", automatic=False)
        self.assertEqual(gate.finish(first, "k1"), (False, False))
        self.assertEqual(gate.finish(second, "k1"), (True, False))

    def test_old_key_result_is_dropped(self):
        # FR-1, EC-8: a result read with the old key never applies.
        gate = run_budget.EstimateGate()
        token = gate.begin("k1", automatic=False)
        self.assertEqual(gate.finish(token, "k2"), (False, False))

    def test_refused_key_blocks_automatic_reads(self):
        # FR-1: after a 401/403 no automatic re-read on that key; a manual
        # read still goes out.
        gate = run_budget.EstimateGate()
        gate.refuse("k1")
        self.assertIsNone(gate.begin("k1", automatic=True))
        self.assertIsNotNone(gate.begin("k1", automatic=False))

    def test_new_key_reads_again(self):
        # FR-1, EC-8: a new key reads again, automatically too.
        gate = run_budget.EstimateGate()
        gate.refuse("k1")
        self.assertIsNotNone(gate.begin("k2", automatic=True))

    def test_success_lifts_refusal(self):
        # FR-1: once a manual read with the refused key succeeds (Refresh,
        # Retry), every Pending refresh reads the estimate again.
        gate = run_budget.EstimateGate()
        gate.refuse("k1")
        token = gate.begin("k1", automatic=False)
        self.assertEqual(gate.finish(token, "k1"), (True, False))
        gate.accept("k1")
        self.assertIsNotNone(gate.begin("k1", automatic=True))

    def test_success_on_another_key_keeps_refusal(self):
        # FR-1: a success on k2 says nothing about the refused k1.
        gate = run_budget.EstimateGate()
        gate.refuse("k1")
        gate.accept("k2")
        self.assertIsNone(gate.begin("k1", automatic=True))

    def test_key_change_lifts_refusal(self):
        # FR-1, EC-8: Settings saved a key, the refused one included, so
        # automatic reads go out until that key is refused again.
        gate = run_budget.EstimateGate()
        gate.refuse("k1")
        gate.on_key_change()
        self.assertIsNotNone(gate.begin("k1", automatic=True))

    def test_closed_gate_refuses_begin(self):
        # FR-1, R-9: a closed panel sends no read and applies no result.
        gate = run_budget.EstimateGate()
        token = gate.begin("k1", automatic=False)
        gate.close()
        self.assertIsNone(gate.begin("k1", automatic=False))
        self.assertIsNone(gate.begin("k1", automatic=True))
        self.assertEqual(gate.finish(token, "k1"), (False, False))

    def test_coalesced_result_applies_then_owed_read(self):
        # FR-1 (challenge I-1): an automatic read during another is owed;
        # the landing result still applies, then the owed read goes out.
        gate = run_budget.EstimateGate()
        first = gate.begin("k1", automatic=True)
        self.assertIsNotNone(first)
        self.assertIsNone(gate.begin("k1", automatic=True))
        self.assertEqual(gate.finish(first, "k1"), (True, True))
        owed = gate.begin("k1", automatic=True)
        self.assertIsNotNone(owed)
        self.assertEqual(gate.finish(owed, "k1"), (True, False))

    def test_owed_waits_for_the_last_read(self):
        # FR-1: with a Retry still in flight, the owed read waits for it.
        gate = run_budget.EstimateGate()
        automatic = gate.begin("k1", automatic=True)
        retry = gate.begin("k1", automatic=False)
        self.assertIsNone(gate.begin("k1", automatic=True))
        self.assertEqual(gate.finish(automatic, "k1"), (False, False))
        self.assertEqual(gate.finish(retry, "k1"), (True, True))


class EstimateViewTest(unittest.TestCase):
    def test_reread_keeps_numbers_start_off(self):
        # AC-1.8, AC-1.11 (challenge I-2): a re-read keeps the held estimate
        # on screen, and Start is off until it lands.
        held = estimate()
        view = loaded_view(held)
        view.on_begin()
        self.assertIs(view.estimate, held)
        self.assertTrue(view.fetching)
        self.assertFalse(view.failed)
        self.assertFalse(
            run_budget.start_enabled(numbers(), view, True, False, run_budget.FIELD)
        )
        view.on_result(held)
        self.assertTrue(
            run_budget.start_enabled(numbers(), view, True, False, run_budget.FIELD)
        )

    def test_failed_reread_keeps_field_with_retry(self):
        # AC-1.8 (challenge I-2): a failed re-read keeps the held estimate,
        # so the field and rows stay, and adds the failure with Retry.
        held = estimate()
        view = loaded_view(held)
        view.on_begin()
        view.on_failure(run_budget.FAILED)
        self.assertIs(view.estimate, held)
        self.assertEqual(view.failure, run_budget.FAILED)
        self.assertFalse(view.fetching)
        self.assertIsNotNone(run_budget.budget_numbers(board(), view.estimate))

    def test_key_change_drops_held(self):
        # EC-8: the held estimate belongs to the old key's account.
        view = loaded_view()
        view.on_failure(run_budget.KEY_REFUSED)
        view.on_key_change()
        self.assertIsNone(view.estimate)
        self.assertFalse(view.failed)
        self.assertFalse(view.fetching)


class ClassifyEstimateErrorTest(unittest.TestCase):
    def test_statuses(self):
        # AC-1.8 (challenge I-3): 401/403 refuse the key; only a 404 that
        # names the board is unreadable; a bare 404 is a plain failure.
        cases = (
            ((401, None), run_budget.KEY_REFUSED),
            ((403, None), run_budget.KEY_REFUSED),
            ((404, "Board.Errors.BoardNotFound"), run_budget.BOARD_UNREADABLE),
            ((404, None), run_budget.FAILED),
            ((503, None), run_budget.FAILED),
            ((200, None), run_budget.FAILED),
            ((0, None), run_budget.FAILED),
        )
        for (status, code), expected in cases:
            with self.subTest(status=status, code=code):
                self.assertEqual(
                    run_budget.classify_estimate_error(status, code), expected
                )

    def test_each_kind_sets_its_failure_and_retry(self):
        # AC-1.8: a refused key holds KEY_REFUSED with no Retry; any other
        # failure holds FAILED with Retry, BoardNotFound included until
        # story 8 (DEV-9); a loaded estimate holds neither. The line each
        # kind shows: FixedCopyTest.test_every_estimate_failure_has_its_line.
        cases = (
            ((401, None), run_budget.KEY_REFUSED, False),
            ((403, None), run_budget.KEY_REFUSED, False),
            ((404, "Board.Errors.BoardNotFound"), run_budget.FAILED, True),
            ((404, None), run_budget.FAILED, True),
            ((503, None), run_budget.FAILED, True),
        )
        for (status, code), failure, retry in cases:
            with self.subTest(status=status, code=code):
                view = loaded_view()
                view.on_failure(run_budget.classify_estimate_error(status, code))
                self.assertEqual(view.failure, failure)
                self.assertEqual(run_budget.shows_retry(view.failure), retry)
        view = loaded_view()
        self.assertIsNone(view.failure)
        self.assertFalse(run_budget.shows_retry(view.failure))


class StartEnabledTest(unittest.TestCase):
    def test_rule(self):
        # AC-1.11: enabled only with numbers, a loaded estimate that is not
        # re-reading or failed, no start in progress, and a valid budget.
        view = loaded_view()
        self.assertTrue(
            run_budget.start_enabled(numbers(), view, True, False, run_budget.FIELD)
        )
        self.assertFalse(
            run_budget.start_enabled(numbers(), view, False, False, run_budget.FIELD)
        )
        self.assertFalse(
            run_budget.start_enabled(numbers(), view, True, True, run_budget.FIELD)
        )
        self.assertFalse(
            run_budget.start_enabled(None, view, True, False, run_budget.FIELD)
        )
        view.on_begin()
        self.assertFalse(
            run_budget.start_enabled(numbers(), view, True, False, run_budget.FIELD)
        )
        view.on_failure(run_budget.FAILED)
        self.assertFalse(
            run_budget.start_enabled(numbers(), view, True, False, run_budget.FIELD)
        )
        self.assertFalse(
            run_budget.start_enabled(
                numbers(), run_budget.EstimateView(), True, False, run_budget.FIELD
            )
        )

    def test_free_run_ignores_the_field(self):
        # AC-1.11, FR-2: a free run starts with no budget to validate.
        view = loaded_view(estimate(FREE_ESTIMATE))
        self.assertTrue(
            run_budget.start_enabled(
                numbers(is_free=True), view, False, False, run_budget.FREE
            )
        )

    def test_free_and_blocked_modes(self):
        # AC-1.11, AC-1.6, AC-1.7, AC-1.13: FREE starts whatever the field
        # holds; INELIGIBLE and TOO_LARGE never start, a valid budget and a
        # loaded estimate included; FREE still waits for a loaded estimate
        # and a start in progress.
        view = loaded_view()
        free = loaded_view(estimate(FREE_ESTIMATE))
        cases = (
            (numbers(is_free=True), free, False, False, run_budget.FREE, True),
            (numbers(is_free=True), free, True, False, run_budget.FREE, True),
            (numbers(is_free=True), free, False, True, run_budget.FREE, False),
            (numbers(), view, True, False, run_budget.INELIGIBLE, False),
            (numbers(is_free=True), free, True, False, run_budget.INELIGIBLE, False),
            (too_large(), view, True, False, run_budget.TOO_LARGE, False),
            (numbers(), view, True, False, run_budget.LOADING, False),
            (numbers(), view, True, False, run_budget.KEY_REFUSED, False),
            (numbers(), view, True, False, run_budget.FAILED, False),
        )
        for held, estimate_view, valid, starting, mode, expected in cases:
            with self.subTest(mode=mode, valid=valid, starting=starting):
                self.assertEqual(
                    run_budget.start_enabled(
                        held, estimate_view, valid, starting, mode
                    ),
                    expected,
                )
        rereading = loaded_view(estimate(FREE_ESTIMATE))
        rereading.on_begin()
        self.assertFalse(
            run_budget.start_enabled(
                numbers(is_free=True), rereading, False, False, run_budget.FREE
            )
        )


class BlockModeTest(unittest.TestCase):
    def test_precedence(self):
        # AC-1.6, AC-1.7, AC-1.8, AC-1.11, AC-1.13: INELIGIBLE, LOADING,
        # KEY_REFUSED, FAILED, FREE, TOO_LARGE, FIELD; the first that holds
        # wins.
        free = numbers(is_free=True)
        retry_in_flight = failed_view()
        retry_in_flight.on_begin()
        refused_refresh = failed_view(run_budget.KEY_REFUSED)
        refused_refresh.on_begin()
        held_failed = loaded_view()
        held_failed.on_begin()
        held_failed.on_failure(run_budget.FAILED)
        held_refused = loaded_view()
        held_refused.on_begin()
        held_refused.on_failure(run_budget.KEY_REFUSED)
        cases = (
            # The recorded cannot-route board beats every other state.
            ("ineligible, field", ineligible_board(), numbers(), loaded_view()),
            ("ineligible, free", ineligible_board(), free, loaded_view()),
            ("ineligible, too large", ineligible_board(), too_large(), loaded_view()),
            (
                "ineligible, loading",
                ineligible_board(),
                None,
                run_budget.EstimateView(),
            ),
            ("ineligible, failed", ineligible_board(), None, failed_view()),
            # Nothing held for the key.
            ("no board read", None, None, run_budget.EstimateView()),
            ("first read", board(), None, run_budget.EstimateView()),
            ("first read in flight", board(), None, loading_view()),
            # A failure stays the mode during the next read (AC-1.8).
            ("Retry in flight", board(), None, retry_in_flight),
            ("refused, Refresh in flight", board(), None, refused_refresh),
            ("refused", board(), None, failed_view(run_budget.KEY_REFUSED)),
            ("failed", board(), None, failed_view()),
            # Held: free beats too large, too large beats the field.
            ("free", board(), free, loaded_view()),
            (
                "free above the cap",
                board(),
                numbers(minimum="5001", cap="5000", is_free=True),
                loaded_view(),
            ),
            ("too large", board(), too_large(), loaded_view()),
            ("field", board(), numbers(), loaded_view()),
            # Held, but the board read has no numbers yet (FR-1, R-21): as
            # with nothing held.
            ("held, no board numbers", board(), None, loaded_view()),
            ("held, no board numbers, failed re-read", board(), None, held_failed),
            ("held, no board numbers, refused re-read", board(), None, held_refused),
        )
        expected = {
            "ineligible, field": run_budget.INELIGIBLE,
            "ineligible, free": run_budget.INELIGIBLE,
            "ineligible, too large": run_budget.INELIGIBLE,
            "ineligible, loading": run_budget.INELIGIBLE,
            "ineligible, failed": run_budget.INELIGIBLE,
            "no board read": run_budget.LOADING,
            "first read": run_budget.LOADING,
            "first read in flight": run_budget.LOADING,
            "Retry in flight": run_budget.FAILED,
            "refused, Refresh in flight": run_budget.KEY_REFUSED,
            "refused": run_budget.KEY_REFUSED,
            "failed": run_budget.FAILED,
            "free": run_budget.FREE,
            "free above the cap": run_budget.FREE,
            "too large": run_budget.TOO_LARGE,
            "field": run_budget.FIELD,
            "held, no board numbers": run_budget.LOADING,
            "held, no board numbers, failed re-read": run_budget.FAILED,
            "held, no board numbers, refused re-read": run_budget.KEY_REFUSED,
        }
        for name, read, held, view in cases:
            with self.subTest(case=name):
                self.assertEqual(
                    run_budget.block_mode(read, held, view), expected[name]
                )

    def test_failure_line_stays_during_the_next_read(self):
        # AC-1.8, DEV-8: with no numbers to show, a failure keeps its line
        # (and Retry for FAILED) while the next read runs, so the block
        # neither blinks nor resizes the pane on every tick.
        for failure, retry in (
            (run_budget.FAILED, True),
            (run_budget.KEY_REFUSED, False),
        ):
            for held in (False, True):
                with self.subTest(failure=failure, held=held):
                    view = loaded_view() if held else run_budget.EstimateView()
                    view.on_begin()
                    view.on_failure(failure)
                    view.on_begin()
                    mode = run_budget.block_mode(board(), None, view)
                    self.assertEqual(
                        run_budget.budget_view(mode, None, failure=view.failure),
                        layout(failure_line=True, retry=retry),
                    )

    def test_unknown_failure_kind_reads_as_failed(self):
        # A failure kind other than a refused key (story 8 may keep
        # BOARD_UNREADABLE) still gives a mode budget_view shows a line for.
        view = run_budget.EstimateView()
        view.failure = run_budget.BOARD_UNREADABLE
        mode = run_budget.block_mode(board(), None, view)
        self.assertEqual(mode, run_budget.FAILED)
        self.assertTrue(
            run_budget.budget_view(mode, None, failure=view.failure).failure_line
        )

    def test_reread_keeps_the_held_mode(self):
        # AC-1.8 (challenge I-2): a re-read or a failed re-read keeps the
        # held mode; the failure line and Retry come from budget_view.
        for held, mode in (
            (numbers(), run_budget.FIELD),
            (numbers(is_free=True), run_budget.FREE),
            (too_large(), run_budget.TOO_LARGE),
        ):
            with self.subTest(mode=mode):
                view = loaded_view()
                view.on_begin()
                self.assertEqual(run_budget.block_mode(board(), held, view), mode)
                view.on_failure(run_budget.FAILED)
                self.assertEqual(run_budget.block_mode(board(), held, view), mode)
                view.on_begin()
                view.on_failure(run_budget.KEY_REFUSED)
                self.assertEqual(run_budget.block_mode(board(), held, view), mode)

    def test_cap_applies(self):
        # AC-1.5: recommended 6000 against a cap of 5000 keeps the field and
        # adds the cap note; at or under the cap, no note.
        above = numbers(recommended="6000", cap="5000")
        self.assertTrue(run_budget.cap_applies(above))
        self.assertEqual(
            run_budget.block_mode(board(), above, loaded_view()), run_budget.FIELD
        )
        self.assertFalse(
            run_budget.cap_applies(numbers(recommended="5000", cap="5000"))
        )
        self.assertFalse(run_budget.cap_applies(numbers()))

    def test_too_large(self):
        # AC-1.6: minimum 5001 against a cap of 5000; a minimum at the cap
        # still runs.
        self.assertEqual(
            run_budget.block_mode(board(), too_large(), loaded_view()),
            run_budget.TOO_LARGE,
        )
        at_cap = numbers(recommended="6000", minimum="5000", cap="5000")
        self.assertEqual(
            run_budget.block_mode(board(), at_cap, loaded_view()), run_budget.FIELD
        )


class BudgetViewTest(unittest.TestCase):
    """One case per mode: the rows the panel shows, and no other."""

    def test_free(self):
        # AC-1.7: the admin line, no field, no Balance row; Recommended stays.
        self.assertEqual(
            run_budget.budget_view(run_budget.FREE, numbers(is_free=True)),
            layout(recommended=True, admin_line=True),
        )

    def test_too_large(self):
        # AC-1.6: the sentence, no field, Upload again.
        self.assertEqual(
            run_budget.budget_view(
                run_budget.TOO_LARGE, too_large(), error=run_budget.OUT_OF_RANGE
            ),
            layout(
                recommended=True, balance=True, too_large_line=True, upload_again=True
            ),
        )

    def test_ineligible(self):
        # AC-1.13: the reason line and Upload again in place of the field and
        # the Recommended and Balance rows; no estimate failure line either.
        self.assertEqual(
            run_budget.budget_view(
                run_budget.INELIGIBLE,
                numbers(),
                failure=run_budget.FAILED,
                error=run_budget.NOT_WHOLE,
            ),
            layout(reason_line=True, upload_again=True),
        )
        self.assertEqual(
            run_budget.budget_view(run_budget.INELIGIBLE, None),
            layout(reason_line=True, upload_again=True),
        )

    def test_field_without_cap_note(self):
        # AC-1.1, AC-1.3, AC-1.4: Recommended, Balance and the field; the
        # message only with a validation code.
        self.assertEqual(
            run_budget.budget_view(run_budget.FIELD, numbers()),
            layout(recommended=True, balance=True, field=True),
        )
        self.assertEqual(
            run_budget.budget_view(
                run_budget.FIELD, numbers(), error=run_budget.NOT_A_NUMBER
            ),
            layout(recommended=True, balance=True, field=True, error=True),
        )

    def test_field_with_cap_note(self):
        # AC-1.5: recommended above the cap adds the cap note under the field;
        # a failed re-read adds its line and Retry under it too.
        above = numbers(recommended="6000", cap="5000")
        self.assertEqual(
            run_budget.budget_view(run_budget.FIELD, above),
            layout(recommended=True, balance=True, field=True, cap_note=True),
        )
        self.assertEqual(
            run_budget.budget_view(run_budget.FIELD, above, failure=run_budget.FAILED),
            layout(
                recommended=True,
                balance=True,
                field=True,
                cap_note=True,
                failure_line=True,
                retry=True,
            ),
        )

    def test_loading(self):
        # FR-1: nothing but the block's fixed lines while loading. A failure
        # the view still holds keeps its line (AC-1.8); block_mode gives no
        # LOADING then, and budget_view does not hide it either.
        self.assertEqual(run_budget.budget_view(run_budget.LOADING, None), layout())
        self.assertEqual(
            run_budget.budget_view(run_budget.LOADING, None, failure=run_budget.FAILED),
            layout(failure_line=True, retry=True),
        )
        self.assertEqual(
            run_budget.budget_view(
                run_budget.LOADING, None, failure=run_budget.KEY_REFUSED
            ),
            layout(failure_line=True),
        )

    def test_failed(self):
        # AC-1.8: with nothing held, only the failure line; Retry for FAILED,
        # none for a refused key.
        self.assertEqual(
            run_budget.budget_view(run_budget.FAILED, None, failure=run_budget.FAILED),
            layout(failure_line=True, retry=True),
        )
        self.assertEqual(
            run_budget.budget_view(
                run_budget.KEY_REFUSED, None, failure=run_budget.KEY_REFUSED
            ),
            layout(failure_line=True),
        )

    def test_short_by_only_in_field(self):
        # AC-2.1, AC-1.13, D-5: a shortfall shows Short by and Buy credits
        # under the field only; INELIGIBLE hides it, and FREE and TOO_LARGE
        # have no field to fall short.
        short = Decimal("0.01")
        self.assertEqual(
            run_budget.budget_view(run_budget.FIELD, numbers(), shortfall=short),
            layout(recommended=True, balance=True, field=True, short_by=True),
        )
        self.assertFalse(
            run_budget.budget_view(run_budget.FIELD, numbers(), shortfall=None).short_by
        )
        for mode, mode_numbers in (
            (run_budget.INELIGIBLE, numbers()),
            (run_budget.FREE, numbers(is_free=True)),
            (run_budget.TOO_LARGE, too_large()),
            (run_budget.LOADING, None),
            (run_budget.FAILED, None),
        ):
            with self.subTest(mode=mode):
                self.assertFalse(
                    run_budget.budget_view(mode, mode_numbers, shortfall=short).short_by
                )

    def test_failure_and_error_are_keyword_only(self):
        # A third positional argument (story 4's shortfall, say) cannot land
        # in `failure` and show a blank failure line under the field.
        with self.assertRaises(TypeError):
            run_budget.budget_view(run_budget.FIELD, numbers(), Decimal("5"))


class ShortfallTest(unittest.TestCase):
    def test_floored_balance(self):
        # AC-2.1, AC-2.2, FR-6: the budget minus the balance rounded down to
        # the cent; None once the balance covers the budget.
        self.assertEqual(run_budget.shortfall(45, 44.996), Decimal("0.01"))
        self.assertEqual(run_budget.shortfall(45, Decimal("44.996")), Decimal("0.01"))
        self.assertIsNone(run_budget.shortfall(45, 45.0))
        self.assertIsNone(run_budget.shortfall(45, Decimal("100")))
        self.assertEqual(
            run_budget.shortfall(Decimal("45.0"), Decimal("0.0")), Decimal("45.0")
        )
        # Unknown figures (a free run, a refusal body without them).
        self.assertIsNone(run_budget.shortfall(None, Decimal("10")))
        self.assertIsNone(run_budget.shortfall(45, None))


class LowerBudgetToTest(unittest.TestCase):
    def test_floor_and_minimum(self):
        # AC-2.4: the balance rounded down to whole credits, only when it is
        # at least the board's minimum.
        self.assertEqual(run_budget.lower_budget_to(44.996, 27), 44)
        self.assertEqual(
            run_budget.lower_budget_to(Decimal("44.996"), Decimal("27")), 44
        )
        self.assertIsNone(run_budget.lower_budget_to(26.5, 27))
        self.assertEqual(run_budget.lower_budget_to(27.0, 27), 27)
        self.assertIsInstance(run_budget.lower_budget_to(27.0, 27), int)
        self.assertIsNone(run_budget.lower_budget_to(Decimal("0.0"), Decimal("27.0")))
        self.assertIsNone(run_budget.lower_budget_to(None, Decimal("27.0")))
        self.assertIsNone(run_budget.lower_budget_to(Decimal("30"), None))


class RunBudgetFloorTest(unittest.TestCase):
    def test_fr6_fixtures(self):
        # FR-6, R-6: this module's own cent floor gives 0.29, 1.13, 4.35 and
        # 44.99 for 0.29, 1.13, 4.35 and 44.996, as floats and as Decimal
        # from the wire.
        text = FR6_FLOOR.read_text(encoding="utf-8")
        as_floats = json.loads(text)["cases"]
        as_wire = contracts.parse_json(text)["cases"]
        self.assertEqual(len(as_floats), 4)
        self.assertIsInstance(as_wire[0]["value"], Decimal)
        for case in as_floats + as_wire:
            with self.subTest(value=case["value"]):
                floored = run_budget.floor_to_cent(case["value"])
                self.assertEqual(floored, Decimal(case["floor"]))
                self.assertEqual(str(floored), case["floor"])


class CheckBudgetTest(unittest.TestCase):
    """The one check the panel enables Start from and its click sends."""

    def setUp(self):
        self.field = run_budget.BudgetFieldState()
        self.field.on_status("Pending")

    def test_loading_writes_nothing_and_keeps_start_off(self):
        # FR-1, AC-1.8: no numbers yet, so no default, no message, Start off.
        check = run_budget.check_budget(
            None, loaded_view(), self.field, "", False, run_budget.LOADING
        )
        self.assertEqual(check, run_budget.BudgetCheck(None, None, None, False))

    def test_default_is_written_and_sent(self):
        # AC-1.2, AC-1.11, FR-2: the first refresh writes the default, and
        # Start sends it as whole credits.
        check = run_budget.check_budget(
            numbers(), loaded_view(), self.field, "", False, run_budget.FIELD
        )
        self.assertEqual(check, run_budget.BudgetCheck("45", 45, None, True))
        self.assertIsInstance(check.credits, int)

    def test_failing_text_turns_start_off(self):
        # AC-1.4, AC-1.11: the typed text decides, in message order.
        self.field.on_user_text("12.5")
        check = run_budget.check_budget(
            numbers(), loaded_view(), self.field, "12.5", False, run_budget.FIELD
        )
        self.assertEqual(
            check, run_budget.BudgetCheck(None, None, run_budget.NOT_WHOLE, False)
        )

    def test_lowered_value_is_the_one_checked(self):
        # AC-1.10: the value "Lower the budget" writes is validated and sent,
        # not the stale text the field still shows.
        self.field.on_user_text("abc")
        self.field.set_lowered(40)
        check = run_budget.check_budget(
            numbers(), loaded_view(), self.field, "abc", False, run_budget.FIELD
        )
        self.assertEqual(check, run_budget.BudgetCheck("40", 40, None, True))

    def test_free_run_sends_no_budget(self):
        # FR-2, AC-1.11: a free run shows no message, sends no credits and
        # starts whatever the field holds.
        self.field.on_user_text("abc")
        check = run_budget.check_budget(
            numbers(is_free=True),
            loaded_view(estimate(FREE_ESTIMATE)),
            self.field,
            "abc",
            False,
            run_budget.FREE,
        )
        self.assertEqual(check, run_budget.BudgetCheck(None, None, None, True))

    def test_start_follows_the_estimate_and_the_start_in_progress(self):
        # AC-1.11: a valid budget still waits for a loaded estimate, and
        # never starts twice.
        view = loaded_view()
        view.on_begin()
        check = run_budget.check_budget(
            numbers(), view, self.field, "45", False, run_budget.FIELD
        )
        self.assertFalse(check.start)
        self.assertEqual(check.credits, 45)
        check = run_budget.check_budget(
            numbers(), loaded_view(), self.field, "45", True, run_budget.FIELD
        )
        self.assertFalse(check.start)

    def test_blocked_modes_keep_start_off(self):
        # AC-1.6, AC-1.11, AC-1.13: the mode reaches the Start rule, so a
        # budget that passes AC-1.4 still sends nothing on a board the server
        # cannot route, and a board above the cap fails its default.
        check = run_budget.check_budget(
            numbers(), loaded_view(), self.field, "45", False, run_budget.INELIGIBLE
        )
        self.assertEqual(check, run_budget.BudgetCheck("45", 45, None, False))
        check = run_budget.check_budget(
            too_large(), loaded_view(), self.field, "", False, run_budget.TOO_LARGE
        )
        self.assertEqual(
            check, run_budget.BudgetCheck("5000", None, run_budget.OUT_OF_RANGE, False)
        )


if __name__ == "__main__":
    unittest.main()
