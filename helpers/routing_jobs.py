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

"""Starting a routing job: send the confirm once, then wait for the run to
leave Starting (AC-2.2 to AC-2.11, D-10, F-6). Stopping a run: send the Stop
once and map its answer (AC-3.8, AC-3.13, F-6).

Standard library only, with no wx and no package-relative import, so the
tests load it by path and drive it with a fake client and a fake clock.
Boards and confirm and Stop answers arrive duck-typed (contracts.DeepPCBBoard,
contracts.BoardSubmitResponse, contracts.BoardStopResponse), and the panel
composes the modules. The board's own predicates (is_pre_run, is_starting,
is_running, is_finished, is_stopping) hold the status vocabulary (FR-7), so
this module keeps no copy of it.
"""

import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Optional

# Start outcomes. The run started (Running or ReceivingRevisions).
STARTED = "STARTED"
# The wait ended on a finished status (Failed, Stopped, StopFailed, Done...).
ENDED = "ENDED"
# The board turned Pending again: the run never started (AC-2.10).
NOT_STARTED = "NOT_STARTED"
# Still Starting after RUN_START_TIMEOUT_SECONDS (AC-2.10).
STILL_STARTING = "STILL_STARTING"
# 409 BoardCantBeConfirmed: a run already started (AC-2.8, EC-9).
ALREADY_STARTED = "ALREADY_STARTED"
# 400 InsufficientBalance (AC-2.2).
INSUFFICIENT_CREDITS = "INSUFFICIENT_CREDITS"
# 400 InvalidRunBudget: the board changed since the estimate (AC-2.5).
INVALID_BUDGET = "INVALID_BUDGET"
# 409 ConcurrencyConflict: the balance changed at the same moment (AC-2.6).
BALANCE_CHANGED = "BALANCE_CHANGED"
# 401 or 403: DeepPCB refused the API key, AC-1.8's sentence (review D-4).
KEY_REFUSED = "KEY_REFUSED"
# Any other refusal (AC-2.11).
REFUSED = "REFUSED"
# A lost confirm answer, and the board still Pending or unreadable (AC-2.9).
UNCONFIRMED = "UNCONFIRMED"

START_OUTCOMES = (
    STARTED,
    ENDED,
    NOT_STARTED,
    STILL_STARTING,
    ALREADY_STARTED,
    INSUFFICIENT_CREDITS,
    INVALID_BUDGET,
    BALANCE_CHANGED,
    KEY_REFUSED,
    REFUSED,
    UNCONFIRMED,
)

# A run is under way or was: the card follows it.
SUBMITTED_OUTCOMES = (STARTED, ENDED, STILL_STARTING, ALREADY_STARTED)
# The server took the confirm, or a run was already under way: the typed
# budget no longer applies, so the next Pending starts from the default.
ACCEPTED_OUTCOMES = SUBMITTED_OUTCOMES + (NOT_STARTED,)

INSUFFICIENT_BALANCE_CODE = "Board.Errors.InsufficientBalance"
INVALID_RUN_BUDGET_CODE = "Board.Errors.InvalidRunBudget"
CONCURRENCY_CONFLICT_CODE = "Common.Errors.ConcurrencyConflict"
BOARD_CANT_BE_CONFIRMED_CODE = "Board.Errors.BoardCantBeConfirmed"

# The sentence anakin adds to an insufficient-balance message for an account
# whose welcome credits wait on the Terms (InstaDeep.Anakin/Boards/Contract/
# RunBudgetErrors.cs AcceptTermsForWelcomeCredits); melqart matches it too.
TERMS_SENTENCE = "accept the Terms of Service to receive your welcome credits"

