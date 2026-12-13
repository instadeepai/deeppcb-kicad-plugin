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
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Optional, List
from dataclasses import dataclass, field


@dataclass
class CreateBoardRequest:
    board_name: str
    job_type: str
    kicad_board_file_path: str
    kicad_project_file_path: Optional[str] = None
    kicad_schematics_file_paths: List[str] = field(default_factory=list)
    routing_type: str = "CurrentUnprotectedWiring"
    batch: int = 1
    board_input_type: str = "Kicad"
    request_id: Optional[str] = None


def parse_json(text: str) -> Any:
    """Parse a server body; every JSON number with a fraction becomes a Decimal.

    Credits stay exact from the wire to the screen: a float holds 4.35 as
    4.3499999..., which a balance floored to the cent shows as 4.34.
    """
    return json.loads(text, parse_float=Decimal)


def to_credits(value: Any) -> Optional[Decimal]:
    """A credit amount as a Decimal, or None if absent or not a number.

    A float goes through its shortest repr, so 0.29 gives Decimal("0.29"),
    never the binary expansion Decimal(0.29) would give.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        value = repr(value)
    try:
        amount = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return None
    return amount if amount.is_finite() else None


# .NET writes 0 to 7 fraction digits, and datetime.fromisoformat before
# Python 3.11 accepts only 3 or 6, so the fraction is normalised here. Any
# number of digits parses (FR-6); past the sixth they are cut.
_SERVER_TIME = re.compile(
    r"(?P<base>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})"
    r"(?:\.(?P<fraction>\d+))?"
    r"(?P<zone>Z|[+-]\d{2}:\d{2})?"
)


def parse_server_time(text: Optional[str]) -> Optional[datetime]:
    """A server timestamp as an aware UTC datetime, or None if absent or bad.

    Accepts "Z", any number of fraction digits (cut or padded to 6) and an
    offset; a timestamp with no zone is UTC.
    """
    if not isinstance(text, str):
        return None
    match = _SERVER_TIME.fullmatch(text.strip())
    if not match:
        return None
    fraction = (match.group("fraction") or "")[:6].ljust(6, "0")
    zone = match.group("zone") or "+00:00"
    if zone == "Z":
        zone = "+00:00"
    try:
        parsed = datetime.fromisoformat(f"{match.group('base')}.{fraction}{zone}")
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        # Out-of-range fields ("2026-13-40..."), or an offset that moves
        # year 1 or 9999 past the calendar.
        return None


@dataclass
class Revision:
    revision_number: int
    created_on: Optional[datetime] = None

    @staticmethod
    def from_dict(data: dict) -> "Revision":
        # The revision carries no timestamp of its own; the one that moves
        # when a draft is regenerated lives on its result.
        result = data.get("result") or {}
        return Revision(
            revision_number=data.get("revisionNumber", 0),
            created_on=parse_server_time(result.get("createdOn")),
        )

    def is_new_since(self, handled: Optional["Revision"]) -> bool:
        """Whether this is content `handled` does not already cover.

        A higher number is new. The same number can be new too: a draft is
        regenerated in place, keeping its number and its id, and only the
        timestamp moves. The number stays authoritative, so a missing or
        out-of-order timestamp can never reorder revisions.
        """
        if handled is None:
            return True
        if self.revision_number != handled.revision_number:
            return self.revision_number > handled.revision_number
        if self.created_on and handled.created_on:
            return self.created_on > handled.created_on
        return False


@dataclass
class Workflow:
    """One entry of the board's workflows: a run, or the part of a run a
    deployment continued."""

    job_type: str
    # Both None until the server reports the run's start (AC-3.4).
    started_on: Optional[datetime] = None
    # When the run's time runs out: its start plus the seconds its budget buys.
    ends_on: Optional[datetime] = None
    revisions: List[Revision] = field(default_factory=list)
    # The credits the run reserved from the balance when it started: its
    # budget. 0 for a run that reserved nothing (free, admin) and for a
    # continuation, whose head holds the budget; None when the entry carries
    # no number.
    credits_reserved: Optional[Decimal] = None
    id: Optional[str] = None
    # On the entry a deployment adds when it continues a run, the id of the
    # entry it continues; None on every other entry.
    continues_workflow_id: Optional[str] = None

    @staticmethod
    def from_dict(data: dict) -> "Workflow":
        return Workflow(
            job_type=data.get("jobType", ""),
            started_on=parse_server_time(data.get("startedOn")),
            ends_on=parse_server_time(data.get("endsOn")),
            revisions=[Revision.from_dict(r) for r in data.get("revisions", [])],
            credits_reserved=to_credits(data.get("creditsReserved")),
            id=data.get("id"),
            continues_workflow_id=data.get("continuesWorkflowId"),
        )


@dataclass
class BoardEstimate:
    """The board read's Routing estimate: the run's minimum and recommended credits."""

    minimum_credits: Decimal
    recommended_board_credits: Decimal

    @staticmethod
    def from_dict(data: Any) -> Optional["BoardEstimate"]:
        """None for a null estimate (the board check has not ended) or a partial one."""
        if not isinstance(data, dict):
            return None
        minimum = to_credits(data.get("minimumCredits"))
        recommended = to_credits(data.get("recommendedBoardCredits"))
        if minimum is None or recommended is None:
            return None
        return BoardEstimate(
            minimum_credits=minimum, recommended_board_credits=recommended
        )


@dataclass
class RoutingEligibility:
    """Whether DeepPCB can route the board, and its reason when it cannot (AC-1.13)."""

    is_valid: bool = True
    # The server's refusal sentence; None while the board can route.
    reason: Optional[str] = None

    @staticmethod
    def from_dict(data: Any) -> "RoutingEligibility":
        """Only `isValid: false` reads invalid; a missing object reads valid,
        as a board read from before the server sent one."""
        if not isinstance(data, dict) or data.get("isValid") is not False:
            return RoutingEligibility()
        reason = data.get("reason")
        return RoutingEligibility(
            is_valid=False, reason=reason if isinstance(reason, str) else None
        )


# Board status vocabulary, shared by the sync policy and the board predicates
# below, which the panel and routing_jobs read. The server never sends
# "Created" (FR-7).
PRE_RUN_STATES = ("Pending",)
STARTING_STATES = ("Starting",)
RUNNING_STATES = ("Running", "ReceivingRevisions")
# Auto-render and the fast poll (helpers/solution_sync.py) key on these.
ACTIVE_STATES = RUNNING_STATES + STARTING_STATES
# StopFailed behaves like Stopped: New Job, no Stop (FR-7, AC-3.10).
TERMINAL_STATES = ("Stopped", "StopFailed", "Failed", "Done")
# A Stop the server took, until the run ends (AC-3.9).
STOPPING_STATES = ("StopRequested",)
# poll_interval_seconds (helpers/solution_sync.py) polls at the active rate on
# these (AC-3.9). Auto-render stays on ACTIVE_STATES, and Stop on the board
# predicates, so a stopping run enables neither.
FAST_POLL_STATES = ACTIVE_STATES + STOPPING_STATES


@dataclass
class DeepPCBBoard:
    board_status: str
    board_pid: str
    requires_credits: bool
    # Both None until the board check ends, and on a board with no airwires
    # (FR-1, DEV-28).
    estimate: Optional[BoardEstimate]
    cap_credits: Optional[Decimal]
    workflow: Optional[Workflow]
    workflows: List[Workflow]
    raw: dict
    routing_eligibility: RoutingEligibility = field(default_factory=RoutingEligibility)
    # Set while a deployment paused the run, until the server continues it or
    # gives its credits back; the server's clock turns it null at that
    # deadline (AC-3.11). A paused run reads Stopped.
    awaits_system_resume_until: Optional[datetime] = None
    # The board's airwires, routed or not; None when the read has no number.
    total_air_wires: Optional[int] = None

    @staticmethod
    def from_dict(data: dict) -> "DeepPCBBoard":
        workflow_data = data.get("workflow")
        return DeepPCBBoard(
            board_status=data.get("boardStatus", "Unknown"),
            board_pid=data.get("boardPId", ""),
            requires_credits=data.get("requiresCredits", False),
            estimate=BoardEstimate.from_dict(data.get("estimate")),
            cap_credits=to_credits(data.get("capCredits")),
            workflow=Workflow.from_dict(workflow_data) if workflow_data else None,
            workflows=[Workflow.from_dict(w) for w in data.get("workflows", [])],
            raw=data,
            routing_eligibility=RoutingEligibility.from_dict(
                data.get("routingEligibility")
            ),
            awaits_system_resume_until=parse_server_time(
                data.get("awaitsSystemResumeUntil")
            ),
            total_air_wires=data.get("totalAirWires"),
        )

    def newest_workflow(self) -> Optional[Workflow]:
        """The newest entry: the last one, as the server orders them by
        creation."""
        return self.workflows[-1] if self.workflows else None

    def budget_workflow(self) -> Optional[Workflow]:
        """The entry that holds the newest run's budget: the head of its
        continuesWorkflowId chain (F-2).

        Never workflows[0]: a board can hold earlier runs, and a continuation
        reserves 0. None when the board has no entry, or the chain names an
        entry the board does not hold or loops.
        """
        entry = self.newest_workflow()
        by_id = {w.id: w for w in self.workflows if w.id is not None}
        # Each step moves to another entry, so a chain longer than the list
        # loops.
        for _ in range(len(self.workflows)):
            if entry is None or entry.continues_workflow_id is None:
                return entry
            entry = by_id.get(entry.continues_workflow_id)
        return None

    def is_pre_run(self) -> bool:
        return self.board_status in PRE_RUN_STATES

    def is_starting(self) -> bool:
        return self.board_status in STARTING_STATES

    def is_running(self) -> bool:
        return self.board_status in RUNNING_STATES

    def is_finished(self) -> bool:
        return self.board_status in TERMINAL_STATES

    def is_stopping(self) -> bool:
        return self.board_status in STOPPING_STATES

    def get_latest_revision(self) -> Optional[Revision]:
        if self.workflows and self.workflows[-1].revisions:
            return self.workflows[-1].revisions[-1]
        return None

    def get_revision(self, revision_number: int) -> Optional[Revision]:
        for workflow in self.workflows:
            for revision in workflow.revisions:
                if revision.revision_number == revision_number:
                    return revision
        return None

    def get_latest_revision_number(self) -> Optional[int]:
        latest = self.get_latest_revision()
        return latest.revision_number if latest else None

    def get_all_revision_numbers(self) -> List[int]:
        numbers = []
        for workflow in self.workflows:
            for revision in workflow.revisions:
                numbers.append(revision.revision_number)
        return numbers


@dataclass
class BoardStatusResponse:
    status: int
    success: bool
    board: Optional[DeepPCBBoard] = None
    error: Optional[str] = None
    raw_response: str = ""
    # The body's errorCode on a non-2xx answer, e.g. "Board.Errors.BoardNotFound".
    error_code: Optional[str] = None


@dataclass
class RunEstimate:
    """The run estimate's balance, and whether the run is free (an admin run)."""

    is_free: bool
    balance_in_credits: Optional[Decimal]
    # The run estimate's own numbers, read only for a board with no airwires
    # (DEV-28). The server sends the first two null for a free board's first
    # run and a starter board.
    minimum_credits: Optional[Decimal] = None
    recommended_board_credits: Optional[Decimal] = None
    cap_credits: Optional[Decimal] = None

    @staticmethod
    def from_dict(data: Any) -> Optional["RunEstimate"]:
        """None when `isFree` is missing, or a paid estimate has no balance.

        FR-1 counts either as an estimate failure.
        """
        if not isinstance(data, dict) or not isinstance(data.get("isFree"), bool):
            return None
        balance = to_credits(data.get("balanceInCredits"))
        if not data["isFree"] and balance is None:
            return None
        return RunEstimate(
            is_free=data["isFree"],
            balance_in_credits=balance,
            minimum_credits=to_credits(data.get("minimumCredits")),
            recommended_board_credits=to_credits(data.get("recommendedBoardCredits")),
            cap_credits=to_credits(data.get("capCredits")),
        )


