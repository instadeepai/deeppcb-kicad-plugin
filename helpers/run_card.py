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
from typing import Any, NamedTuple, Optional

# The shared button's action. The panel labels the button from it and
# dispatches the click on it, so the label and the click cannot disagree
# (challenge I-5). NONE hides the button.
STOP = "STOP"
NEW_JOB = "NEW_JOB"
NONE = "NONE"

# AC-3.11: the status word while a deployment pauses the run.
PAUSED_STATUS_WORD = "Paused"

# AC-3.9: the status word while the board is StopRequested.
STOPPING_STATUS_WORD = "Stopping…"

# AC-3.8: why Stop is off while the run starts. The disabled Stop's tooltip,
# and the card's line too: Windows shows no tooltip on a disabled button
# (R-18, checked with KiCad 9 and 10 on Windows 11).
STARTING_STOP_TEXT = (
    "You can stop the run once it starts. A run that never starts returns its "
    "whole budget."
)

# CardLine kinds, highest precedence first; helpers/formats.py card_line_text
# holds a sentence for each. Story 8 adds the EC-3 line on top, and story 7
# the convergence line below the Stop outcome.
PAUSED_LINE = "PAUSED"
STOP_LINE = "STOP"
STARTING_LINE = "STARTING"
RUN_LINE = "RUN"
LINE_KINDS = (PAUSED_LINE, STOP_LINE, STARTING_LINE, RUN_LINE)

# The helpers/routing_jobs.py Stop outcomes that show a line (AC-3.8,
# AC-3.13); this module cannot import routing_jobs, and
# OutcomeTextCoverageTest keeps the two in step. STOP_ACCEPTED,
# STOP_ALREADY_ENDED and STOP_RELOAD show none, so a newer one clears an
# earlier line.
STOP_LINE_OUTCOMES = (
    "STOP_NOT_STARTED_YET",
    "STOP_ABOUT_TO_END",
    "STOP_STILL_RUNNING",
    "STOP_REFUSED",
)
# routing_jobs.STOP_ACCEPTED: the server took the Stop, so Stop stays off
# until a read shows the board moved (review S-2, D-4).
STOP_ACCEPTED_OUTCOME = "STOP_ACCEPTED"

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
    needs (the pause deadline, the Stop's (outcome, message), the Starting
    sentence, or a RunProgress)."""

    kind: str
    value: Any


class LastStop(NamedTuple):
    """The panel's last Stop answer: a helpers/routing_jobs.py Stop outcome,
    the server's message, and the board status and newest workflow entry id
    the panel knew at the answer."""

    outcome: str
    message: str
    status: Optional[str]
    # The run the Stop was sent for (review S-1): a next run adds an entry.
    workflow_id: Optional[str]

    @staticmethod
    def from_answer(outcome: str, message: str, board: Any) -> "LastStop":
        """The answer as the panel stores it, against its last applied read;
        `board` None before any read."""
        if board is None:
            return LastStop(outcome, message, None, None)
        return LastStop(outcome, message, board.board_status, _run_id(board))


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


def _run_id(board: Any) -> Optional[str]:
    """The id of the board's newest workflow entry: a new run adds one."""
    newest = board.newest_workflow()
    return newest.id if newest is not None else None


def _same_run(board: Any, last_stop: LastStop) -> bool:
    return _run_id(board) == last_stop.workflow_id


def keep_last_stop(last_stop: Optional[LastStop], board: Any) -> Optional[LastStop]:
    """`last_stop` while `board` reads the run it was sent for still going
    (Running or ReceivingRevisions, the same newest workflow entry), else
    None.

    The panel runs it on every applied board read, so once the run stopped,
    ended or gave way to another an outcome line never comes back: "The run
    is about to end." stays off the next run on the same board, also when no
    read caught the gap between the 2 runs (review S-1). A run moving from
    Running to ReceivingRevisions keeps it (review D-2).
    """
    if last_stop is None or board is None:
        return last_stop
    return last_stop if board.is_running() and _same_run(board, last_stop) else None


def _stop_line(board: Any, last_stop: Optional[LastStop]) -> Optional[CardLine]:
    """The last Stop's outcome line, only on the run it was sent for and
    only when the outcome has a sentence (AC-3.8, AC-3.13). card_state asks
    only for a running card."""
    if (
        last_stop is None
        or last_stop.outcome not in STOP_LINE_OUTCOMES
        or not _same_run(board, last_stop)
    ):
        return None
    return CardLine(STOP_LINE, (last_stop.outcome, last_stop.message))


def _stop_taken(board: Any, last_stop: Optional[LastStop]) -> bool:
    """Whether the server took the Stop and the board still reads the status
    and run of the answer: the read after it has not landed yet (review S-2,
    D-4). A read that shows any move (StopRequested, ReceivingRevisions, a
    next run) ends it."""
    return (
        last_stop is not None
        and last_stop.outcome == STOP_ACCEPTED_OUTCOME
        and board.board_status == last_stop.status
        and _same_run(board, last_stop)
    )


def card_state(
    board: Any,
    now: datetime,
    unreadable: Optional[str] = None,
    stop_in_flight: bool = False,
    last_stop: Optional[LastStop] = None,
) -> CardState:
    """The card for the last board read; `board` None before any read.

    `unreadable` (story 8: the board can no longer be read) gives New Job
    whatever the last read said, also with no read at all. `stop_in_flight`
    keeps Stop disabled from the click until its answer (AC-3.13), and
    `last_stop` gives the outcome line of the last Stop's answer, and keeps
    Stop disabled after an accepted Stop until a read shows the board moved.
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
    if board.is_running():
        # A Stop is only sent on a running card, so its outcome line shows
        # only there: a Stopping or finished card never reads "Try Stop
        # again". Nor does a card whose next Stop is in flight, under its
        # disabled Stop (review C-1, D-1); the answer brings the new line.
        line = None if stop_in_flight else _stop_line(board, last_stop)
        progress = run_progress(board, now)
        if line is None and progress is not None:
            line = CardLine(RUN_LINE, progress)
        return CardState(
            status_word,
            STOP,
            button_enabled=not stop_in_flight and not _stop_taken(board, last_stop),
            budget_note=_budget(board.budget_workflow()) is not None,
            line=line,
        )
    if board.is_starting():
        # AC-3.8: the server refuses a Stop until the run starts. No credits
        # clause in the note: Stop cannot return anything yet.
        return CardState(
            status_word,
            STOP,
            line=CardLine(STARTING_LINE, STARTING_STOP_TEXT),
            tooltip=STARTING_STOP_TEXT,
        )
    if board.is_stopping():
        # AC-3.9: no time or credits line until the board leaves
        # StopRequested.
        return CardState(STOPPING_STATUS_WORD, STOP)
    if board.is_finished():
        # StopFailed included (AC-3.10, D-2).
        return CardState(status_word, NEW_JOB, button_enabled=True)
    if board.is_pre_run():
        return CardState(status_word, NONE)
    # A status this plugin does not know: Stop, disabled.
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
