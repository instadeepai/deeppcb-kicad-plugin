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

"""The budget block's rules: its numbers, the default budget, validation, the
field across reads, the run estimate reads, the block's mode and the rows it
shows, and when Start Routing is enabled.

Standard library only, with no wx and no package-relative import, so the
tests load it by path. It imports neither contracts nor formats: boards and
estimates arrive duck-typed, and the panel composes the modules.
"""

import re
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Optional, Tuple

# validate_budget codes, in the order AC-1.4 checks them.
NOT_A_NUMBER = "NOT_A_NUMBER"
NOT_WHOLE = "NOT_WHOLE"
OUT_OF_RANGE = "OUT_OF_RANGE"

# classify_estimate_error results.
KEY_REFUSED = "KEY_REFUSED"
BOARD_UNREADABLE = "BOARD_UNREADABLE"
FAILED = "FAILED"

# block_mode results, besides KEY_REFUSED and FAILED above, which name the
# block with a failed read and no numbers to show.
INELIGIBLE = "INELIGIBLE"
LOADING = "LOADING"
FREE = "FREE"
TOO_LARGE = "TOO_LARGE"
FIELD = "FIELD"

BOARD_NOT_FOUND = "Board.Errors.BoardNotFound"
PENDING = "Pending"

CENT = Decimal("0.01")

# The web app's accepted input: whole digits, or groups of 3 after commas,
# then an optional fraction. "-5", "+5" and "1e3" are not numbers.
_BUDGET_PATTERN = re.compile(r"(\d+|\d{1,3}(,\d{3})+)(\.\d+)?", re.ASCII)


@dataclass(frozen=True)
class BudgetNumbers:
    minimum: Decimal
    recommended: Decimal
    cap: Decimal
    balance: Optional[Decimal]
    is_free: bool


def budget_numbers(board: Any, estimate: Any) -> Optional[BudgetNumbers]:
    """The block's numbers, or None while any source is missing (FR-1).

    `board` is a board read (contracts.DeepPCBBoard) whose `estimate` and
    `cap_credits` stay None until the board check ends; `estimate` is the run
    estimate (contracts.RunEstimate), which supplies the balance and whether
    the run is free. None means the block shows its loading state.

    A board read with 0 airwires has no estimate or cap even after the check.
    The run estimate prices that board from its floors, as the web app does,
    so its numbers stand in (DEV-28).
    """
    if board is None or estimate is None:
        return None
    if board.estimate is not None and board.cap_credits is not None:
        source, cap = board.estimate, board.cap_credits
    elif board.total_air_wires == 0:
        source, cap = estimate, estimate.cap_credits
    else:
        return None
    if (
        source.minimum_credits is None
        or source.recommended_board_credits is None
        or cap is None
    ):
        return None
    return BudgetNumbers(
        minimum=source.minimum_credits,
        recommended=source.recommended_board_credits,
        cap=cap,
        balance=estimate.balance_in_credits,
        is_free=estimate.is_free,
    )


def _to_decimal(value: Any) -> Decimal:
    """A credit amount as a Decimal; a float goes through its shortest repr."""
    return Decimal(repr(value) if isinstance(value, float) else value)


def floor_to_cent(value: Any) -> Decimal:
    """Round down to the cent on the exact value (FR-6): 44.996 gives 44.99.

    This module's own copy of formats.floor_to_cent, since pure modules
    cannot share code.
    """
    return _to_decimal(value).quantize(CENT, rounding=ROUND_FLOOR)


def shortfall(budget: Any, balance: Any) -> Optional[Decimal]:
    """The budget minus the balance rounded down to the cent (AC-2.1, AC-2.2).

    None when the balance covers the budget, or either is unknown.
    """
    if budget is None or balance is None:
        return None
    short = _to_decimal(budget) - floor_to_cent(balance)
    return short if short > 0 else None


def lower_budget_to(balance: Any, minimum: Any) -> Optional[int]:
    """The balance rounded down to whole credits, when it is at least the
    board's minimum (AC-2.4); None otherwise, or when either is unknown."""
    if balance is None or minimum is None:
        return None
    whole = _to_decimal(balance).to_integral_value(rounding=ROUND_FLOOR)
    return int(whole) if whole >= _to_decimal(minimum) else None