@dataclass
class RunEstimateResponse:
    status: int
    success: bool
    estimate: Optional[RunEstimate] = None
    error: Optional[str] = None
    # The body's errorCode on a non-2xx answer, e.g. "Board.Errors.BoardNotFound".
    error_code: Optional[str] = None

    @staticmethod
    def from_result(result: dict) -> "RunEstimateResponse":
        """Build the response from a `make_request` result. Never raises: a
        200 body that is not a usable estimate is a failure."""
        status = result.get("status", 0)
        if not result.get("success"):
            return RunEstimateResponse(
                status=status,
                success=False,
                error=result.get("response") or "",
                error_code=result.get("error_code"),
            )
        try:
            estimate = RunEstimate.from_dict(parse_json(result.get("response") or ""))
        except (ValueError, TypeError, ArithmeticError):
            # ValueError covers JSONDecodeError; ArithmeticError a number
            # Decimal cannot hold.
            estimate = None
        if estimate is None:
            return RunEstimateResponse(
                status=status, success=False, error="Malformed run estimate"
            )
        return RunEstimateResponse(status=status, success=True, estimate=estimate)


@dataclass
class ConfirmRunRequest:
    """The confirm body: the job type and the budget in whole credits.

    No time in minutes and no batch timeout (FR-2, FR-7). `credits` is None
    for a free run, which sends no budget.
    """

    job_type: str
    credits: Optional[int]

    def to_json(self) -> dict:
        body = {"jobType": self.job_type}
        if self.credits is not None:
            # requests cannot serialise a Decimal.
            body["credits"] = int(self.credits)
        return body


