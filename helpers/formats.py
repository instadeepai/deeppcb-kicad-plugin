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

"""FR-6 formats, and every fixed sentence the spec writes for the panels.

A panel takes its sentences from here, as a constant or a builder, never as
a literal of its own. Standard library only, with no wx and no
package-relative import, so the tests load it by path.
"""

from datetime import datetime, tzinfo
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Any, Optional

# strftime("%b") follows the locale KiCad runs under; FR-6 wants English
# month abbreviations whatever the system language.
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

CENT = Decimal("0.01")

# AC-1.4, in the order validation checks them.
NOT_A_NUMBER_TEXT = "Enter the budget as a number of credits."
NOT_WHOLE_TEXT = "Use a whole number of credits for the budget."

# AC-1.10: under the Budget field.
BUDGET_HINT_TEXT = (
    "Applies to Start Routing. Cooper picks its own budget unless you name one "
    "in the chat."
)

# AC-1.9: replaces v1.3.0's unlock-fee line.
RUN_PAYS_TEXT = (
    "A run pays only for the time it uses. Stop it to get the unused credits "
    "back. While this panel is open, the plugin stops the run once it stops "
    "improving."
)

# AC-1.8: the estimate read answered 401 or 403 (no Retry). The confirm's
# 401 or 403 shows it too (review D-4).
KEY_REFUSED_TEXT = "DeepPCB refused the API key. Check it under Settings."

# AC-1.8: any other estimate failure (with Retry).
ESTIMATE_FAILED_TEXT = "We couldn't load the run estimate."

# AC-1.7: a free run (an admin run), in place of the field.
ADMIN_RUN_TEXT = "Admin runs spend no credits."

# AC-1.1, AC-1.3: the budget block's row labels. They end in a colon, as
# every label/value row in the Status panel does ("Board Status:").
RECOMMENDED_LABEL = "Recommended for this board:"
BALANCE_LABEL = "Balance:"
BUDGET_LABEL = "Budget (credits):"

# AC-2.6: the confirm answered that the balance changed at the same moment.
BALANCE_CHANGED_TEXT = "Your balance changed. Try again."

# AC-2.9: a lost confirm answer, and the board still Pending.
UNCONFIRMED_TEXT = (
    "We couldn't confirm that the run started. Check your connection and try again."
)

# AC-2.11: any other refusal, with the server's message.
START_REFUSED_TITLE = "Could not start routing"

# v1.3.0's do-not-edit note under the card while a run goes.
DO_NOT_EDIT_TEXT = (
    "Please avoid modifying the board while the job is running. Use Stop to make "
    "changes."
)

# AC-3.7: the note adds this when the run took a budget.
STOP_RETURNS_CREDITS_TEXT = "Stop returns the unused credits."

# AC-3.8: a Stop refused while the run has not started, or about to end.
STOP_NOT_STARTED_YET_TEXT = (
    "The run has not started yet. Try Stop again in a few seconds."
)
STOP_ABOUT_TO_END_TEXT = "The run is about to end."

# AC-3.13: a lost Stop answer, and the run still going.
STOP_STILL_RUNNING_TEXT = (
    "We couldn't reach DeepPCB to stop the run. It is still running and spending "
    "credits. Try Stop again."
)

# A refused Stop whose answer holds no message, a 401 with no body for
# example (copy approved at the plan challenge, 2026-12-11).
STOP_REFUSED_TEXT = "Could not stop the run. Try again."

# Keyed by the Stop outcomes helpers/routing_jobs.py returns; None where the
# card shows no line (the panel reloads the board). STOP_REFUSED shows the
# server's message, so stop_outcome_text builds it.
_STOP_OUTCOME_TEXTS = {
    "STOP_ACCEPTED": None,
    "STOP_ALREADY_ENDED": None,
    "STOP_RELOAD": None,
    "STOP_NOT_STARTED_YET": STOP_NOT_STARTED_YET_TEXT,
    "STOP_ABOUT_TO_END": STOP_ABOUT_TO_END_TEXT,
    "STOP_STILL_RUNNING": STOP_STILL_RUNNING_TEXT,
}

