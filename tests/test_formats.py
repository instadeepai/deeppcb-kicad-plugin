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
import locale
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from module_loader import REPO_ROOT, load

formats = load("helpers/formats.py", "formats")
contracts = load("helpers/contracts.py", "contracts")
run_budget = load("helpers/run_budget.py", "run_budget")
routing_jobs = load("helpers/routing_jobs.py", "routing_jobs")
run_card = load("helpers/run_card.py", "run_card")

FR6_FLOOR = REPO_ROOT / "tests" / "fixtures" / "fr6_floor.json"

# Locale names for a non-English LC_TIME, Linux first, then Windows.
NON_ENGLISH_LOCALES = (
    "de_DE.UTF-8",
    "fr_FR.UTF-8",
    "German_Germany.1252",
    "French_France.1252",
)


def fr6_floor_cases():
    """The shared FR-6 table, read as floats and as parsed server JSON."""
    text = FR6_FLOOR.read_text(encoding="utf-8")
    as_floats = json.loads(text)["cases"]
    as_wire = contracts.parse_json(text)["cases"]
    return as_floats, as_wire


class FloorToCentTest(unittest.TestCase):
    def test_fr6_fixtures(self):
        # FR-6: 0.29, 1.13, 4.35 and 44.996 give 0.29, 1.13, 4.35 and 44.99,
        # whether they arrive as floats or as Decimal from the wire.
        as_floats, as_wire = fr6_floor_cases()
        self.assertEqual(len(as_floats), 4)
        for case in as_floats + as_wire:
            with self.subTest(value=case["value"]):
                floored = formats.floor_to_cent(case["value"])
                self.assertEqual(floored, Decimal(case["floor"]))
                self.assertEqual(str(floored), case["floor"])


class ToDecimalTest(unittest.TestCase):
    def test_float_goes_through_repr(self):
        # FR-6, R-6: a float that slips through keeps its shortest form.
        self.assertEqual(formats.to_decimal(4.35), Decimal("4.35"))
        self.assertEqual(formats.to_decimal(45), Decimal("45"))
        self.assertEqual(formats.to_decimal("1.13"), Decimal("1.13"))


class FormatAmountTest(unittest.TestCase):
    def test_half_up_to_the_cent(self):
        # FR-6, R-6: ROUND_HALF_UP, never round()'s half to even.
        self.assertEqual(formats.format_amount(Decimal("5.125")), "5.13")
        self.assertEqual(formats.format_amount(Decimal("2.675")), "2.68")
        self.assertEqual(formats.format_amount(Decimal("44.999")), "45")
        self.assertEqual(formats.format_amount(Decimal("45.0")), "45")


