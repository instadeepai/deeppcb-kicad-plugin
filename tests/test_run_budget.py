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

import unittest
from decimal import Decimal

from module_loader import load

contracts = load("helpers/contracts.py", "contracts")
formats = load("helpers/formats.py", "formats")
run_budget = load("helpers/run_budget.py", "run_budget")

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
        kept = run_budget.check_budget(numbers(), view, state, "30", False)
        self.assertEqual(kept, run_budget.BudgetCheck(None, 30, None, True))
        state.on_status("Pending")
        moved = run_budget.check_budget(
            numbers(recommended="50", minimum="35"), view, state, "30", False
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
        self.assertFalse(run_budget.start_enabled(numbers(), view, True, False))
        view.on_result(held)
        self.assertTrue(run_budget.start_enabled(numbers(), view, True, False))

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

    def test_each_kind_shows_its_line_and_retry(self):
        # AC-1.8: a refused key shows its line with no Retry; any other
        # failure shows the failure line with Retry, BoardNotFound included
        # until story 8 (DEV-9); a loaded estimate shows neither.
        cases = (
            ((401, None), formats.KEY_REFUSED_TEXT, False),
            ((403, None), formats.KEY_REFUSED_TEXT, False),
            ((404, "Board.Errors.BoardNotFound"), formats.ESTIMATE_FAILED_TEXT, True),
            ((404, None), formats.ESTIMATE_FAILED_TEXT, True),
            ((503, None), formats.ESTIMATE_FAILED_TEXT, True),
        )
        for (status, code), line, retry in cases:
            with self.subTest(status=status, code=code):
                view = loaded_view()
                view.on_failure(run_budget.classify_estimate_error(status, code))
                self.assertEqual(formats.estimate_failure_text(view.failure), line)
                self.assertEqual(run_budget.shows_retry(view.failure), retry)
        view = loaded_view()
        self.assertEqual(formats.estimate_failure_text(view.failure), "")
        self.assertFalse(run_budget.shows_retry(view.failure))


class StartEnabledTest(unittest.TestCase):
    def test_rule(self):
        # AC-1.11: enabled only with numbers, a loaded estimate that is not
        # re-reading or failed, no start in progress, and a valid budget.
        view = loaded_view()
        self.assertTrue(run_budget.start_enabled(numbers(), view, True, False))
        self.assertFalse(run_budget.start_enabled(numbers(), view, False, False))
        self.assertFalse(run_budget.start_enabled(numbers(), view, True, True))
        self.assertFalse(run_budget.start_enabled(None, view, True, False))
        view.on_begin()
        self.assertFalse(run_budget.start_enabled(numbers(), view, True, False))
        view.on_failure(run_budget.FAILED)
        self.assertFalse(run_budget.start_enabled(numbers(), view, True, False))
        self.assertFalse(
            run_budget.start_enabled(numbers(), run_budget.EstimateView(), True, False)
        )

    def test_free_run_ignores_the_field(self):
        # AC-1.11, FR-2: a free run starts with no budget to validate.
        view = loaded_view(estimate(FREE_ESTIMATE))
        self.assertTrue(
            run_budget.start_enabled(numbers(is_free=True), view, False, False)
        )


class CheckBudgetTest(unittest.TestCase):
    """The one check the panel enables Start from and its click sends."""

    def setUp(self):
        self.field = run_budget.BudgetFieldState()
        self.field.on_status("Pending")

    def test_loading_writes_nothing_and_keeps_start_off(self):
        # FR-1, AC-1.8: no numbers yet, so no default, no message, Start off.
        check = run_budget.check_budget(None, loaded_view(), self.field, "", False)
        self.assertEqual(check, run_budget.BudgetCheck(None, None, None, False))

    def test_default_is_written_and_sent(self):
        # AC-1.2, AC-1.11, FR-2: the first refresh writes the default, and
        # Start sends it as whole credits.
        check = run_budget.check_budget(numbers(), loaded_view(), self.field, "", False)
        self.assertEqual(check, run_budget.BudgetCheck("45", 45, None, True))
        self.assertIsInstance(check.credits, int)

    def test_failing_text_turns_start_off(self):
        # AC-1.4, AC-1.11: the typed text decides, in message order.
        self.field.on_user_text("12.5")
        check = run_budget.check_budget(
            numbers(), loaded_view(), self.field, "12.5", False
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
            numbers(), loaded_view(), self.field, "abc", False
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
        )
        self.assertEqual(check, run_budget.BudgetCheck(None, None, None, True))

    def test_start_follows_the_estimate_and_the_start_in_progress(self):
        # AC-1.11: a valid budget still waits for a loaded estimate, and
        # never starts twice.
        view = loaded_view()
        view.on_begin()
        check = run_budget.check_budget(numbers(), view, self.field, "45", False)
        self.assertFalse(check.start)
        self.assertEqual(check.credits, 45)
        check = run_budget.check_budget(
            numbers(), loaded_view(), self.field, "45", True
        )
        self.assertFalse(check.start)


if __name__ == "__main__":
    unittest.main()