def default_budget(numbers: BudgetNumbers) -> int:
    """min(recommended, cap) in whole credits (AC-1.2).

    The server sends whole amounts. A fractional recommended amount rounds up
    and a fractional cap down, so the default stays a whole budget in range.
    """
    recommended = numbers.recommended.to_integral_value(rounding=ROUND_CEILING)
    cap = numbers.cap.to_integral_value(rounding=ROUND_FLOOR)
    return int(min(recommended, cap))


def validate_budget(
    text: str, minimum: Decimal, cap: Decimal
) -> Tuple[Optional[int], Optional[str]]:
    """`(credits, None)` for a valid budget, else `(None, code)` (AC-1.4).

    The first failure wins: NOT_A_NUMBER, NOT_WHOLE, then OUT_OF_RANGE.
    "1,000" and "45.0" are valid whole numbers.
    """
    value = text.strip()
    if not _BUDGET_PATTERN.fullmatch(value):
        return None, NOT_A_NUMBER
    amount = Decimal(value.replace(",", ""))
    if amount != amount.to_integral_value():
        return None, NOT_WHOLE
    if amount < minimum or amount > cap:
        return None, OUT_OF_RANGE
    return int(amount), None


class BudgetFieldState:
    """What the Budget field shows across reads (AC-1.10).

    A typed budget survives every read while the board stays Pending, and the
    panel checks it again against the new numbers. "Lower the budget" counts
    as typed. The typed text drops when the board leaves Pending, so the
    default shows when the panel opens and when the board returns to Pending.
    """

    def __init__(self):
        self._typed: Optional[str] = None
        # set_lowered changed the text behind the widget's back.
        self._write_owed = False

    def on_status(self, board_status: str) -> None:
        """Every applied board read, whoever started a run."""
        if board_status != PENDING:
            self._forget()

    def on_user_text(self, text: str) -> None:
        """The user edited the field, which already shows `text`."""
        self._typed = text
        self._write_owed = False

    def set_lowered(self, credits: int) -> None:
        """ "Lower the budget" (AC-2.4) set the field; it counts as typed."""
        self._typed = str(credits)
        self._write_owed = True

    def on_run_attempt(self) -> None:
        """The server accepted a start. Reads during the start never reach
        on_status, so the next Pending must start from the default."""
        self._forget()

    def text_for(self, default: int) -> Optional[str]:
        """The text to write into the field, or None to keep what it shows.

        Not a pure read: an owed "Lower the budget" write comes back once,
        so the caller must write it into the field.
        """
        if self._typed is None:
            return str(default)
        if self._write_owed:
            self._write_owed = False
            return self._typed
        return None

    def _forget(self) -> None:
        self._typed = None
        self._write_owed = False


def classify_estimate_error(status: Optional[int], error_code: Optional[str]) -> str:
    """KEY_REFUSED, BOARD_UNREADABLE or FAILED for a failed estimate read.

    Only a 404 that names the board counts as unreadable. Before an
    environment switches, the route itself answers a bare 404; reading that as
    "board gone" would loop estimate 404, board read Pending, estimate 404.
    """
    if status in (401, 403):
        return KEY_REFUSED
    if status == 404 and error_code == BOARD_NOT_FOUND:
        return BOARD_UNREADABLE
    return FAILED


class EstimateGate:
    """Which run estimate reads go out, and which results apply (FR-1).

    Runs on the UI thread only. A result applies when its read is the newest,
    the API key is still the one it read with, and the gate is open. An
    automatic read while another is in flight goes out once that one lands:
    the 5 s polling after a Cooper turn would otherwise overtake any read
    slower than 5 s, and no result would ever apply.
    """

    def __init__(self):
        self._latest = 0
        self._latest_key: Optional[str] = None
        self._in_flight = 0
        self._owed = False
        self._refused_key: Optional[str] = None
        self._closed = False

    def begin(self, api_key: Optional[str], automatic: bool) -> Optional[int]:
        """A token for a read about to go out, or None to send no read.

        None once closed; for an automatic read after a 401 or 403 on this
        key; and for an automatic read while another is in flight, which then
        comes back as `owed` from finish. Retry and a key change always read.
        """
        if self._closed:
            return None
        if automatic:
            if api_key == self._refused_key:
                return None
            if self._in_flight:
                self._owed = True
                return None
        self._latest += 1
        self._latest_key = api_key
        self._in_flight += 1
        return self._latest

    def finish(self, token: int, current_key: Optional[str]) -> Tuple[bool, bool]:
        """`(apply, owed)` for a read that landed; call it for every result.

        Both are decided before the owed read takes a token, so the coalesced
        result still applies.
        """
        self._in_flight -= 1
        if self._closed:
            return False, False
        apply = token == self._latest and current_key == self._latest_key
        owed = self._owed and not self._in_flight
        if owed:
            self._owed = False
        return apply, owed

    def refuse(self, api_key: Optional[str]) -> None:
        """A 401 or 403: no automatic read on this key until it changes."""
        self._refused_key = api_key

    def accept(self, api_key: Optional[str]) -> None:
        """A read with this key succeeded, so DeepPCB takes the key again:
        automatic reads on it resume."""
        if api_key == self._refused_key:
            self._refused_key = None

    def on_key_change(self) -> None:
        """Settings saved a key, the same one included: automatic reads
        resume until a read with it is refused."""
        self._refused_key = None

    def close(self) -> None:
        """The panel closed: no read goes out and no result applies (R-9)."""
        self._closed = True