# Stop outcomes. The server took the Stop: the board reads StopRequested next
# (AC-3.9).
STOP_ACCEPTED = "STOP_ACCEPTED"
# 409 BoardRunHasNotStarted: the run is still Starting (AC-3.8).
STOP_NOT_STARTED_YET = "STOP_NOT_STARTED_YET"
# 409 BoardIsAboutToFinishProcessing: within 10 s of the run's end (AC-3.8).
STOP_ABOUT_TO_END = "STOP_ABOUT_TO_END"
# 409 BoardWorkflowMustBeRunning: a double click, a run that just ended, or a
# Stop from Cooper; the panel reloads the board with no line (AC-3.13).
STOP_ALREADY_ENDED = "STOP_ALREADY_ENDED"
# A lost answer, and the read-back shows the run still going or fails
# (AC-3.13).
STOP_STILL_RUNNING = "STOP_STILL_RUNNING"
# A lost answer, and the read-back shows Starting or a status this plugin
# does not know: the panel reloads the board with no line, since the
# Starting card already says why Stop is off (AC-3.8).
STOP_RELOAD = "STOP_RELOAD"
# Any other refusal, with the server's message (eqx X-4: a board the key
# cannot see answers Common.Errors.NotAuthorized).
STOP_REFUSED = "STOP_REFUSED"

STOP_OUTCOMES = (
    STOP_ACCEPTED,
    STOP_NOT_STARTED_YET,
    STOP_ABOUT_TO_END,
    STOP_ALREADY_ENDED,
    STOP_STILL_RUNNING,
    STOP_RELOAD,
    STOP_REFUSED,
)

# The panel reads the board after these (AC-3.9, AC-3.13). STOP_STILL_RUNNING
# leaves Stop enabled with its line, and a refusal changed nothing.
STOP_RELOAD_OUTCOMES = (STOP_ACCEPTED, STOP_ALREADY_ENDED, STOP_RELOAD)

# The Stop's 409 codes, in anakin's guard order
# (InstaDeep.Anakin/Boards/Application/Commands/StopBoardProcessingCommand.cs).
_STOP_CONFLICTS = {
    "Board.Errors.BoardWorkflowMustBeRunning": STOP_ALREADY_ENDED,
    "Board.Errors.BoardRunHasNotStarted": STOP_NOT_STARTED_YET,
    "Board.Errors.BoardIsAboutToFinishProcessing": STOP_ABOUT_TO_END,
}

RUN_START_TIMEOUT_SECONDS = 300
# Each board read here (the start's reads and the Stop's read-back) gives up
# after this long, on the session that never replays: the shared one would
# hold a slow or 5xx read for about 2 minutes.
START_READ_TIMEOUT_SECONDS = 10
WAIT_READ_INTERVAL_SECONDS = 1

SUBMIT_PERCENT = 25
WAIT_START_PERCENT = 60
WAIT_END_PERCENT = 95
WAITING_TEXT = "Waiting for run to start…"
RUN_STARTED_TEXT = "Run started"


def submitting_text(job_type: str) -> str:
    """The first progress text: the panel opens its dialog with it, and
    start_routing_job sends it as its first update."""
    return f"Submitting your {job_type} job…"


@dataclass
class RoutingJobResult:
    outcome: str
    # The server's errorMessage only, "" when absent: never a code, a status
    # or a raw body (AC-2.11).
    message: str = ""
    # The last board status the start read, None when it read none.
    board_status: Optional[str] = None
    # The run's reserved credits; None for a free run or when unknown.
    credits_reserved: Optional[Decimal] = None
    # An insufficient-balance refusal's figures (AC-2.2, AC-2.4).
    credits_needed: Optional[Decimal] = None
    balance_in_credits: Optional[Decimal] = None
    # The refusal asks the account to accept the Terms first (AC-2.3).
    terms_pending: bool = False

    @property
    def submitted(self) -> bool:
        """Whether a run is under way or was, so the card follows it."""
        return self.outcome in SUBMITTED_OUTCOMES

    @property
    def accepted(self) -> bool:
        """Whether the server took the confirm, or a run was already under
        way (BudgetFieldState.on_run_attempt). Not for UNCONFIRMED or a
        refusal, where the user retries with the same budget."""
        return self.outcome in ACCEPTED_OUTCOMES