# Keyed by the start outcomes helpers/routing_jobs.py returns. "" where no
# sentence of this module shows: the run started or ended (no dialog), or the
# dialog shows the server's message. NOT_STARTED and STILL_STARTING embed the
# reserved credits, so start_outcome_text builds them. A refused key gets
# AC-1.8's sentence, which names the next step (review D-4).
_START_OUTCOME_TEXTS = {
    "STARTED": "",
    "ENDED": "",
    "ALREADY_STARTED": "",
    "INSUFFICIENT_CREDITS": "",
    "INVALID_BUDGET": "",
    "REFUSED": "",
    "BALANCE_CHANGED": BALANCE_CHANGED_TEXT,
    "UNCONFIRMED": UNCONFIRMED_TEXT,
    "KEY_REFUSED": KEY_REFUSED_TEXT,
}

# Keyed by the failure kinds helpers/run_budget.py EstimateView holds.
_ESTIMATE_FAILURES = {
    "KEY_REFUSED": KEY_REFUSED_TEXT,
    "FAILED": ESTIMATE_FAILED_TEXT,
}

# Keyed by the codes helpers/run_budget.py validate_budget returns;
# OUT_OF_RANGE embeds the numbers, so range_error_text builds it.
_BUDGET_ERRORS = {
    "NOT_A_NUMBER": NOT_A_NUMBER_TEXT,
    "NOT_WHOLE": NOT_WHOLE_TEXT,
}


def to_decimal(value: Any) -> Decimal:
    """A credit amount as a Decimal.

    A float goes through its shortest repr, so 4.35 gives Decimal("4.35"),
    never the binary expansion Decimal(4.35) would give.
    """
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(repr(value))
    return Decimal(value)


def floor_to_cent(value: Any) -> Decimal:
    """Round down to the cent, on the exact decimal value (44.996 gives 44.99)."""
    return to_decimal(value).quantize(CENT, rounding=ROUND_FLOOR)


def format_amount(value: Any) -> str:
    """`{x}`: "45", "5.12", "5,000", "1,234.50".

    Rounds half up to the cent; a whole result shows no decimals. Grouping is
    en-US whatever the locale.
    """
    amount = to_decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)
    if amount == amount.to_integral_value():
        return format(amount, ",.0f")
    return format(amount, ",.2f")


def format_credits(value: Any) -> str:
    """`{x credits}`: "1 credit", "45 credits", "5.12 credits"."""
    amount = format_amount(value)
    return f"{amount} credit" if amount == "1" else f"{amount} credits"


def format_balance(value: Any) -> str:
    """A balance, rounded down to the cent before it shows: "44.99 credits"."""
    return format_credits(floor_to_cent(value))


def format_date(moment: datetime, tz: Optional[tzinfo] = None) -> str:
    """`{date}`: "28 Nov 2026, 20:19", in local time unless `tz` is given."""
    local = moment.astimezone(tz)
    return (
        f"{local.day:02d} {MONTHS[local.month - 1]} {local.year:04d}, "
        f"{local.hour:02d}:{local.minute:02d}"
    )


def range_error_text(minimum: Any, cap: Any) -> str:
    """AC-1.4's third message, with both amounts per FR-6 ("27", "5,000")."""
    return (
        f"Choose between {format_amount(minimum)} and {format_amount(cap)} "
        "credits for this run."
    )


def cap_note_text(cap: Any) -> str:
    """AC-1.5's note under the field when the recommended credits pass the
    cap, with the cap per FR-6 ("5,000")."""
    return f"The {format_amount(cap)}-credit cap applies to this run."


def too_large_text(cap: Any) -> str:
    """AC-1.6's sentence in place of the field when the minimum passes the
    cap, with the cap per FR-6 ("5,000")."""
    return (
        f"This board is too large to run within the {format_amount(cap)}-credit limit."
    )


def budget_error_text(code: str, minimum: Any, cap: Any) -> str:
    """The AC-1.4 message for a validate_budget code."""
    if code == "OUT_OF_RANGE":
        return range_error_text(minimum, cap)
    return _BUDGET_ERRORS[code]


def estimate_failure_text(failure: Optional[str]) -> str:
    """The AC-1.8 line for the failure an EstimateView holds; "" for none."""
    return _ESTIMATE_FAILURES.get(failure, "")