class EstimateView:
    """The run estimate the block shows for the current API key.

    A re-read keeps the held estimate on screen with Start off. LOADING shows
    only while nothing is held and no read failed (block_mode). A failed
    re-read keeps the field and rows and adds the failure line under them.
    """

    def __init__(self):
        self.estimate: Any = None
        self.fetching = False
        # KEY_REFUSED or FAILED while the latest applied read failed.
        self.failure: Optional[str] = None

    @property
    def failed(self) -> bool:
        return self.failure is not None

    def on_begin(self) -> None:
        self.fetching = True

    def on_result(self, estimate: Any) -> None:
        self.estimate = estimate
        self.fetching = False
        self.failure = None

    def on_failure(self, failure: str = FAILED) -> None:
        """A failed read of kind `failure` (classify_estimate_error).

        BOARD_UNREADABLE shows as FAILED: the read ended, and story 8 adds
        the view for a board DeepPCB no longer has (DEV-9).
        """
        self.fetching = False
        self.failure = FAILED if failure == BOARD_UNREADABLE else failure

    def on_key_change(self) -> None:
        """The held estimate belongs to the old key's account."""
        self.estimate = None
        self.fetching = False
        self.failure = None


def cap_applies(numbers: BudgetNumbers) -> bool:
    """Whether the recommended credits pass the per-run cap (AC-1.5)."""
    return numbers.recommended > numbers.cap


def block_mode(board: Any, numbers: Optional[BudgetNumbers], view: EstimateView) -> str:
    """The budget block's mode for the latest board read and run estimate.

    The first that holds wins: INELIGIBLE (the board read says the server
    cannot route the board, AC-1.13), LOADING, KEY_REFUSED, FAILED, FREE
    (AC-1.7), TOO_LARGE (the minimum passes the cap, AC-1.6), FIELD.

    LOADING, KEY_REFUSED and FAILED apply only while the block has no numbers:
    `view` holds no estimate for the key, or the board read has none yet
    (FR-1). LOADING then needs no failed read either, so the failure line
    and Retry stay on screen during the next read (AC-1.8). With numbers, a
    re-read or a failed re-read keeps the held mode, and budget_view adds the
    failure line under it.
    """
    if board is not None and not board.routing_eligibility.is_valid:
        return INELIGIBLE
    if view.estimate is None or numbers is None:
        if view.failure is None:
            return LOADING
        # Every failure but a refused key reads as FAILED, so a new failure
        # kind never yields a mode budget_view does not know.
        return KEY_REFUSED if view.failure == KEY_REFUSED else FAILED
    if numbers.is_free:
        return FREE
    if numbers.minimum > numbers.cap:
        return TOO_LARGE
    return FIELD


def start_enabled(
    numbers: Optional[BudgetNumbers],
    view: EstimateView,
    validation_ok: bool,
    start_in_progress: bool,
    mode: str,
) -> bool:
    """Whether Start Routing is enabled (AC-1.11).

    Only in FREE or FIELD mode, so never for a board the server cannot route
    or one above the cap. Only while the estimate is loaded: off during each
    re-read, so Start never acts on numbers older than the latest read, and
    off after a failed one. Then the run is free, or the budget passes
    AC-1.4.
    """
    if start_in_progress or numbers is None or mode not in (FREE, FIELD):
        return False
    if view.estimate is None or view.fetching or view.failed:
        return False
    return mode == FREE or validation_ok


def shows_retry(failure: Optional[str]) -> bool:
    """Whether Retry shows beside the failure line (AC-1.8).

    Only for FAILED: a refused key gets no Retry, since the fix is under
    Settings.
    """
    return failure == FAILED