def is_uncertain(status: Optional[int]) -> bool:
    """Whether a confirm or Stop answer leaves the outcome unknown (AC-2.9,
    AC-3.13).

    408, 495, 500 and above, or no status: a timeout, a network or TLS
    failure (the synthetic answers http_helpers.make_request builds) or a
    server error. The request may have reached the server.
    """
    return status is None or status in (408, 495) or status >= 500


def classify_confirm(response: Any) -> str:
    """The outcome of a definitive confirm refusal (AC-2.2, AC-2.5, AC-2.6,
    AC-2.8, AC-2.11). A 401 or 403 refuses the key, whatever its code, as
    for the estimate read (AC-1.8)."""
    if response.status in (401, 403):
        return KEY_REFUSED
    code = response.error_code
    if response.status == 400 and code == INSUFFICIENT_BALANCE_CODE:
        return INSUFFICIENT_CREDITS
    if response.status == 400 and code == INVALID_RUN_BUDGET_CODE:
        return INVALID_BUDGET
    if response.status == 409 and code == CONCURRENCY_CONFLICT_CODE:
        return BALANCE_CHANGED
    if response.status == 409 and code == BOARD_CANT_BE_CONFIRMED_CODE:
        return ALREADY_STARTED
    return REFUSED


def start_outcome(board: Any) -> Optional[str]:
    """None while the board is Starting; STARTED for Running or
    ReceivingRevisions; NOT_STARTED for Pending; ENDED for anything else."""
    if board.is_starting():
        return None
    if board.is_running():
        return STARTED
    if board.is_pre_run():
        return NOT_STARTED
    return ENDED


def _positive(amount: Optional[Decimal]) -> Optional[Decimal]:
    """`amount` when above 0, else None: a free run reserves nothing."""
    return amount if amount is not None and amount > 0 else None


def _reserved_credits(board: Any) -> Optional[Decimal]:
    """The newest entry's reserved credits; None for a free run (0)."""
    entry = board.workflow
    return _positive(entry.credits_reserved if entry is not None else None)


def _read_board(client: Any, board_id: str) -> Any:
    """The board, or None when the read failed."""
    response = client.check_board_status(
        board_id, timeout=START_READ_TIMEOUT_SECONDS, retry=False
    )
    return response.board if response.success else None


def _wait_percent(elapsed: float) -> int:
    share = min(max(elapsed, 0), RUN_START_TIMEOUT_SECONDS) / RUN_START_TIMEOUT_SECONDS
    return WAIT_START_PERCENT + int((WAIT_END_PERCENT - WAIT_START_PERCENT) * share)