def short_by_text(amount: Any) -> str:
    """AC-2.1's line under the field: "Short by 5 credits"."""
    return f"Short by {format_credits(amount)}"


def lower_budget_text(credits: Any) -> str:
    """AC-2.4's button: "Lower the budget to 44 credits" (`{N}` prints the
    amount only, so "credits" stays plural)."""
    return f"Lower the budget to {format_amount(credits)} credits"


def start_outcome_text(outcome: str, credits_reserved: Any) -> str:
    """The sentence a start outcome's dialog shows (AC-1.8, AC-2.6, AC-2.9,
    AC-2.10).

    NOT_STARTED and STILL_STARTING drop the credits clause when
    `credits_reserved` is None (a free run, or none known). "" for an
    outcome whose dialog shows the server's message, or that shows none.
    """
    if outcome == "NOT_STARTED":
        if credits_reserved is None:
            return "The run could not start."
        return (
            "The run could not start. Its "
            f"{format_credits(credits_reserved)} are back in your balance."
        )
    if outcome == "STILL_STARTING":
        if credits_reserved is None:
            return "The run is still starting."
        return (
            f"The run is still starting. {format_credits(credits_reserved)} are "
            "reserved; a run that never starts gets them all back."
        )
    return _START_OUTCOME_TEXTS[outcome]


def format_time_left(seconds: int) -> str:
    """AC-3.2: "{h}h {m}m left" from 1 hour up, "{m}m {s}s left" below."""
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes}m left"
    return f"{minutes}m {secs}s left"


def run_line(progress: Any) -> str:
    """AC-3.1 to AC-3.3: "8m 25s left · 8.41 of 20 credits left", or the
    time alone for a run with no credits clause; "" for no progress.

    `progress` is a helpers/run_card.py RunProgress. The credits left are
    rounded down to the cent; whole amounts show no decimals (FR-6).
    """
    if progress is None:
        return ""
    time_left = format_time_left(progress.seconds_left)
    if progress.budget is None or progress.credits_left is None:
        return time_left
    return (
        f"{time_left} · {format_amount(floor_to_cent(progress.credits_left))} of "
        f"{format_amount(progress.budget)} credits left"
    )


def paused_text(until: datetime, tz: Optional[tzinfo] = None) -> str:
    """AC-3.11: the card's line while a deployment pauses the run, with the
    pause deadline per FR-6, in local time unless `tz` is given."""
    return (
        "Paused by a DeepPCB update. DeepPCB continues it by "
        f"{format_date(until, tz)}, or returns its unused credits. You can stop "
        "it once it continues."
    )


def do_not_edit_text(budget_note: bool) -> str:
    """The note under the card while a run goes; with `budget_note` (the run
    took a budget) it adds "Stop returns the unused credits." (AC-3.7)."""
    if budget_note:
        return f"{DO_NOT_EDIT_TEXT} {STOP_RETURNS_CREDITS_TEXT}"
    return DO_NOT_EDIT_TEXT


def stop_outcome_text(outcome: str, message: str = "") -> Optional[str]:
    """The card's line for a Stop outcome (AC-3.8, AC-3.13); None for an
    outcome that shows none.

    STOP_REFUSED shows the server's message, or "Could not stop the run. Try
    again." when it is empty. No text holds a code or a status.
    """
    if outcome == "STOP_REFUSED":
        return message or STOP_REFUSED_TEXT
    return _STOP_OUTCOME_TEXTS[outcome]


def card_line_text(line: Any, tz: Optional[tzinfo] = None) -> str:
    """The sentence of a helpers/run_card.py CardLine; "" for no line.

    Keyed by the run_card line kinds, which this module cannot import.
    """
    if line is None:
        return ""
    if line.kind == "PAUSED":
        return paused_text(line.value, tz)
    if line.kind == "STOP":
        outcome, message = line.value
        return stop_outcome_text(outcome, message) or ""
    if line.kind == "STARTING":
        # run_card holds the sentence: the disabled Stop's tooltip shows it too.
        return line.value
    if line.kind == "RUN":
        return run_line(line.value)
    raise ValueError(f"no card line text for {line.kind!r}")
