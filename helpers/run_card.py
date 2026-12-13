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

"""What the Status panel's card shows for a board read: the status word, the
shared Stop/New Job button, the card's one status line, and when the rating
prompt opens.

Standard library only, with no wx and no package-relative import, so the
tests load it by path. Boards are duck-typed from helpers/contracts.py; the
panel turns a CardLine into its sentence through helpers/formats.py.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

# The shared button's action. The panel labels the button from it and
# dispatches the click on it, so the label and the click cannot disagree
# (challenge I-5). NONE hides the button.
STOP = "STOP"
NEW_JOB = "NEW_JOB"
NONE = "NONE"

# AC-3.11: the status word while a deployment pauses the run.
PAUSED_STATUS_WORD = "Paused"

# CardLine kinds; helpers/formats.py card_line_text holds a sentence for each.
# Later stories add the EC-3 line on top, then the Stop outcome, the
# convergence line and the Starting sentence between these two.
PAUSED_LINE = "PAUSED"
RUN_LINE = "RUN"
LINE_KINDS = (PAUSED_LINE, RUN_LINE)

# The rating prompt opens on a transition into one of these. StopFailed
# behaves like Stopped (AC-3.10); a Failed run does not ask for a rating.
RATING_STATES = ("Done", "Stopped", "StopFailed")


@dataclass(frozen=True)
class RunProgress:
    """A running run's time and credits left (AC-3.1 to AC-3.3).

    `budget` is None for a run that took none, or whose budget entry the
    board does not hold; `credits_left` is None whenever no credits clause
    shows. Unrounded: helpers/formats.py floors it to the cent.
    """

    seconds_left: int
    budget: Optional[Decimal]
    credits_left: Optional[Decimal]


@dataclass(frozen=True)
class CardLine:
    """The card's status line: a kind from LINE_KINDS and what its sentence
    needs (the pause deadline, or a RunProgress)."""

    kind: str
    value: Any


@dataclass(frozen=True)
class CardState:
    """Built with the status word and the action by position and every other
    field by keyword, so each branch names what it sets (review D-4)."""

    # None leaves the panel's own word ("Loading...", "Unavailable").
    status_word: Optional[str]
    button_action: str
    button_enabled: bool = False
    # Whether the do-not-edit note adds "Stop returns the unused credits."
    # (AC-3.7).
    budget_note: bool = False
    paused_until: Optional[datetime] = None
    # Derived again on every read; the panel never sets the line from
    # anywhere else. None hides it.
    line: Optional[CardLine] = None
    # None: the panel calls UnsetToolTip().
    tooltip: Optional[str] = None


def _budget(head: Any) -> Optional[Decimal]:
    """The budget the newest run took: the reserved credits of its chain
    head (DeepPCBBoard.budget_workflow).

    None for a run that took none (free, admin: 0) and for a broken chain
    (no head).
    """
    if head is None or head.credits_reserved is None or head.credits_reserved <= 0:
        return None
    return head.credits_reserved


def run_progress(board: Any, now: datetime) -> Optional[RunProgress]:
    """Time and credits left while the board is Running or
    ReceivingRevisions with an end time; None otherwise (AC-3.4).

    Every value comes from the board, never from the budget the panel sent
    (AC-3.5). The time left counts down to the newest entry's end; the
    credits come from the chain head, which holds the budget of a run a
    deployment continued (AC-3.6, F-2). `now` must be aware: the server's
    times are.
    """
    if board is None or not board.is_running():
        return None
    newest = board.newest_workflow()
    if newest is None or newest.ends_on is None:
        return None
    # The same whole seconds feed the text and the credits.
    seconds_left = max(0, int((newest.ends_on - now).total_seconds()))
    head = board.budget_workflow()
    budget = _budget(head)
    if budget is None:
        return RunProgress(seconds_left, None, None)
    if head.started_on is None or head.ends_on is None:
        return RunProgress(seconds_left, budget, None)
    # Decimal on both sides: a Decimal divided by a timedelta or a float
    # raises TypeError.
    length = Decimal(int((head.ends_on - head.started_on).total_seconds()))
    if length <= 0:
        return RunProgress(seconds_left, budget, None)
    return RunProgress(seconds_left, budget, budget * Decimal(seconds_left) / length)


def card_state(
    board: Any, now: datetime, unreadable: Optional[str] = None
) -> CardState:
    """The card for the last board read; `board` None before any read.

    `unreadable` (story 8: the board can no longer be read) gives New Job
    whatever the last read said, also with no read at all.
    """
    if unreadable is not None:
        return CardState(None, NEW_JOB, button_enabled=True)
    if board is None:
        return CardState(None, NONE)

    paused_until = board.awaits_system_resume_until
    if paused_until is not None:
        # A paused run reads Stopped: no New Job while DeepPCB may still
        # continue it and spend credits again (F-1).
        return CardState(
            PAUSED_STATUS_WORD,
            NONE,
            paused_until=paused_until,
            line=CardLine(PAUSED_LINE, paused_until),
        )

    status_word = board.board_status
    took_budget = _budget(board.budget_workflow()) is not None
    if board.is_running():
        progress = run_progress(board, now)
        line = CardLine(RUN_LINE, progress) if progress is not None else None
        return CardState(
            status_word, STOP, button_enabled=True, budget_note=took_budget, line=line
        )
    if board.is_starting():
        return CardState(
            status_word, STOP, button_enabled=True, budget_note=took_budget
        )
    if board.is_finished():
        # StopFailed included (AC-3.10, D-2).
        return CardState(status_word, NEW_JOB, button_enabled=True)
    if board.is_pre_run():
        return CardState(status_word, NONE)
    # StopRequested, or a status this plugin does not know: Stop, disabled.
    return CardState(status_word, STOP)


class RatingGate:
    """When the Status panel opens the rating prompt on its own: once per
    panel, on a transition into Done, Stopped or StopFailed.

    While a deployment pauses the run the prompt waits (F-1, AC-3.11), also
    for a panel opened during the pause. Once the pause ends it opens at that
    moment if the board still reads finished, and is dropped if the run
    continued; the usual rule then applies to the next status change.
    """

    def __init__(self) -> None:
        self._last_status: Optional[str] = None
        self._owed = False
        self._shown = False

    def update(self, board_status: str, paused: bool) -> bool:
        """Record one board read; True when the prompt opens now."""
        previous, self._last_status = self._last_status, board_status
        if self._shown:
            return False
        if paused:
            self._owed = True
            return False
        if self._owed:
            self._owed = False
            prompt = board_status in RATING_STATES
        else:
            prompt = (
                board_status in RATING_STATES
                and previous is not None
                and previous != board_status
            )
        self._shown = prompt
        return prompt