class FormatCreditsTest(unittest.TestCase):
    def test_units_and_grouping(self):
        # FR-6: whole amounts without decimals, others with 2, en-US
        # grouping, "credit" for exactly 1.
        cases = (
            (1, "1 credit"),
            (Decimal("1.00"), "1 credit"),
            (45, "45 credits"),
            (5.12, "5.12 credits"),
            (5000, "5,000 credits"),
            (1234.5, "1,234.50 credits"),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(formats.format_credits(value), expected)


class FormatBalanceTest(unittest.TestCase):
    def test_floors_before_format(self):
        # AC-1.3, FR-6: the balance shows rounded down to the cent.
        self.assertEqual(formats.format_balance(44.996), "44.99 credits")
        self.assertEqual(formats.format_balance(Decimal("44.996")), "44.99 credits")
        self.assertEqual(formats.format_balance(Decimal("1.009")), "1 credit")


class RangeErrorTextTest(unittest.TestCase):
    def test_cap_grouped(self):
        # AC-1.4, FR-6: {min} and {cap} print the amount only, grouped.
        self.assertEqual(
            formats.range_error_text(Decimal("27.0"), Decimal("5000.0")),
            "Choose between 27 and 5,000 credits for this run.",
        )


class CapTextTest(unittest.TestCase):
    def test_cap_note(self):
        # AC-1.5, FR-6: the cap prints grouped with no decimals, from the
        # wire's Decimal or a plain int.
        for cap in (Decimal("5000.0"), 5000):
            with self.subTest(cap=cap):
                self.assertEqual(
                    formats.cap_note_text(cap),
                    "The 5,000-credit cap applies to this run.",
                )

    def test_too_large(self):
        # AC-1.6, FR-6: the same cap format inside the too-large sentence.
        for cap in (Decimal("5000.0"), 5000):
            with self.subTest(cap=cap):
                self.assertEqual(
                    formats.too_large_text(cap),
                    "This board is too large to run within the 5,000-credit limit.",
                )


class BudgetErrorTextTest(unittest.TestCase):
    def test_spec_copy(self):
        # AC-1.4: the 3 messages, word for word, in validation order.
        self.assertEqual(
            formats.budget_error_text("NOT_A_NUMBER", 27, 5000),
            "Enter the budget as a number of credits.",
        )
        self.assertEqual(
            formats.budget_error_text("NOT_WHOLE", 27, 5000),
            "Use a whole number of credits for the budget.",
        )
        self.assertEqual(
            formats.budget_error_text("OUT_OF_RANGE", 27, 5000),
            "Choose between 27 and 5,000 credits for this run.",
        )

    def test_every_validation_code_has_text(self):
        # AC-1.4: every code run_budget.validate_budget returns maps to a message.
        for code in (
            run_budget.NOT_A_NUMBER,
            run_budget.NOT_WHOLE,
            run_budget.OUT_OF_RANGE,
        ):
            with self.subTest(code=code):
                self.assertTrue(formats.budget_error_text(code, 27, 5000))


class FixedCopyTest(unittest.TestCase):
    def test_budget_block_sentences(self):
        # AC-1.8, AC-1.9, AC-1.10: the block's fixed sentences, word for word.
        self.assertEqual(
            formats.BUDGET_HINT_TEXT,
            "Applies to Start Routing. Cooper picks its own budget unless you "
            "name one in the chat.",
        )
        self.assertEqual(
            formats.RUN_PAYS_TEXT,
            "A run pays only for the time it uses. Stop it to get the unused "
            "credits back. While this panel is open, the plugin stops the run "
            "once it stops improving.",
        )
        self.assertEqual(
            formats.KEY_REFUSED_TEXT,
            "DeepPCB refused the API key. Check it under Settings.",
        )
        self.assertEqual(
            formats.ESTIMATE_FAILED_TEXT, "We couldn't load the run estimate."
        )
        self.assertNotIn("unlock fee", formats.RUN_PAYS_TEXT)

    def test_budget_block_labels(self):
        # AC-1.1, AC-1.3: the spec's words, with the colon every Status
        # panel label carries (DEV-15).
        self.assertEqual(formats.RECOMMENDED_LABEL, "Recommended for this board:")
        self.assertEqual(formats.BALANCE_LABEL, "Balance:")
        self.assertEqual(formats.BUDGET_LABEL, "Budget (credits):")

    def test_admin_run_line(self):
        # AC-1.7: a free run's line, word for word; a sentence, so no colon.
        self.assertEqual(formats.ADMIN_RUN_TEXT, "Admin runs spend no credits.")

    def test_start_dialogs(self):
        # AC-2.6, AC-2.9, AC-2.11: the start dialogs' fixed copy, word for word.
        self.assertEqual(
            formats.BALANCE_CHANGED_TEXT, "Your balance changed. Try again."
        )
        self.assertEqual(
            formats.UNCONFIRMED_TEXT,
            "We couldn't confirm that the run started. Check your connection and "
            "try again.",
        )
        self.assertEqual(formats.START_REFUSED_TITLE, "Could not start routing")

    def test_every_estimate_failure_has_its_line(self):
        # AC-1.8: each failure kind an EstimateView holds maps to its line;
        # no failure shows no line.
        self.assertEqual(
            formats.estimate_failure_text(run_budget.KEY_REFUSED),
            formats.KEY_REFUSED_TEXT,
        )
        self.assertEqual(
            formats.estimate_failure_text(run_budget.FAILED),
            formats.ESTIMATE_FAILED_TEXT,
        )
        self.assertEqual(formats.estimate_failure_text(None), "")


class ShortByTextTest(unittest.TestCase):
    def test_units(self):
        # AC-2.1, FR-6: "{N credits}", "credit" for exactly 1, cents kept.
        self.assertEqual(formats.short_by_text(Decimal("1")), "Short by 1 credit")
        self.assertEqual(
            formats.short_by_text(Decimal("0.01")), "Short by 0.01 credits"
        )
        self.assertEqual(formats.short_by_text(Decimal("45.0")), "Short by 45 credits")
        self.assertEqual(formats.short_by_text(5000), "Short by 5,000 credits")

    def test_lower_budget_button(self):
        # AC-2.4, FR-6: "{N}" prints the amount only; "credits" is literal.
        self.assertEqual(
            formats.lower_budget_text(44), "Lower the budget to 44 credits"
        )
        self.assertEqual(
            formats.lower_budget_text(1234), "Lower the budget to 1,234 credits"
        )


class StartOutcomeTextTest(unittest.TestCase):
    def test_with_and_without_credits(self):
        # AC-2.10, FR-6: the reserved credits per FR-6, and no credits clause
        # for a free run.
        self.assertEqual(
            formats.start_outcome_text("NOT_STARTED", Decimal("45.0")),
            "The run could not start. Its 45 credits are back in your balance.",
        )
        self.assertEqual(
            formats.start_outcome_text("STILL_STARTING", Decimal("45.0")),
            "The run is still starting. 45 credits are reserved; a run that never "
            "starts gets them all back.",
        )
        self.assertEqual(
            formats.start_outcome_text("STILL_STARTING", Decimal("1234.5")),
            "The run is still starting. 1,234.50 credits are reserved; a run that "
            "never starts gets them all back.",
        )
        self.assertEqual(
            formats.start_outcome_text("NOT_STARTED", None), "The run could not start."
        )
        self.assertEqual(
            formats.start_outcome_text("STILL_STARTING", None),
            "The run is still starting.",
        )
        self.assertEqual(
            formats.start_outcome_text("BALANCE_CHANGED", None),
            formats.BALANCE_CHANGED_TEXT,
        )
        self.assertEqual(
            formats.start_outcome_text("UNCONFIRMED", None), formats.UNCONFIRMED_TEXT
        )
        # AC-1.8 (review D-4): a refused key names its next step.
        self.assertEqual(
            formats.start_outcome_text("KEY_REFUSED", None),
            "DeepPCB refused the API key. Check it under Settings.",
        )


class StopOutcomeTextTest(unittest.TestCase):
    def test_texts(self):
        # AC-3.8, AC-3.13: each Stop outcome's line word for word; no line
        # for an accepted Stop, a run that already ended or a reload; a
        # refusal shows the server's message.
        self.assertEqual(
            formats.stop_outcome_text("STOP_NOT_STARTED_YET"),
            "The run has not started yet. Try Stop again in a few seconds.",
        )
        self.assertEqual(
            formats.stop_outcome_text("STOP_ABOUT_TO_END"), "The run is about to end."
        )
        self.assertEqual(
            formats.stop_outcome_text("STOP_STILL_RUNNING"),
            "We couldn't reach DeepPCB to stop the run. It is still running and "
            "spending credits. Try Stop again.",
        )
        for outcome in ("STOP_ACCEPTED", "STOP_ALREADY_ENDED", "STOP_RELOAD"):
            with self.subTest(outcome=outcome):
                self.assertIsNone(formats.stop_outcome_text(outcome))
                self.assertIsNone(formats.stop_outcome_text(outcome, "Ignored."))
        self.assertEqual(
            formats.stop_outcome_text(
                "STOP_REFUSED", "User is not allowed to perform this action"
            ),
            "User is not allowed to perform this action",
        )
        # The fixed sentences ignore a message.
        self.assertEqual(
            formats.stop_outcome_text("STOP_ABOUT_TO_END", "Ignored."),
            "The run is about to end.",
        )

    def test_refused_empty_message(self):
        # Story AC (copy approved at the plan challenge, 2026-12-11): a
        # refused Stop with no server message, a 401 with no body for
        # example.
        self.assertEqual(
            formats.stop_outcome_text("STOP_REFUSED"),
            "Could not stop the run. Try again.",
        )
        self.assertEqual(
            formats.stop_outcome_text("STOP_REFUSED", ""), formats.STOP_REFUSED_TEXT
        )


class OutcomeTextCoverageTest(unittest.TestCase):
    def test_start_outcomes(self):
        # AC-2.2 to AC-2.11: every start outcome routing_jobs returns has its
        # entry here, so a new outcome cannot reach the panel with no text.
        # "" for the outcomes whose dialog shows the server's message, or
        # that show no dialog; no text holds a code or a status.
        with_text = {
            routing_jobs.NOT_STARTED,
            routing_jobs.STILL_STARTING,
            routing_jobs.BALANCE_CHANGED,
            routing_jobs.UNCONFIRMED,
            routing_jobs.KEY_REFUSED,
        }
        self.assertEqual(len(routing_jobs.START_OUTCOMES), 11)
        for outcome in routing_jobs.START_OUTCOMES:
            for credits in (Decimal("45.0"), None):
                with self.subTest(outcome=outcome, credits=credits):
                    text = formats.start_outcome_text(outcome, credits)
                    self.assertEqual(bool(text), outcome in with_text)
                    self.assertNotIn(outcome, text)
                    self.assertNotIn("Errors.", text)

    def test_stop_outcomes(self):
        # AC-3.8, AC-3.13: every Stop outcome routing_jobs returns has its
        # entry here, so a new outcome cannot reach the card with no text;
        # the outcomes with a sentence are the ones run_card shows a line
        # for, and no text holds a code or a status.
        self.assertEqual(len(routing_jobs.STOP_OUTCOMES), 7)
        for outcome in routing_jobs.STOP_OUTCOMES:
            for message in ("", "Not allowed."):
                with self.subTest(outcome=outcome, message=message):
                    text = formats.stop_outcome_text(outcome, message)
                    self.assertEqual(
                        text is not None, outcome in run_card.STOP_LINE_OUTCOMES
                    )
                    self.assertNotIn(outcome, text or "")
                    self.assertNotIn("Errors.", text or "")
                    line = run_card.CardLine(run_card.STOP_LINE, (outcome, message))
                    self.assertEqual(formats.card_line_text(line), text or "")
        self.assertTrue(
            set(run_card.STOP_LINE_OUTCOMES) <= set(routing_jobs.STOP_OUTCOMES)
        )
        # The accepted Stop keeps Stop off until a read (review S-2, D-4).
        self.assertEqual(run_card.STOP_ACCEPTED_OUTCOME, routing_jobs.STOP_ACCEPTED)
        # The panel reloads the board exactly for the outcomes with no line,
        # but never for STOP_STILL_RUNNING, whose line asks to Stop again.
        for outcome in routing_jobs.STOP_OUTCOMES:
            with self.subTest(outcome=outcome):
                self.assertEqual(
                    routing_jobs.StopResult(outcome).reloads,
                    outcome not in run_card.STOP_LINE_OUTCOMES,
                )

    def test_card_lines(self):
        # AC-3.1, AC-3.8, AC-3.11, AC-3.13: every line kind run_card gives
        # has its sentence, so a new kind cannot reach the card with no text.
        values = {
            run_card.PAUSED_LINE: datetime(2026, 12, 13, 12, 8, tzinfo=timezone.utc),
            run_card.STOP_LINE: ("STOP_ABOUT_TO_END", ""),
            run_card.STARTING_LINE: run_card.STARTING_STOP_TEXT,
            run_card.RUN_LINE: run_card.RunProgress(505, None, None),
        }
        self.assertEqual(set(values), set(run_card.LINE_KINDS))
        for kind in run_card.LINE_KINDS:
            with self.subTest(kind=kind):
                line = run_card.CardLine(kind, values[kind])
                self.assertTrue(formats.card_line_text(line, timezone.utc))
        self.assertEqual(formats.card_line_text(None), "")
        self.assertEqual(
            formats.card_line_text(
                run_card.CardLine(
                    run_card.RUN_LINE, run_card.RunProgress(505, None, None)
                )
            ),
            "8m 25s left",
        )


class FormatDateTest(unittest.TestCase):
    MONTHS = (
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "May",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Oct",
        "Nov",
        "Dec",
    )

    def assert_english_months(self):
        for number, name in enumerate(self.MONTHS, start=1):
            moment = datetime(2026, number, 5, 9, 7, tzinfo=timezone.utc)
            self.assertEqual(
                formats.format_date(moment, timezone.utc), f"05 {name} 2026, 09:07"
            )

    def test_english_months(self):
        # FR-6: "dd Mon yyyy, HH:mm" with English months whatever the system
        # language; the spec's example; a year wrap at +01:00.
        self.assertEqual(
            formats.format_date(
                datetime(2026, 11, 28, 20, 19, tzinfo=timezone.utc), timezone.utc
            ),
            "28 Nov 2026, 20:19",
        )
        plus_one = timezone(timedelta(hours=1))
        self.assertEqual(
            formats.format_date(
                datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc), plus_one
            ),
            "01 Jan 2027, 00:30",
        )
        self.assert_english_months()

        saved = locale.setlocale(locale.LC_TIME)
        try:
            for name in NON_ENGLISH_LOCALES:
                try:
                    locale.setlocale(locale.LC_TIME, name)
                except locale.Error:
                    continue
                with self.subTest(locale=name):
                    self.assert_english_months()
        finally:
            locale.setlocale(locale.LC_TIME, saved)

    def test_local_time_by_default(self):
        # FR-6: dates show in local time.
        moment = datetime(2026, 11, 28, 20, 19, tzinfo=timezone.utc)
        local = moment.astimezone()
        self.assertEqual(
            formats.format_date(moment),
            f"{local.day:02d} {self.MONTHS[local.month - 1]} {local.year}, "
            f"{local.hour:02d}:{local.minute:02d}",
        )