@dataclass
class BoardDownloadResponse:
    status: int
    success: bool
    content: str = ""
    error: Optional[str] = None


@dataclass
class BoardCreateResponse:
    status: int
    success: bool
    board_id: str = ""
    error: Optional[str] = None


@dataclass
class BoardSubmitResponse:
    """The confirm's answer (PATCH /boards/{id}/confirm)."""

    status: int
    success: bool
    error: Optional[str] = None
    # The body's errorCode on a non-2xx answer, e.g. "Board.Errors.InsufficientBalance".
    error_code: Optional[str] = None
    # The server's errorMessage, "" when absent: never a code or a raw body.
    message: str = ""
    # An insufficient-balance refusal's figures, beside errorCode in its body.
    credits_needed: Optional[Decimal] = None
    balance_in_credits: Optional[Decimal] = None
    # The 200 body's run.creditsReserved; None for a free run (run is null).
    credits_reserved: Optional[Decimal] = None

    @staticmethod
    def from_result(result: dict) -> "BoardSubmitResponse":
        """Build the response from a `make_request` result. Never raises.

        A 200 whose body is not the expected JSON still means the server took
        the confirm: it stays a success with no reserved credits, and the
        start reads them from the board.
        """
        status = result.get("status", 0)
        if not result.get("success"):
            body = result.get("error_body")
            if not isinstance(body, dict):
                body = {}
            message = result.get("error_message")
            return BoardSubmitResponse(
                status=status,
                success=False,
                error=result.get("response") or "",
                error_code=result.get("error_code"),
                message=message if isinstance(message, str) else "",
                credits_needed=to_credits(body.get("creditsNeeded")),
                balance_in_credits=to_credits(body.get("balanceInCredits")),
            )
        try:
            body = parse_json(result.get("response") or "")
        except (ValueError, TypeError, ArithmeticError):
            # ValueError covers JSONDecodeError; ArithmeticError a number
            # Decimal cannot hold.
            body = None
        run = body.get("run") if isinstance(body, dict) else None
        reserved = (
            to_credits(run.get("creditsReserved")) if isinstance(run, dict) else None
        )
        return BoardSubmitResponse(
            status=status, success=True, credits_reserved=reserved
        )


