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

from typing import Optional

from . import http_helpers
from .contracts import (
    parse_json,
    CreateBoardRequest,
    DeepPCBBoard,
    BoardStatusResponse,
    BoardDownloadResponse,
    BoardCreateResponse,
    BoardSubmitResponse,
    BoardStopResponse,
    BoardResumeResponse,
    BoardRatingResponse,
    ConfirmRunRequest,
    CreditBalanceResponse,
    RunEstimateResponse,
)


class DeepPCBClient:
    def __init__(self, base_url: str, api_key: str):
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def api_key(self) -> str:
        return self._api_key

    def download_board(
        self, board_id: str, type: str, revision_number: int
    ) -> BoardDownloadResponse:
        result = http_helpers.download_board(
            board_id=board_id,
            type=type,
            swagger_url=self._base_url,
            revision_number=revision_number,
            api_key=self._api_key,
        )
        return BoardDownloadResponse(
            status=result["status"],
            success=result.get("success", False),
            content=result["response"] if result.get("success") else "",
            error=result.get("error")
            or (result["response"] if not result.get("success") else None),
        )

    def check_board_status(
        self, board_id: str, timeout: Optional[int] = None, retry: bool = True
    ) -> BoardStatusResponse:
        """Read the board. Never raises: a malformed body is a failed read.

        timeout None keeps the default. retry=False reads on the session that
        never replays, so a read inside a timed wait gives up on time.
        """
        result = http_helpers.check_board_status(
            board_id=board_id,
            swagger_url=self._base_url,
            api_key=self._api_key,
            session=None if retry else http_helpers.get_no_retry_session(),
            timeout=timeout,
        )

        board = None
        error = None

        if result.get("success"):
            try:
                data = parse_json(result["response"])
                board = DeepPCBBoard.from_dict(data)
            except (
                ValueError,  # bad JSON (JSONDecodeError) or a bad number
                TypeError,
                AttributeError,  # a 200 body that is not a JSON object
                ArithmeticError,  # a number Decimal cannot hold
                KeyError,
            ) as e:
                # Raised past here, it would end SolutionSync.tick in its
                # catch-all and the tick would drop with no trace.
                error = f"Failed to parse board data: {str(e)}"
        else:
            error = result.get("error") or result["response"]

        return BoardStatusResponse(
            status=result["status"],
            success=result.get("success", False) and board is not None,
            board=board,
            error=error,
            raw_response=result["response"],
            error_code=result.get("error_code"),
        )

    def get_run_estimate(
        self, board_id: str, job_type: str = "Routing"
    ) -> RunEstimateResponse:
        """The run estimate for `job_type`. Never raises: the parsing lives in
        RunEstimateResponse.from_result."""
        result = http_helpers.get_run_estimate(
            board_id=board_id,
            job_type=job_type,
            swagger_url=self._base_url,
            api_key=self._api_key,
        )
        return RunEstimateResponse.from_result(result)

    def submit_board(
        self, board_id: str, credits: Optional[int], job_type: str
    ) -> BoardSubmitResponse:
        """Confirm a run with a budget in whole credits, or none for a free run."""
        result = http_helpers.submit_board(
            board_id=board_id,
            body=ConfirmRunRequest(job_type=job_type, credits=credits).to_json(),
            swagger_url=self._base_url,
            api_key=self._api_key,
        )
        return BoardSubmitResponse(
            status=result["status"],
            success=result.get("success", False),
            error=result.get("error")
            or (result["response"] if not result.get("success") else None),
        )

    def create_board(self, request: CreateBoardRequest) -> BoardCreateResponse:
        result = http_helpers.create_board(
            swagger_url=self._base_url,
            api_key=self._api_key,
            board_name=request.board_name,
            kicad_board_file_path=request.kicad_board_file_path,
            kicad_project_file_path=request.kicad_project_file_path,
            kicad_schematics_file_paths=request.kicad_schematics_file_paths,
            routing_type=request.routing_type,
            batch=request.batch,
            board_input_type=request.board_input_type,
            request_id=request.request_id,
        )

        board_id = ""
        if result.get("success"):
            board_id = result["response"].strip().strip('"')

        return BoardCreateResponse(
            status=result["status"],
            success=result.get("success", False) and bool(board_id),
            board_id=board_id,
            error=result.get("error")
            or (result["response"] if not result.get("success") else None),
        )

    def stop_board(self, board_id: str) -> BoardStopResponse:
        result = http_helpers.stop_board(
            board_id=board_id, swagger_url=self._base_url, api_key=self._api_key
        )
        return BoardStopResponse(
            status=result["status"],
            success=result.get("success", False),
            message=result["response"] if result.get("success") else "",
            error=result.get("error")
            or (result["response"] if not result.get("success") else None),
        )

    def resume_board(
        self, board_id: str, timeout: int, job_type: str
    ) -> BoardResumeResponse:
        result = http_helpers.resume_board(
            board_id=board_id,
            timeout=timeout,
            swagger_url=self._base_url,
            api_key=self._api_key,
            job_type=job_type,
        )
        return BoardResumeResponse(
            status=result["status"],
            success=result.get("success", False),
            message=result["response"] if result.get("success") else "",
            error=result.get("error")
            or (result["response"] if not result.get("success") else None),
        )

    def rate_board(
        self,
        board_id: str,
        speed_rating: int,
        drc_rating: int,
        solution_rating: int,
        feedback: str,
    ) -> BoardRatingResponse:
        result = http_helpers.save_board_rating(
            board_id=board_id,
            swagger_url=self._base_url,
            api_key=self._api_key,
            speed_rating=speed_rating,
            drc_rating=drc_rating,
            solution_rating=solution_rating,
            feedback=feedback,
        )
        return BoardRatingResponse(
            status=result["status"],
            success=result.get("success", False),
            error=result.get("error")
            or (result["response"] if not result.get("success") else None),
        )

    def get_credit_balance(self) -> CreditBalanceResponse:
        result = http_helpers.get_credit_balance(
            swagger_url=self._base_url, api_key=self._api_key
        )
        return CreditBalanceResponse(
            status=result["status"],
            success=result.get("success", False) and result["balance"] is not None,
            balance=result["balance"],
            error=result.get("error")
            or (result["response"] if not result.get("success") else None),
        )
