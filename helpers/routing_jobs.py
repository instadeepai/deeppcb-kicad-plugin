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

"""Starting a routing job: submit the budget, wait for the run.

No wx here, so this can move off the UI thread without touching the sequence.
"""

from dataclasses import dataclass
from typing import Callable, Optional

from .client import DeepPCBClient

# Everything except STARTED and NOT_RUNNING_YET means nothing was submitted.
# Unreached until story 4 maps the server's balance refusal to it.
INSUFFICIENT_CREDITS = "insufficient_credits"
SUBMIT_FAILED = "submit_failed"
NOT_RUNNING_YET = "not_running_yet"
STARTED = "started"

RUN_START_TIMEOUT_SECONDS = 300


def submitting_text(job_type: str) -> str:
    """The first progress text: the panel opens its dialog with it, and
    start_routing_job sends it as its first update."""
    return f"Submitting your {job_type} job…"


@dataclass
class RoutingJobResult:
    outcome: str
    message: str = ""
    status: Optional[int] = None

    @property
    def submitted(self) -> bool:
        """Whether the job reached the server. A run that has not turned Running
        yet is still submitted, and still billable."""
        return self.outcome in (STARTED, NOT_RUNNING_YET)


def start_routing_job(
    client: DeepPCBClient,
    board_id: str,
    credits: Optional[int],
    job_type: str,
    on_progress: Optional[Callable[[int, str], None]] = None,
) -> RoutingJobResult:
    """Submit the budget in whole credits (None for a free run), then wait for
    the run to start. The server checks the balance; no minutes pre-check
    runs here. on_progress(percent, message) is for a progress indicator."""
    from ..utils import poll_board_status

    def progress(percent: int, message: str) -> None:
        if on_progress:
            on_progress(percent, message)

    progress(25, submitting_text(job_type))
    submit_response = client.submit_board(board_id, credits, job_type)
    if not submit_response.success:
        return RoutingJobResult(
            outcome=SUBMIT_FAILED,
            message=submit_response.error or "",
            status=submit_response.status,
        )

    progress(60, "Waiting for run to start…")
    polling = poll_board_status(client, board_id, "Running", RUN_START_TIMEOUT_SECONDS)
    progress(100, "Run started")
    if not polling["success"]:
        return RoutingJobResult(
            outcome=NOT_RUNNING_YET,
            message=polling["message"],
            status=polling.get("status"),
        )
    return RoutingJobResult(outcome=STARTED)