def start_routing_job(
    client: Any,
    board_id: str,
    credits: Optional[int],
    job_type: str,
    on_progress: Optional[Callable[[int, str], None]] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> RoutingJobResult:
    """Confirm the run with `credits` (None for a free run), then wait for
    it to leave Starting.

    The confirm goes out once, never again (F-6). A definitive refusal maps
    through classify_confirm and reads no board. An uncertain answer reads
    the board once: a failed read or Pending gives UNCONFIRMED, Starting
    enters the wait, a running or finished status gives its outcome. An
    accepted confirm shows the wait text at once and enters the wait: a read
    every second, on_progress after each, until the first status other than
    Starting, or STILL_STARTING at RUN_START_TIMEOUT_SECONDS on `clock`.
    on_progress(100, ...) goes out only once the run started, since the
    panel's dialog hides at 100.
    """

    def progress(percent: int, message: str) -> None:
        if on_progress:
            on_progress(percent, message)

    progress(SUBMIT_PERCENT, submitting_text(job_type))
    confirm = client.submit_board(board_id, credits, job_type)
    if confirm.success:
        progress(WAIT_START_PERCENT, WAITING_TEXT)
        result = _wait_for_start(
            client, board_id, None, confirm.credits_reserved, progress, sleep, clock
        )
    elif is_uncertain(confirm.status):
        result = _read_back(client, board_id, progress, sleep, clock)
    else:
        message = confirm.message or ""
        return RoutingJobResult(
            outcome=classify_confirm(confirm),
            message=message,
            credits_needed=confirm.credits_needed,
            balance_in_credits=confirm.balance_in_credits,
            terms_pending=TERMS_SENTENCE in message,
        )
    if result.outcome == STARTED:
        progress(100, RUN_STARTED_TEXT)
    return result


def _read_back(
    client: Any,
    board_id: str,
    progress: Callable[[int, str], None],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> RoutingJobResult:
    """The one board read after a lost confirm answer (AC-2.9)."""
    board = _read_board(client, board_id)
    progress(WAIT_START_PERCENT, WAITING_TEXT)
    if board is None or board.is_pre_run():
        return RoutingJobResult(
            outcome=UNCONFIRMED,
            board_status=board.board_status if board is not None else None,
        )
    return _wait_for_start(client, board_id, board, None, progress, sleep, clock)


def _wait_for_start(
    client: Any,
    board_id: str,
    board: Any,
    reserved: Optional[Decimal],
    progress: Callable[[int, str], None],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> RoutingJobResult:
    """Read every second until the board leaves Starting (AC-2.10).

    `board` is a read already made (the read-back), weighed before the first
    new read. A failed read counts as still Starting. Reserved credits come
    from the confirm, else from the newest entry on the first Starting read.
    """
    started_at = clock()
    reserved = _positive(reserved)
    reserved_known = reserved is not None
    # The last status a read gave; None while every read failed.
    last_status = None
    while True:
        if board is None:
            board = _read_board(client, board_id)
            progress(_wait_percent(clock() - started_at), WAITING_TEXT)
        if board is not None:
            last_status = board.board_status
            if not reserved_known and board.is_starting():
                reserved = _reserved_credits(board)
                reserved_known = True
            outcome = start_outcome(board)
            if outcome is not None:
                return RoutingJobResult(
                    outcome=outcome,
                    board_status=board.board_status,
                    credits_reserved=reserved,
                )
        if clock() - started_at >= RUN_START_TIMEOUT_SECONDS:
            return RoutingJobResult(
                outcome=STILL_STARTING,
                board_status=last_status,
                credits_reserved=reserved,
            )
        sleep(WAIT_READ_INTERVAL_SECONDS)
        board = None


@dataclass(frozen=True)
class StopResult:
    outcome: str
    # The server's errorMessage for STOP_REFUSED, "" when absent or for any
    # other outcome: never a code, a status or a raw body (AC-3.13).
    message: str = ""

    @property
    def reloads(self) -> bool:
        """Whether the panel reads the board after this answer."""
        return self.outcome in STOP_RELOAD_OUTCOMES


def stop_run(client: Any, board_id: str) -> StopResult:
    """Send the Stop once and map its answer (AC-3.8, AC-3.13, F-6).

    A 2xx is STOP_ACCEPTED; the 3 409 codes map through _STOP_CONFLICTS. A
    lost answer (is_uncertain) reads the board once, never a second Stop:
    StopRequested, a finished status or Pending (the run is over) count as
    stopped; Running, ReceivingRevisions or a failed read give
    STOP_STILL_RUNNING; any other status, Starting included, STOP_RELOAD.
    Any other answer is STOP_REFUSED with the server's message.
    """
    answer = client.stop_board(board_id)
    if answer.success:
        return StopResult(STOP_ACCEPTED)
    if is_uncertain(answer.status):
        return StopResult(_stop_read_back(_read_board(client, board_id)))
    if answer.status == 409 and answer.error_code in _STOP_CONFLICTS:
        return StopResult(_STOP_CONFLICTS[answer.error_code])
    return StopResult(STOP_REFUSED, answer.message or "")


def _stop_read_back(board: Any) -> str:
    """The outcome of a lost Stop answer from the one board read after it;
    `board` None when the read failed."""
    if board is None or board.is_running():
        return STOP_STILL_RUNNING
    if board.is_stopping() or board.is_finished() or board.is_pre_run():
        return STOP_ACCEPTED
    return STOP_RELOAD