@dataclass
class BoardStopResponse:
    """The Stop's answer (PATCH /boards/{id}/stop): 202 with no body, or a
    refusal (AC-3.8, AC-3.13)."""

    status: int
    success: bool
    # The server's errorMessage, "" when absent: never a code or a raw body.
    message: str = ""
    error: Optional[str] = None
    # The body's errorCode on a non-2xx answer, e.g.
    # "Board.Errors.BoardWorkflowMustBeRunning".
    error_code: Optional[str] = None

    @staticmethod
    def from_result(result: dict) -> "BoardStopResponse":
        """Build the response from a `make_request` result. Never raises,
        also for the synthetic 408, 495 and 503 answers, which carry no
        error fields (challenge I-6)."""
        status = result.get("status", 0)
        if result.get("success"):
            return BoardStopResponse(status=status, success=True)
        message = result.get("error_message")
        # A code that is not text (a JSON object, list or number) maps as a
        # refusal with its message; stop_run looks the code up in a dict
        # (review C-2).
        code = result.get("error_code")
        return BoardStopResponse(
            status=status,
            success=False,
            message=message if isinstance(message, str) else "",
            error=result.get("response") or "",
            error_code=code if isinstance(code, str) else None,
        )


@dataclass
class BoardResumeResponse:
    status: int
    success: bool
    message: str = ""
    error: Optional[str] = None


@dataclass
class BoardRatingResponse:
    status: int
    success: bool
    error: Optional[str] = None


@dataclass
class CreditBalanceResponse:
    status: int
    success: bool
    balance: Optional[float] = None
    error: Optional[str] = None