class FormatTimeLeftTest(unittest.TestCase):
    def test_thresholds(self):
        # AC-3.2: "{h}h {m}m left" from 1 hour up, "{m}m {s}s left" below.
        cases = {
            505: "8m 25s left",
            3599: "59m 59s left",
            3600: "1h 0m left",
            7325: "2h 2m left",
            0: "0m 0s left",
        }
        for seconds, expected in cases.items():
            with self.subTest(seconds=seconds):
                self.assertEqual(formats.format_time_left(seconds), expected)


class RunLineTest(unittest.TestCase):
    def test_with_and_without_budget(self):
        # AC-3.1, AC-3.2, AC-3.3, FR-6: credits left floored to the cent,
        # whole amounts without decimals, en-US grouping; the time alone
        # without a credits clause; nothing without progress (AC-3.4).
        progress = run_card.RunProgress
        twenty = Decimal("20.0")
        cases = (
            (
                progress(505, twenty, twenty * Decimal(505) / Decimal(1200)),
                "8m 25s left · 8.41 of 20 credits left",
            ),
            (
                progress(600, Decimal("50.0"), Decimal("10")),
                "10m 0s left · 10 of 50 credits left",
            ),
            (
                progress(30, twenty, Decimal("9.999")),
                "0m 30s left · 9.99 of 20 credits left",
            ),
            (
                progress(3725, Decimal("5000.0"), Decimal("1234.5")),
                "1h 2m left · 1,234.50 of 5,000 credits left",
            ),
            (progress(0, twenty, Decimal("0")), "0m 0s left · 0 of 20 credits left"),
            (progress(505, None, None), "8m 25s left"),
            (progress(505, twenty, None), "8m 25s left"),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(formats.run_line(value), expected)
        self.assertEqual(formats.run_line(None), "")


class PausedTextTest(unittest.TestCase):
    def test_copy(self):
        # AC-3.11, FR-6: the Paused line word for word, with the deadline as
        # "dd Mon yyyy, HH:mm" in the given zone.
        until = datetime(2026, 12, 13, 12, 8, 35, 123456, tzinfo=timezone.utc)
        self.assertEqual(
            formats.paused_text(until, timezone.utc),
            "Paused by a DeepPCB update. DeepPCB continues it by 13 Dec 2026, "
            "12:08, or returns its unused credits. You can stop it once it "
            "continues.",
        )
        self.assertIn(
            "by 13 Dec 2026, 13:08,",
            formats.paused_text(until, timezone(timedelta(hours=1))),
        )


class DoNotEditTextTest(unittest.TestCase):
    def test_budget_note(self):
        # AC-3.7: the note adds "Stop returns the unused credits." only when
        # the run took a budget.
        self.assertEqual(
            formats.STOP_RETURNS_CREDITS_TEXT, "Stop returns the unused credits."
        )
        self.assertEqual(
            formats.do_not_edit_text(False),
            "Please avoid modifying the board while the job is running. Use Stop "
            "to make changes.",
        )
        self.assertEqual(
            formats.do_not_edit_text(True),
            "Please avoid modifying the board while the job is running. Use Stop "
            "to make changes. Stop returns the unused credits.",
        )


if __name__ == "__main__":
    unittest.main()