@dataclass(frozen=True)
class BudgetView:
    """Which budget block rows show: flags only, no text.

    The panel shows each widget from its flag and from nothing else, so every
    mode's layout has a test here.
    """

    # "Recommended for this board" and its value.
    recommended: bool
    # "Balance" and its value.
    balance: bool
    # The Budget label and field, with the hint under it.
    field: bool
    # The AC-1.4 message under the field.
    error: bool
    # AC-1.5: "The {cap}-credit cap applies to this run." under the field.
    cap_note: bool
    # AC-1.7: "Admin runs spend no credits." in place of the field.
    admin_line: bool
    # AC-1.6: "This board is too large to run within the {cap}-credit limit."
    too_large_line: bool
    # AC-1.13: the server's routingEligibility.reason in place of the block.
    reason_line: bool
    # AC-1.6, AC-1.13: runs the New Job flow.
    upload_again: bool
    # AC-1.8: the estimate failure line, and Retry beside it.
    failure_line: bool
    retry: bool
    # AC-2.1: "Short by {N credits}" and the Buy credits link.
    short_by: bool = False


def budget_view(
    mode: str,
    numbers: Optional[BudgetNumbers],
    *,
    failure: Optional[str] = None,
    error: Optional[str] = None,
    shortfall: Optional[Decimal] = None,
) -> BudgetView:
    """The rows the block shows in `mode` (block_mode).

    `failure` is the EstimateView's failure: its line, and Retry for FAILED,
    show in every mode but INELIGIBLE (AC-1.8), under the rows of a held
    mode. `error` is the check's validate_budget code, shown only under a
    field. `shortfall` (the module's shortfall) shows Short by only under a
    field (AC-2.1): INELIGIBLE hides it (AC-1.13), and FREE and TOO_LARGE
    have no field to fall short. All three are keyword-only, so an argument
    added later cannot land in one by position.
    """
    held = mode in (FREE, TOO_LARGE, FIELD)
    failure_line = failure is not None and mode != INELIGIBLE
    field = mode == FIELD
    return BudgetView(
        recommended=held,
        balance=mode in (TOO_LARGE, FIELD),
        field=field,
        error=field and error is not None,
        cap_note=field and numbers is not None and cap_applies(numbers),
        admin_line=mode == FREE,
        too_large_line=mode == TOO_LARGE,
        reason_line=mode == INELIGIBLE,
        upload_again=mode in (INELIGIBLE, TOO_LARGE),
        failure_line=failure_line,
        retry=failure_line and shows_retry(failure),
        short_by=field and shortfall is not None,
    )


@dataclass(frozen=True)
class BudgetCheck:
    """The field and Start Routing after one refresh of the block."""

    # The text to write into the field; None keeps what it shows.
    write: Optional[str]
    # The whole credits Start sends; None for a free run or a failing budget.
    credits: Optional[int]
    # The validate_budget code to show under the field; None when the budget
    # passes or the run is free.
    error: Optional[str]
    # Whether Start Routing is enabled (AC-1.11).
    start: bool


def check_budget(
    numbers: Optional[BudgetNumbers],
    view: EstimateView,
    field: BudgetFieldState,
    shown_text: str,
    start_in_progress: bool,
    mode: str,
) -> BudgetCheck:
    """The block's field, message and Start for the latest numbers (AC-1.4,
    AC-1.10, AC-1.11).

    `shown_text` is what the field shows now. The text the field will show
    after the write is the one validated, so a kept typed budget is checked
    against the new numbers. The panel enables Start from `start` and its
    click sends `credits`, so the button and the click follow one rule.
    `mode` is the block_mode the panel shows.

    Not a pure check: it takes the field's owed write (`text_for` returns
    it once), so the caller writes `write` into the field every time. The
    panel's `_refresh_budget_block` stays the only caller.
    """
    if numbers is None:
        return BudgetCheck(write=None, credits=None, error=None, start=False)
    write = field.text_for(default_budget(numbers))
    text = shown_text if write is None else write
    credits, error = validate_budget(text, numbers.minimum, numbers.cap)
    if numbers.is_free:
        # A free run sends no budget and ignores the field (FR-2).
        credits, error = None, None
    return BudgetCheck(
        write=write,
        credits=credits,
        error=error,
        start=start_enabled(numbers, view, error is None, start_in_progress, mode),
    )
