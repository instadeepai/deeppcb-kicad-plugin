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

"""
Board Status Panel

This panel monitors the board status without blocking the main KiCad view.
It integrates directly into KiCad's interface as a dockable panel.
"""

import threading
import traceback
from datetime import datetime, timezone

import wx
import wx.adv
import os
from typing import Optional

from ..config import BOARDS_URL, APP_VERSION, CREDITS_URL
from ..custom_widgets import RoundedPanel
from ..utils import load_and_render_board
from ..helpers import DeepPCBClient, DeepPCBBoard
from ..helpers import formats, routing_jobs, run_budget, run_card
from ..helpers.board_read_gate import BoardReadGate, PanelRead
from ..helpers.contracts import (
    BoardStatusResponse,
    Revision,
    RunEstimateResponse,
)
from ..helpers.solution_sync import ACTIVE_POLL_INTERVAL_SECONDS, SolutionSync
from ..dialogs.api_key_dialog import ApiKeyDialog, load_api_key_from_config
from ..dialogs.not_enough_credits_dialog import (
    ID_LOWER_BUDGET,
    NotEnoughCreditsDialog,
)
from ..dialogs.rating_dialog import BoardRatingDialog
from .dockable_panel import KiCadDockablePanel, get_icon_path, is_dark_theme

# Budget block text wraps here, so every state fits a 380 px wide pane.
BUDGET_TEXT_WRAP = 340

# The card's line wraps here: the card sits 10 px inside the pane and its
# rows 10 px inside the card, so 320 px fits a 380 px wide pane.
CARD_TEXT_WRAP = 320

# The shared button's label for each run_card action; NONE hides the button.
CARD_BUTTON_LABELS = {run_card.STOP: "Stop", run_card.NEW_JOB: "New Job"}

# An owed estimate read waits this long after the result it was owed behind
# applies, so Start Routing stays clickable between reads (DEV-12).
OWED_ESTIMATE_DELAY_MS = ACTIVE_POLL_INTERVAL_SECONDS * 1000

# v1.3.0's progress dialog title, also the caption of the start outcomes
# that are not refusals (DEV-22).
START_DIALOG_TITLE = "Starting Routing"

# Caption and icon of each start outcome that shows a message box (DEV-22).
# STARTED, ENDED and ALREADY_STARTED show none (AC-2.8, AC-2.10), and
# INSUFFICIENT_CREDITS shows NotEnoughCreditsDialog (AC-2.2).
START_OUTCOME_DIALOGS = {
    routing_jobs.NOT_STARTED: (formats.START_REFUSED_TITLE, wx.ICON_WARNING),
    routing_jobs.INVALID_BUDGET: (formats.START_REFUSED_TITLE, wx.ICON_WARNING),
    routing_jobs.BALANCE_CHANGED: (formats.START_REFUSED_TITLE, wx.ICON_WARNING),
    routing_jobs.KEY_REFUSED: (formats.START_REFUSED_TITLE, wx.ICON_WARNING),
    routing_jobs.REFUSED: (formats.START_REFUSED_TITLE, wx.ICON_ERROR),
    routing_jobs.UNCONFIRMED: (START_DIALOG_TITLE, wx.ICON_WARNING),
    routing_jobs.STILL_STARTING: (START_DIALOG_TITLE, wx.ICON_INFORMATION),
}


class BoardStatusPanel(KiCadDockablePanel):
    """
    A dockable panel that displays board status and allows interaction
    Integrates with KiCad's AUI.
    """

    PANEL_NAME = "deeppcb_status"
    PANEL_CAPTION = "DeepPCB Status"
    DEFAULT_SIZE = (450, 340)
    MIN_SIZE = (450, 340)

    def __init__(
        self,
        parent,
        board_id,
        swagger_url,
        project_name,
        project_directory,
        on_panel_closed=None,
        on_new_board_requested=None,
        on_open_chat_requested=None,
        on_api_key_changed=None,
    ):
        self.board_id = board_id
        self.swagger_url = swagger_url
        self.project_name = project_name
        self.project_directory = project_directory
        self.api_key = load_api_key_from_config()
        self.client = DeepPCBClient(self.swagger_url, self.api_key)
        self.deeppcb_board: DeepPCBBoard = None
        self._is_closing = False
        # When the rating prompt opens on its own (AC-3.10, AC-3.11).
        self._rating = run_card.RatingGate()
        # Set from the Stop click until _on_stop_done: Stop stays disabled,
        # and a second click sends nothing (AC-3.13, challenge I-6).
        self._stop_in_flight = False
        # The last Stop's answer, kept while the run it was sent for goes on
        # (run_card.keep_last_stop); the card shows its outcome line.
        self._last_stop: Optional[run_card.LastStop] = None
        # The card update_stop_resume_button last painted; the button's click
        # dispatches on it, so the click follows the label on screen even
        # when a read failed before the repaint (review C-4).
        self._painted_card = self._card_state()
        self._on_panel_closed_callback = on_panel_closed
        self._on_new_board_requested = on_new_board_requested
        self._on_open_chat_requested = on_open_chat_requested
        self._on_api_key_changed = on_api_key_changed
        self._pending_solution_revision: Optional[int] = None
        # None means follow the latest revision.
        self._user_selected_revision: Optional[str] = None
        self._last_layout_key = None
        # Panel board reads (open, Refresh, after Start, after Stop, after a
        # key change) run on workers, beside the sync tick; the gate drops an
        # answer older than the newest one applied, or read with an old key.
        self._reads = BoardReadGate()
        self._sync = SolutionSync(
            self.client,
            board_id,
            project_name,
            project_directory,
            on_status=self._on_tick_read,
            on_render=self._on_sync_render,
            on_solution_available=self._offer_solution,
            ui_sink=wx.CallAfter,
            is_cancelled=lambda: self._is_closing,
        )
        self.job_type = "Routing"
        # The budget block: the field across reads (AC-1.10), which run
        # estimate reads go out and apply (FR-1), and the estimate on screen.
        self._budget_field = run_budget.BudgetFieldState()
        self._estimates = run_budget.EstimateGate()
        self._estimate_view = run_budget.EstimateView()
        # The owed estimate read's wx.CallLater (DEV-12), stopped on close and
        # on a key change (R-9).
        self._owed_estimate_timer = None
        # Set from the Start click until _on_start_done: board reads and
        # background renders wait, and Start stays off (AC-1.11, R-8).
        self._start_in_progress = False
        # The newest background render that arrived during a start, as
        # (revision, download result); _on_start_done renders it.
        self._held_render = None

        super().__init__(parent)

        self._update_caption(f"DeepPCB Status (v{APP_VERSION})")

        # The card shows "Loading..." until this answer lands. The sync starts
        # once an answer applies, so no tick runs before the baseline is set.
        self._request_board_read()

    @staticmethod
    def _run_on_worker(label: str, call, failure, callback, *args) -> None:
        """Run call() on a daemon thread and post callback(*args, result).

        failure(error) builds the failure result: failure(None) until call()
        returns, failure(str(e)) when call() raises, after the traceback goes
        to the KiCad scripting console under "[DeepPCB] {label} failed:". The
        callback is posted from a finally, so no in-flight count, gate token
        or flag outlives a crash (challenge I-6).
        """

        def _worker():
            result = failure(None)
            try:
                result = call()
            except Exception as e:
                print(f"[DeepPCB] {label} failed:")
                print(traceback.format_exc())
                result = failure(str(e))
            finally:
                wx.CallAfter(callback, *args, result)

        threading.Thread(target=_worker, daemon=True).start()

    def _is_gone(self) -> bool:
        """Whether the panel closed or was destroyed.

        Closing KiCad's PCB Editor destroys the panel with no on_panel_close,
        so _is_closing alone misses it. First line of every wx.CallAfter and
        wx.CallLater target, after the gate's finish where a gate exists.
        """
        return self._is_closing or not self.is_valid()

    def _request_board_read(self, report_errors=False, read_estimate=True) -> None:
        """Read the board on a worker and apply the answer on the UI thread.

        On the UI thread a dead network would freeze KiCad for the whole
        request timeout. With read_estimate=False a Pending answer reads no
        run estimate.
        """
        client = self.client
        board_id = self.board_id
        read = self._reads.begin(client.api_key, report_errors)
        self._run_on_worker(
            "board read",
            lambda: client.check_board_status(board_id),
            lambda error: BoardStatusResponse(status=0, success=False, error=error),
            self._on_board_read,
            read,
            read_estimate,
        )

    def _on_board_read(self, read: PanelRead, read_estimate: bool, response) -> None:
        # First, so the in-flight count drops for a closed panel too.
        apply, report = self._reads.finish(read, self.client.api_key)
        if not apply or self._is_gone():
            return
        # A Refresh click this read took over (owe_report) also reads the
        # estimate, even on a read that went out without one: only the
        # automatic BoardNotFound loop needs read_estimate=False (DEV-13).
        self.load_board_status(response, report, read_estimate or report)
        # Idempotent. Started from an applied answer rather than in __init__,
        # so no tick weighs revisions before a panel read could set the
        # baseline. A failed answer applies too, so a panel opened offline
        # still polls.
        self._sync.start()

    def _on_tick_read(self, response, stamp: int) -> None:
        """A sync tick's answer: dropped when a newer read already applied."""
        if self._is_gone():
            return
        if self._reads.accept_tick(stamp):
            self.load_board_status(response)

    def _update_caption(self, caption):
        """Update the panel caption in KiCad's AUI."""
        if self._aui_mgr:
            pane = self._aui_mgr.GetPane(self.PANEL_NAME)
            if pane.IsOk():
                pane.Caption(caption)
                self._aui_mgr.Update()

    def _get_adjusted_color(self, base_color, adjustment=15):
        """Get a lighter or darker version of a color based on its brightness."""
        r, g, b = base_color.Red(), base_color.Green(), base_color.Blue()

        if is_dark_theme():
            new_r = min(255, r + adjustment)
            new_g = min(255, g + adjustment)
            new_b = min(255, b + adjustment)
        else:
            new_r = max(0, r - adjustment)
            new_g = max(0, g - adjustment)
            new_b = max(0, b - adjustment)

        return wx.Colour(new_r, new_g, new_b)

    def create_ui(self):
        """Create the panel UI."""
        main_sizer = wx.BoxSizer(wx.VERTICAL)

        self._build_status_card(main_sizer)
        self._build_routing_setup(main_sizer)
        self._build_notices(main_sizer)
        self._build_advanced_pane(main_sizer)
        self._build_toolbar(main_sizer)

        self.SetSizer(main_sizer)
        self.Layout()

    def _build_status_card(self, main_sizer) -> None:
        """Board status, the card's line, and the Stop / New Job button."""
        system_bg = wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOW)
        panel_bg_color = self._get_adjusted_color(system_bg, 20)
        border_color = self._get_adjusted_color(system_bg, 50)

        status_panel = RoundedPanel(
            self,
            bg_color=panel_bg_color,
            border_color=border_color,
            border_width=1,
            radius=6,
        )
        status_panel_sizer = wx.BoxSizer(wx.VERTICAL)

        status_sizer = wx.BoxSizer(wx.HORIZONTAL)

        self.status_label = wx.StaticText(status_panel, label="Board Status:")

        self.status_text = wx.StaticText(status_panel, label="Loading...")
        font = self.status_text.GetFont()
        font.SetWeight(wx.FONTWEIGHT_BOLD)
        self.status_text.SetFont(font)

        assets_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets")
        loading_gif_path = os.path.join(assets_dir, "logo_loading.gif")
        self.loading_animation = wx.adv.AnimationCtrl(status_panel, wx.ID_ANY)
        if os.path.exists(loading_gif_path):
            self.loading_animation.LoadFile(loading_gif_path)
        self.loading_animation.Hide()

        status_sizer.Add(self.status_label, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)
        status_sizer.Add(self.status_text, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)
        status_sizer.Add(
            self.loading_animation, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 2
        )

        # The card's one line (run_card.CardState.line) on its own row, so
        # the Paused line can wrap and the run line never pushes the button
        # past a 380 px wide pane; the shared button under it.
        status_details_sizer = wx.BoxSizer(wx.VERTICAL)

        self.card_line_label = wx.StaticText(status_panel, label="")
        self.card_line_label.Hide()
        # v1.3.0's border on every side, so a line shown with no button
        # (Paused) keeps 10 px to the card's bottom edge (review D-3).
        status_details_sizer.Add(self.card_line_label, 0, wx.ALL | wx.CENTER, 5)

        self.stop_resume_btn = wx.Button(status_panel, label="Stop")
        self.stop_resume_btn.Bind(wx.EVT_BUTTON, self.on_stop_resume)
        # No board read yet: run_card.card_state(None) gives NONE, which
        # hides the button (PU-2).
        self.stop_resume_btn.Hide()
        status_details_sizer.Add(self.stop_resume_btn, 0, wx.ALL | wx.CENTER, 5)

        status_panel_sizer.Add(status_sizer, 0, wx.ALL | wx.CENTER, 5)
        status_panel_sizer.Add(status_details_sizer, 0, wx.ALL | wx.CENTER, 5)
        status_panel.SetSizer(status_panel_sizer)

        # The card paints its own colour; a child left on the window colour
        # shows a box of it in a dark theme. The native button keeps its look.
        for child in status_panel.GetChildren():
            if not isinstance(child, wx.Button):
                child.SetBackgroundColour(panel_bg_color)

        main_sizer.Add(status_panel, 0, wx.ALL | wx.EXPAND, 10)

    def _build_routing_setup(self, main_sizer) -> None:
        """The budget block and Start Routing. Only shown before a run starts."""
        self.routing_setup_panel = wx.Panel(self)
        parent = self.routing_setup_panel
        setup_sizer = wx.BoxSizer(wx.VERTICAL)

        grid = wx.FlexGridSizer(cols=2, vgap=0, hgap=0)
        self.recommended_label = wx.StaticText(parent, label=formats.RECOMMENDED_LABEL)
        self.recommended_value = self._value_text(parent)
        self.balance_label = wx.StaticText(parent, label=formats.BALANCE_LABEL)
        self.balance_value = self._value_text(parent)
        self.budget_label = wx.StaticText(parent, label=formats.BUDGET_LABEL)
        # A TextCtrl: a SpinCtrl clamps and an IntCtrl filters keys, so 2 of
        # AC-1.4's 3 messages could never show.
        self.budget_input = wx.TextCtrl(parent, size=(120, -1))
        self.budget_input.Bind(wx.EVT_TEXT, self.on_budget_text)
        for window in (
            self.recommended_label,
            self.recommended_value,
            self.balance_label,
            self.balance_value,
            self.budget_label,
            self.budget_input,
        ):
            # No bottom border: the rows sit 5 px apart. With Advanced
            # Settings collapsed and no solution offer, the default Pending
            # state needs 370 px, and each single block state fits a 420 px
            # tall pane (the cap note 389 px, story 3 harness). Combined
            # states (an AC-1.4 message, the cap note and a failure line with
            # Retry: 438 px) raise the AUI pane's MinSize to the sizer's
            # (DEV-17).
            grid.Add(
                window, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.ALIGN_CENTER_VERTICAL, 5
            )
        setup_sizer.Add(grid, 0, wx.LEFT | wx.RIGHT, 5)

        # In place of the field, in line with the grid's text: a free run's
        # line (AC-1.7), a board above the cap (AC-1.6) or the server's
        # reason for a board it cannot route (AC-1.13), with Upload again
        # under the last two.
        block_lines = wx.BoxSizer(wx.VERTICAL)
        self.admin_run_label = wx.StaticText(parent, label=formats.ADMIN_RUN_TEXT)
        self.too_large_label = wx.StaticText(parent, label="")
        self.ineligible_label = wx.StaticText(parent, label="")
        for label in (
            self.admin_run_label,
            self.too_large_label,
            self.ineligible_label,
        ):
            block_lines.Add(label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
        self.upload_again_btn = wx.Button(parent, label="Upload again")
        self.upload_again_btn.Bind(wx.EVT_BUTTON, self.on_upload_again)
        block_lines.Add(self.upload_again_btn, 0, wx.LEFT | wx.TOP, 5)
        setup_sizer.Add(block_lines, 0, wx.LEFT | wx.RIGHT, 5)

        # Under the field, in line with the grid's text.
        field_notes = wx.BoxSizer(wx.VERTICAL)
        self.budget_error_label = wx.StaticText(parent, label="")
        field_notes.Add(self.budget_error_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
        # AC-2.1: a budget above the balance. Advice only: Start stays
        # enabled (D-5). Never beside the AC-1.4 message: a failing budget
        # has no shortfall.
        short_by_row = wx.BoxSizer(wx.HORIZONTAL)
        self.short_by_label = wx.StaticText(parent, label="")
        self.buy_credits_link = wx.adv.HyperlinkCtrl(
            parent, wx.ID_ANY, "Buy credits", CREDITS_URL
        )
        for window in (self.short_by_label, self.buy_credits_link):
            short_by_row.Add(
                window, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.ALIGN_CENTER_VERTICAL, 5
            )
        field_notes.Add(short_by_row, 0)
        self.cap_note_label = self._secondary_text(parent, "")
        field_notes.Add(self.cap_note_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
        self.budget_hint_label = self._secondary_text(parent, formats.BUDGET_HINT_TEXT)
        field_notes.Add(self.budget_hint_label, 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)
        setup_sizer.Add(field_notes, 0, wx.LEFT | wx.RIGHT, 5)

        # Retry sits 5 px under the row above it, as every other row does,
        # Upload again included; it carries no bottom border.
        failure_row = wx.BoxSizer(wx.HORIZONTAL)
        self.estimate_failure_label = wx.StaticText(parent, label="")
        self.retry_estimate_btn = wx.Button(parent, label="Retry")
        self.retry_estimate_btn.Bind(wx.EVT_BUTTON, self.on_retry_estimate)
        failure_row.Add(
            self.estimate_failure_label,
            0,
            wx.LEFT | wx.RIGHT | wx.TOP | wx.ALIGN_CENTER_VERTICAL,
            5,
        )
        failure_row.Add(
            self.retry_estimate_btn,
            0,
            wx.LEFT | wx.TOP | wx.ALIGN_CENTER_VERTICAL,
            5,
        )
        setup_sizer.Add(failure_row, 0, wx.LEFT | wx.RIGHT, 5)

        # In line with the grid's text, 5 px under the line above it.
        run_pays_row = wx.BoxSizer(wx.VERTICAL)
        run_pays_label = self._secondary_text(parent, formats.RUN_PAYS_TEXT)
        run_pays_row.Add(run_pays_label, 0, wx.LEFT | wx.RIGHT, 5)
        setup_sizer.Add(run_pays_row, 0, wx.LEFT | wx.RIGHT | wx.TOP, 5)

        start_row = wx.BoxSizer(wx.HORIZONTAL)
        start_row.AddStretchSpacer(1)
        self.start_routing_btn = wx.Button(parent, label="Start Routing")
        self.start_routing_btn.Bind(wx.EVT_BUTTON, self.on_start_routing)
        self.start_routing_btn.Enable(False)
        start_row.Add(self.start_routing_btn, 0, wx.ALL, 5)
        setup_sizer.Add(start_row, 0, wx.ALL | wx.EXPAND, 5)

        # The loading state until the first estimate lands.
        for window in self._budget_widgets():
            window.Hide()

        self.routing_setup_panel.SetSizer(setup_sizer)
        self.routing_setup_panel.Hide()
        main_sizer.Add(self.routing_setup_panel, 0, wx.ALL | wx.EXPAND, 5)

    def _budget_rows(self):
        """The budget block's rows that come and go with its state, each with
        the run_budget.BudgetView flag that shows it. One list for both the
        visibility (_refresh_budget_block) and the layout key, so a new row
        cannot reach one and miss the other."""
        return (
            ((self.recommended_label, self.recommended_value), "recommended"),
            ((self.balance_label, self.balance_value), "balance"),
            ((self.budget_label, self.budget_input, self.budget_hint_label), "field"),
            ((self.budget_error_label,), "error"),
            ((self.short_by_label, self.buy_credits_link), "short_by"),
            ((self.cap_note_label,), "cap_note"),
            ((self.admin_run_label,), "admin_line"),
            ((self.too_large_label,), "too_large_line"),
            ((self.ineligible_label,), "reason_line"),
            ((self.upload_again_btn,), "upload_again"),
            ((self.estimate_failure_label,), "failure_line"),
            ((self.retry_estimate_btn,), "retry"),
        )

    def _budget_widgets(self):
        """Every widget of the budget block's rows (_budget_rows)."""
        return tuple(
            window for windows, _flag in self._budget_rows() for window in windows
        )

    @staticmethod
    def _value_text(parent) -> wx.StaticText:
        value = wx.StaticText(parent, label="")
        font = value.GetFont()
        font.SetWeight(wx.FONTWEIGHT_BOLD)
        value.SetFont(font)
        return value

    @staticmethod
    def _secondary_text(parent, text: str) -> wx.StaticText:
        """Smaller grey text, as v1.3.0's unlock-fee line."""
        label = wx.StaticText(parent, label=text)
        if is_dark_theme():
            label.SetForegroundColour(wx.Colour(180, 180, 180))
        else:
            label.SetForegroundColour(wx.Colour(120, 120, 120))
        font = label.GetFont()
        font.SetPointSize(font.GetPointSize() - 1)
        label.SetFont(font)
        label.Wrap(BUDGET_TEXT_WRAP)
        return label

    def _build_notices(self, main_sizer) -> None:
        """The do-not-edit warning, the current solution, and the pending-solution offer."""
        # Its text follows the card (update_stop_resume_button, AC-3.7).
        self.info_label = wx.StaticText(self, label=formats.DO_NOT_EDIT_TEXT)
        # v1.3.0's info grey in both themes (review scope creep: the plan
        # names no dark colour for the note).
        self.info_label.SetForegroundColour(wx.Colour(100, 100, 100))
        font = self.info_label.GetFont()
        font.SetPointSize(font.GetPointSize() - 1)
        font.SetStyle(wx.FONTSTYLE_ITALIC)
        self.info_label.SetFont(font)
        self.info_label.Wrap(BUDGET_TEXT_WRAP)
        self.info_label.Hide()
        main_sizer.Add(self.info_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

        solution_display_sizer = wx.BoxSizer(wx.HORIZONTAL)
        self.current_solution_label = wx.StaticText(self, label="Current Solution:")
        self.current_solution_value = wx.StaticText(self, label="--")
        font = self.current_solution_value.GetFont()
        font.SetWeight(wx.FONTWEIGHT_BOLD)
        self.current_solution_value.SetFont(font)
        solution_display_sizer.Add(
            self.current_solution_label, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5
        )
        solution_display_sizer.Add(
            self.current_solution_value, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5
        )
        main_sizer.Add(solution_display_sizer, 0, wx.LEFT | wx.RIGHT, 5)

        self.pending_solution_label = wx.StaticText(self, label="")
        if is_dark_theme():
            self.pending_solution_label.SetForegroundColour(wx.Colour(180, 180, 180))
        else:
            self.pending_solution_label.SetForegroundColour(wx.Colour(120, 120, 120))
        pending_font = self.pending_solution_label.GetFont()
        pending_font.SetPointSize(pending_font.GetPointSize() - 1)
        pending_font.SetStyle(wx.FONTSTYLE_ITALIC)
        self.pending_solution_label.SetFont(pending_font)
        self.pending_solution_label.Wrap(BUDGET_TEXT_WRAP)
        self.pending_solution_label.Hide()
        main_sizer.Add(
            self.pending_solution_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 10
        )

    def _build_advanced_pane(self, main_sizer) -> None:
        """Collapsible pane: the Solutions dropdown and Render Solution."""
        self.advanced_pane = wx.CollapsiblePane(self, label="Advanced Settings")
        self.advanced_pane.Bind(
            wx.EVT_COLLAPSIBLEPANE_CHANGED, self.on_advanced_pane_changed
        )
        advanced_win = self.advanced_pane.GetPane()
        advanced_sizer = wx.BoxSizer(wx.VERTICAL)

        revisions_list_sizer = wx.BoxSizer(wx.HORIZONTAL)
        self.revisions_label = wx.StaticText(advanced_win, label="Solutions: ")
        self.revisions_list = wx.ComboBox(
            advanced_win,
            wx.ID_ANY,
            "----",
            wx.DefaultPosition,
            (100, -1),
            ["No solutions available"],
            0,
        )
        self.revisions_list.Bind(wx.EVT_COMBOBOX, self.on_solution_selected)
        self.latest_solution = None
        revisions_list_sizer.Add(
            self.revisions_label, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5
        )
        revisions_list_sizer.Add(self.revisions_list, 0, wx.ALL, 5)
        revisions_list_sizer.AddStretchSpacer(1)

        self.render_btn = wx.Button(advanced_win, label="Render Solution")
        self.render_btn.Bind(wx.EVT_BUTTON, self.on_download)
        revisions_list_sizer.Add(self.render_btn, 0, wx.ALL, 5)

        advanced_sizer.Add(revisions_list_sizer, 0, wx.ALL | wx.EXPAND, 5)

        advanced_win.SetSizer(advanced_sizer)
        main_sizer.Add(self.advanced_pane, 0, wx.ALL | wx.EXPAND, 5)

    def _build_toolbar(self, main_sizer) -> None:
        """Settings, Refresh, Cooper, the board link, and Rate."""
        button_sizer = wx.BoxSizer(wx.HORIZONTAL)
        assets_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets")
        icon_size = (20, 20)

        key_icon_path = get_icon_path(assets_dir, "key_icon")
        if os.path.exists(key_icon_path):
            key_image = wx.Image(key_icon_path, wx.BITMAP_TYPE_PNG)
            key_image = key_image.Scale(
                icon_size[0], icon_size[1], wx.IMAGE_QUALITY_HIGH
            )
            key_bitmap = wx.Bitmap(key_image)
            self.settings_btn = wx.BitmapButton(self, bitmap=key_bitmap)
        else:
            self.settings_btn = wx.Button(self, label="⚙")
        self.settings_btn.SetToolTip("Configure API Key")
        self.settings_btn.Bind(wx.EVT_BUTTON, self.on_settings)
        button_sizer.Add(self.settings_btn, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)

        refresh_icon_path = get_icon_path(assets_dir, "refresh_icon")
        if os.path.exists(refresh_icon_path):
            refresh_image = wx.Image(refresh_icon_path, wx.BITMAP_TYPE_PNG)
            refresh_image = refresh_image.Scale(
                icon_size[0], icon_size[1], wx.IMAGE_QUALITY_HIGH
            )
            refresh_bitmap = wx.Bitmap(refresh_image)
            self.refresh_btn = wx.BitmapButton(self, bitmap=refresh_bitmap)
        else:
            self.refresh_btn = wx.Button(self, label="↻")
        self.refresh_btn.SetToolTip("Refresh")
        self.refresh_btn.Bind(wx.EVT_BUTTON, self.on_refresh)
        button_sizer.Add(self.refresh_btn, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)

        self.chat_btn = wx.Button(self, label="Cooper")
        self.chat_btn.SetToolTip("Open Cooper for this board")
        self.chat_btn.Bind(wx.EVT_BUTTON, self.on_open_chat)
        button_sizer.Add(self.chat_btn, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)

        self.board_link = wx.adv.HyperlinkCtrl(
            self, wx.ID_ANY, "Open in DeepPCB", BOARDS_URL
        )
        button_sizer.Add(self.board_link, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)

        button_sizer.AddStretchSpacer(1)

        self.rate_btn = wx.Button(self, label="★ Rate")
        self.rate_btn.SetToolTip("Rate this board")
        self.rate_btn.Bind(wx.EVT_BUTTON, self.on_rate)
        button_sizer.Add(self.rate_btn, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)

        main_sizer.Add(button_sizer, 0, wx.ALL | wx.EXPAND, 5)

    def load_board_status(self, response, report_errors=False, read_estimate=True):
        """Display one board read: a panel read's answer, or the tick's.

        Never reads the board itself; reads run on workers
        (_request_board_read, SolutionSync.tick).

        report_errors is set only for user-initiated refreshes: a modal from a
        background tick would reappear every few seconds. A Pending answer
        also reads the run estimate unless read_estimate is False (FR-1).

        Returns at once while a start runs: SolutionSync keeps posting its
        answers, which can run inside the progress dialog's Update, and the
        card must not change under the dialog. _on_start_done reads the
        board once the outcome dialog closes.
        """
        if self._is_gone() or self._start_in_progress:
            return

        try:
            if response.success and response.board:
                self.deeppcb_board = response.board
                # Once the run stopped, ended or gave way to another, the last
                # Stop's line is gone for good.
                self._last_stop = run_card.keep_last_stop(
                    self._last_stop, self.deeppcb_board
                )

                revisions_numbers_list = [
                    str(r) for r in self.deeppcb_board.get_all_revision_numbers()
                ]
                if not self._sync.baseline_set:
                    # Seeds the sync's board too, so a running board polls at
                    # the active rate from the first interval.
                    self._sync.set_baseline(self.deeppcb_board)

                board_status = self.deeppcb_board.board_status
                self.revisions_list.SetItems(revisions_numbers_list)
                if revisions_numbers_list:
                    self.latest_solution = revisions_numbers_list[-1]
                    if self._user_selected_revision in revisions_numbers_list:
                        self.revisions_list.SetValue(self._user_selected_revision)
                    else:
                        self._user_selected_revision = None
                        self.revisions_list.SetValue(revisions_numbers_list[-1])
                    self.current_solution_value.SetLabel(revisions_numbers_list[-1])
                else:
                    self.latest_solution = None
                    self._user_selected_revision = None
                    self.current_solution_value.SetLabel("--")

                if self.deeppcb_board.board_pid:
                    self.board_link.SetURL(
                        f"{BOARDS_URL}/{self.deeppcb_board.board_pid}"
                    )

                self._budget_field.on_status(board_status)
                if board_status == run_budget.PENDING and read_estimate:
                    # Refresh reads at once, even after a refused key; every
                    # other refresh is automatic.
                    self._request_estimate(automatic=not report_errors)
                self.update_stop_resume_button()
                self._refresh_budget_block()

                # Only on a transition, not every time a finished board is
                # opened; held while a deployment pauses the run (AC-3.11).
                paused = self.deeppcb_board.awaits_system_resume_until is not None
                if self._rating.update(board_status, paused):
                    wx.CallAfter(self.show_rating_dialog)
            else:
                error_msg = response.error or response.raw_response
                self.status_text.SetLabel("Unavailable")
                if report_errors:
                    wx.MessageBox(
                        f"Error loading board status: {response.status}\n\n"
                        f"Response:\n{error_msg}",
                        "Board Status Error",
                        wx.OK | wx.ICON_ERROR,
                    )
        except Exception:
            print("[DeepPCB] board status update failed:")
            print(traceback.format_exc())

    def on_advanced_pane_changed(self, event):
        """Handle advanced settings pane expand/collapse."""
        self.update_panel_size()

    def update_stop_resume_button(self):
        """Paint the card from run_card.card_state: the status word and the
        caption, the card's line, the shared Stop/New Job button and the
        do-not-edit note; the budget block shows only before a run."""
        board = self.deeppcb_board
        card = self._card_state()

        if card.status_word is not None:
            self.status_text.SetLabel(card.status_word)
            job_type = board.workflow.job_type if board.workflow else "Unknown"
            self._update_caption(f"DeepPCB - {job_type} ({card.status_word})")

        line = formats.card_line_text(card.line)
        # Literal: a refused Stop shows the server's message (AC-3.13).
        self._set_text(
            self.card_line_label, line, wrap=True, literal=True, width=CARD_TEXT_WRAP
        )
        self.card_line_label.Show(bool(line))

        if card.button_action == run_card.NONE:
            self.stop_resume_btn.Hide()
        else:
            self.stop_resume_btn.SetLabel(CARD_BUTTON_LABELS[card.button_action])
            self.stop_resume_btn.Enable(card.button_enabled)
            self.stop_resume_btn.Show()
        # Right after the button changes, so the click reads the card its
        # label came from (review C-4).
        self._painted_card = card
        if card.tooltip is None:
            self.stop_resume_btn.UnsetToolTip()
        else:
            self.stop_resume_btn.SetToolTip(card.tooltip)

        # As v1.3.0: the note and the animation while a run starts or goes,
        # not while a deployment pauses it.
        run_going = (
            board is not None
            and card.paused_until is None
            and (board.is_running() or board.is_starting())
        )
        self._set_text(
            self.info_label, formats.do_not_edit_text(card.budget_note), wrap=True
        )
        self.info_label.Show(run_going)
        if run_going and not self.loading_animation.IsShown():
            self.loading_animation.Show()
            self.loading_animation.Play()
        elif not run_going and self.loading_animation.IsShown():
            self.loading_animation.Stop()
            self.loading_animation.Hide()

        self._set_routing_setup_visible(board is not None and board.is_pre_run())
        self.card_line_label.GetParent().Layout()
        self._update_layout()

    def _card_state(self) -> run_card.CardState:
        """The card for the last applied board read, the panel's one
        card_state call: a read during a Stop keeps Stop disabled.

        `now` is aware: the server's times are, and a naive datetime raises
        TypeError against them on every Running read.
        """
        return run_card.card_state(
            self.deeppcb_board,
            datetime.now(timezone.utc),
            stop_in_flight=self._stop_in_flight,
            last_stop=self._last_stop,
        )

    def _update_layout(self) -> None:
        """Resize the AUI pane when rows appear or go, or a wrapped line changes.

        Resizing the pane on every tick would fight the user's own resizing.
        The Short by line never wraps, so only its row's visibility counts:
        its amount changes with each digit typed (review D-1).
        """
        layout_key = (
            self.routing_setup_panel.IsShown(),
            self.stop_resume_btn.IsShown(),
            self.info_label.IsShown(),
            # The line's wrapped rows, not its text: the run line counts down
            # on every tick (AC-3.2).
            self.card_line_label.IsShown(),
            self.card_line_label.GetLabel().count("\n"),
            self.info_label.GetLabel(),
            self.pending_solution_label.IsShown(),
            tuple(window.IsShown() for window in self._budget_widgets()),
            self.budget_error_label.GetLabel(),
            self.estimate_failure_label.GetLabel(),
            self.too_large_label.GetLabel(),
            self.ineligible_label.GetLabel(),
            self.cap_note_label.GetLabel(),
        )
        if layout_key != self._last_layout_key:
            self._last_layout_key = layout_key
            self.update_panel_size()

    def _set_routing_setup_visible(self, visible: bool) -> None:
        # Start Routing follows run_budget.check_budget
        # (_refresh_budget_block), never visibility.
        self.routing_setup_panel.Show(visible)

    def on_stop_resume(self, event):
        """The shared Stop/New Job button.

        Dispatches on the card that labels the button (the last one
        update_stop_resume_button painted), so the label and the click
        cannot disagree (challenge I-5, review C-4). Makes no HTTP call: the
        Stop runs on a worker.
        """
        action = self._painted_card.button_action
        if action == run_card.STOP:
            self._send_stop(auto_revision=None)
        elif action == run_card.NEW_JOB:
            self._request_new_board()

    def _send_stop(self, auto_revision: Optional[int]) -> None:
        """Send one Stop on a worker (F-6, R-3).

        Returns at once while a Stop is in flight. Stop stays disabled from
        here until _on_stop_done, which the worker posts from its finally, so
        the flag clears after a crash too (challenge I-6). `auto_revision` is
        story 7's convergence revision; None for a click.
        """
        if self._stop_in_flight:
            return
        self._stop_in_flight = True
        client = self.client
        board_id = self.board_id
        self._run_on_worker(
            "stop",
            lambda: routing_jobs.stop_run(client, board_id),
            # A crash leaves the Stop unknown: say the run may still go, with
            # Stop enabled (AC-3.13).
            lambda error: routing_jobs.StopResult(routing_jobs.STOP_STILL_RUNNING),
            self._on_stop_done,
            auto_revision,
        )
        # After the worker starts, so a repaint that raises cannot leave the
        # flag set: _on_stop_done, posted from the worker's finally, runs
        # after this handler returns and clears it (review C-3).
        self.update_stop_resume_button()

    def _on_stop_done(self, auto_revision: Optional[int], result) -> None:
        """The Stop's answer, posted from the worker's finally.

        No modal and no error icon: the outcome shows as the card's line
        while the run the panel knew at the answer goes on (AC-3.8,
        AC-3.13). An accepted Stop, a run that already ended and a read-back
        that needs a reload read the board; an accepted Stop keeps Stop
        disabled until that read lands, and a Stop still running leaves Stop
        enabled.
        """
        if self._is_gone():
            return
        self._stop_in_flight = False
        self._last_stop = run_card.LastStop.from_answer(
            result.outcome, result.message, self.deeppcb_board
        )
        self.update_stop_resume_button()
        if result.reloads:
            self._request_board_read()

    def on_upload_again(self, event):
        """Upload the open KiCad board as a new board (AC-1.6, AC-1.13)."""
        self._request_new_board()

    def _request_new_board(self) -> None:
        """Run the New Job flow: upload the open KiCad board as a new board.

        Deferred: this flow replaces the status panel, and destroying the
        panel that owns the clicked button from inside its own event handler
        returns wx into a deleted object.
        """
        if self._on_new_board_requested:
            wx.CallAfter(self._on_new_board_requested)

    def on_solution_selected(self, event):
        """Remember an explicit pick so the refresh tick stops resetting it.

        Re-selecting the latest revision means "follow the latest again".
        """
        selected = self.revisions_list.GetValue()
        if not selected or selected == "----":
            self._user_selected_revision = None
            return
        self._user_selected_revision = (
            None if selected == self.latest_solution else selected
        )

    def on_budget_text(self, event):
        """The user edited the budget: keep it across reads and check it now."""
        self._budget_field.on_user_text(self.budget_input.GetValue())
        self._refresh_budget_block()

    def on_retry_estimate(self, event):
        self._request_estimate(automatic=False)

    def _board_is_pending(self) -> bool:
        return bool(
            self.deeppcb_board and self.deeppcb_board.board_status == run_budget.PENDING
        )

    def _request_estimate(self, automatic: bool) -> None:
        """Read the run estimate on a worker and apply it on the UI thread.

        automatic: an open, background or post-start read. Retry, Refresh and
        a key change read even after a refused key, and never wait behind a
        read in flight. The gate decides whether a read goes out at all.
        """
        client = self.client
        api_key = client.api_key
        token = self._estimates.begin(api_key, automatic)
        if token is None:
            return
        board_id = self.board_id
        job_type = self.job_type
        self._estimate_view.on_begin()
        self._refresh_budget_block()
        self._run_on_worker(
            "run estimate read",
            lambda: client.get_run_estimate(board_id, job_type),
            lambda error: RunEstimateResponse(status=0, success=False, error=error),
            self._on_estimate_loaded,
            token,
            api_key,
        )

    def _on_estimate_loaded(self, token: int, api_key, response) -> None:
        # First, and before the owed read takes a token, so the coalesced
        # result still applies and a closed panel's count drops too.
        apply, owed = self._estimates.finish(token, self.client.api_key)
        if self._is_gone():
            return
        if apply:
            self._apply_estimate(api_key, response)
        if owed:
            # Later, not now: a read sent at once would turn Start off again
            # before the user could click the result that just applied.
            # Stored, so close and a key change stop it (R-9); a newer owed
            # read replaces an older one still waiting.
            self._stop_owed_estimate_timer()
            self._owed_estimate_timer = wx.CallLater(
                OWED_ESTIMATE_DELAY_MS, self._send_owed_estimate
            )

    def _stop_owed_estimate_timer(self) -> None:
        if self._owed_estimate_timer is not None:
            self._owed_estimate_timer.Stop()
            self._owed_estimate_timer = None

    def _send_owed_estimate(self) -> None:
        # The guard stays beside the stored timer as a second line of
        # defence.
        if self._is_gone():
            return
        self._owed_estimate_timer = None
        if self._board_is_pending():
            self._request_estimate(automatic=True)

    def _apply_estimate(self, api_key, response) -> None:
        view = self._estimate_view
        if response.success:
            # DeepPCB took the key, so a refusal on it no longer holds.
            self._estimates.accept(api_key)
            view.on_result(response.estimate)
        else:
            failure = run_budget.classify_estimate_error(
                response.status, response.error_code
            )
            if failure == run_budget.KEY_REFUSED:
                self._estimates.refuse(api_key)
            elif failure == run_budget.BOARD_UNREADABLE:
                # Story 8 adds the EC-3 view. The board read's Pending answer
                # reads no estimate, so a board that reads fine cannot loop.
                self._request_board_read(read_estimate=False)
            view.on_failure(failure)
        self._refresh_budget_block()

    def _refresh_budget_block(self) -> run_budget.BudgetCheck:
        """Fill the budget block from the latest board read and run estimate.

        Runs after every read, estimate result and edit, and before a Start
        click sends anything. Start Routing follows the returned check
        (run_budget.check_budget, AC-1.11); nothing else turns it on. Which
        rows show comes from run_budget.budget_view and nothing else.
        """
        view = self._estimate_view
        board = self.deeppcb_board
        numbers = run_budget.budget_numbers(board, view.estimate)
        mode = run_budget.block_mode(board, numbers, view)
        check = run_budget.check_budget(
            numbers,
            view,
            self._budget_field,
            self.budget_input.GetValue(),
            self._start_in_progress,
            mode,
        )
        if check.write is not None and check.write != self.budget_input.GetValue():
            # Never SetValue: it fires EVT_TEXT, and this text would count
            # as typed.
            self.budget_input.ChangeValue(check.write)
        # The budget Start would send, against the balance (AC-2.1).
        shortfall = run_budget.shortfall(
            check.credits, numbers.balance if numbers is not None else None
        )
        shown = run_budget.budget_view(
            mode, numbers, failure=view.failure, error=check.error, shortfall=shortfall
        )

        # Texts first, for every row that has data; the flags decide which
        # rows show.
        if numbers is not None:
            self._set_text(
                self.recommended_value, formats.format_credits(numbers.recommended)
            )
            if numbers.balance is not None:
                self._set_text(
                    self.balance_value, formats.format_balance(numbers.balance)
                )
            self._set_text(
                self.cap_note_label, formats.cap_note_text(numbers.cap), wrap=True
            )
            self._set_text(
                self.too_large_label, formats.too_large_text(numbers.cap), wrap=True
            )
        error_text = ""
        if check.error is not None:
            error_text = formats.budget_error_text(
                check.error, numbers.minimum, numbers.cap
            )
        self._set_text(self.budget_error_label, error_text, wrap=True)
        self._set_text(
            self.short_by_label,
            formats.short_by_text(shortfall) if shortfall is not None else "",
        )
        reason = board.routing_eligibility.reason if board is not None else None
        # The server's text: an "&" in it is a character, not a mnemonic.
        self._set_text(self.ineligible_label, reason or "", wrap=True, literal=True)
        self._set_text(
            self.estimate_failure_label,
            formats.estimate_failure_text(view.failure),
            wrap=True,
        )

        for windows, flag in self._budget_rows():
            visible = getattr(shown, flag)
            for window in windows:
                window.Show(visible)
        self.retry_estimate_btn.Enable(not view.fetching)

        self.start_routing_btn.Enable(check.start)
        self.Layout()
        self._update_layout()
        return check

    @staticmethod
    def _set_text(
        label,
        text: str,
        wrap: bool = False,
        literal: bool = False,
        width: int = BUDGET_TEXT_WRAP,
    ) -> None:
        """Relabel only on a change: the tick refreshes the block every few
        seconds. With `wrap`, the text wraps at `width`.

        literal: show `text` as it is. SetLabel reads "&" as a mnemonic marker
        and drops it, so server text goes through SetLabelText.
        """
        if getattr(label, "_deeppcb_text", None) == text:
            return
        label._deeppcb_text = text
        if literal:
            label.SetLabelText(text)
        else:
            label.SetLabel(text)
        if wrap:
            BoardStatusPanel._wrap(label, width)

    @staticmethod
    def _wrap(label, width: int) -> None:
        """Wrap a label's current text at `width`.

        wxWidgets 3.3 (KiCad 10) skips a Wrap to the width the label last
        wrapped to, even after SetLabel, which leaves the new text on one
        line; Wrap(-1) clears that width first.
        """
        label.Wrap(-1)
        label.Wrap(width)

    def on_start_routing(self, event):
        if self._start_in_progress:
            return
        if not self.deeppcb_board:
            wx.MessageBox(
                "Board state unknown — wait for the next refresh and retry.",
                "Not ready",
                wx.OK | wx.ICON_WARNING,
            )
            return

        # The same check that enables the button, on the field as it reads
        # now: a click that got through while Start is off sends nothing.
        check = self._refresh_budget_block()
        if not check.start:
            return
        client = self.client
        board_id = self.board_id
        job_type = self.job_type
        credits = check.credits

        # v1.3.0's app-modal dialog (D-10). The request and the wait run on a
        # worker that updates it through wx.CallAfter, so KiCad keeps
        # painting (challenge I-7).
        progress = wx.ProgressDialog(
            START_DIALOG_TITLE,
            routing_jobs.submitting_text(job_type),
            maximum=100,
            parent=self._frame,
            style=wx.PD_APP_MODAL | wx.PD_AUTO_HIDE | wx.PD_SMOOTH,
        )
        self._start_in_progress = True
        # An owed estimate read would change the block under the dialog; the
        # closing board read reads the estimate again (review D-2).
        self._stop_owed_estimate_timer()
        self._refresh_budget_block()

        def on_progress(percent: int, message: str) -> None:
            wx.CallAfter(self._on_start_progress, progress, percent, message)

        self._run_on_worker(
            "start",
            lambda: routing_jobs.start_routing_job(
                client, board_id, credits, job_type, on_progress=on_progress
            ),
            # A crash in the worker leaves the start unknown (AC-2.9).
            lambda error: routing_jobs.RoutingJobResult(
                outcome=routing_jobs.UNCONFIRMED
            ),
            self._on_start_done,
            progress,
        )

    def _on_start_progress(self, progress, percent: int, message: str) -> None:
        """One read's update. wx.CallAfter keeps order, so every update lands
        before _on_start_done destroys the dialog."""
        if self._is_gone():
            return
        progress.Update(percent, message)

    def _on_start_done(self, progress, result) -> None:
        """The start's outcome, posted from the worker's finally."""
        # The dialog belongs to the frame, so it goes even when the panel did.
        self._destroy_quietly(progress)
        if self._is_gone():
            return
        # Destroy closes the dialog at the next idle, and on Windows its
        # native window stays on screen until then: an outcome dialog opened
        # now would show over it, and its late close would turn the frame
        # back on under a modal one (review C-1). The yield lets it close;
        # _start_in_progress still holds board reads and renders meanwhile.
        wx.YieldIfNeeded()
        if self._is_gone():
            return
        try:
            if result.submitted:
                self._sync.bump_window()
            if result.accepted:
                # A start the engine refused inside the wait brings back the
                # default too (AC-1.10).
                self._budget_field.on_run_attempt()
            self._report_start_result(result)
        finally:
            self._start_in_progress = False
            # The panel may have gone while a modal outcome dialog showed
            # (R-9).
            if not self._is_gone():
                held, self._held_render = self._held_render, None
                if held is not None:
                    self._render_revision(*held)
                # Writes a lowered budget too (_offer_credits).
                self._refresh_budget_block()
                if result.submitted:
                    # Off until the read shows the run.
                    self.start_routing_btn.Enable(False)
                # One read: its Pending answer reads the estimate again after
                # a refusal (AC-2.5, AC-2.6, EC-1), and it follows a run that
                # started (AC-2.8, AC-2.10).
                self._request_board_read()

    def _report_start_result(self, result) -> None:
        """The outcome dialog (AC-2.2 to AC-2.11). No dialog prints a status
        or an error code."""
        outcome = result.outcome
        if outcome == routing_jobs.INSUFFICIENT_CREDITS:
            self._offer_credits(result)
            return
        if outcome not in START_OUTCOME_DIALOGS:
            # STARTED, ENDED, ALREADY_STARTED: the card follows the board.
            return
        caption, icon = START_OUTCOME_DIALOGS[outcome]
        # Fixed copy where the spec writes one, else the server's message.
        text = (
            formats.start_outcome_text(outcome, result.credits_reserved)
            or result.message
            or formats.START_REFUSED_TITLE
        )
        wx.MessageBox(text, caption, wx.OK | icon)

    def _offer_credits(self, result) -> None:
        """Not enough credits for this run (AC-2.2 to AC-2.4, AC-4.1)."""
        short = run_budget.shortfall(result.credits_needed, result.balance_in_credits)
        board = self.deeppcb_board
        minimum = (
            board.estimate.minimum_credits
            if board is not None and board.estimate is not None
            else None
        )
        lower_to = run_budget.lower_budget_to(result.balance_in_credits, minimum)
        dialog = NotEnoughCreditsDialog(
            self._frame,
            formats.short_by_text(short) if short is not None else None,
            result.message,
            lower_to,
            result.terms_pending,
        )
        choice = dialog.ShowModal()
        dialog.Destroy()
        # The panel may have gone while the modal dialog showed (R-9).
        if self._is_gone():
            return
        if choice == ID_LOWER_BUDGET and lower_to is not None:
            # Sets the field and starts nothing; it counts as typed (AC-2.4).
            # _on_start_done's closing refresh writes it (review D-3).
            self._budget_field.set_lowered(lower_to)

    @staticmethod
    def _destroy_quietly(dialog) -> None:
        try:
            dialog.Destroy()
        except Exception:
            pass

    def on_settings(self, event):
        """Open API key settings dialog."""
        api_key_dialog = ApiKeyDialog(
            self._frame, self.project_name, self.project_directory, self.swagger_url
        )
        result = api_key_dialog.ShowModal()
        api_key_dialog.Destroy()

        if result == wx.ID_OK:
            self.api_key = load_api_key_from_config()
            self.client = DeepPCBClient(self.swagger_url, self.api_key)
            # The held estimate belongs to the old key's account (EC-8). A
            # saved key, the refused one included, reads automatically again.
            # An owed read waiting on its timer belongs to the old key too.
            self._stop_owed_estimate_timer()
            self._estimate_view.on_key_change()
            self._estimates.on_key_change()
            # Reads with the new client; answers still in flight for the old
            # key are dropped when they land. A board not known to be Pending
            # reads its estimate once the board read shows Pending.
            self._request_board_read()
            if self._board_is_pending():
                self._request_estimate(automatic=False)
            self._refresh_budget_block()
            # Cooper holds its own client.
            if self._on_api_key_changed:
                try:
                    self._on_api_key_changed()
                except Exception:
                    # Best-effort: Cooper picks the new key up on next use.
                    pass

    def on_refresh(self, event):
        # On a dead network each read holds until its timeout, and every
        # extra click would queue one more error modal behind it. The click
        # still counts: the read in flight reports its failure once.
        if self._reads.in_flight:
            self._reads.owe_report()
            return
        self._request_board_read(report_errors=True)

    def on_open_chat(self, event):
        if self._on_open_chat_requested:
            try:
                self._on_open_chat_requested()
            except Exception as e:
                wx.MessageBox(
                    f"Failed to open chat panel: {e}",
                    "Chat Error",
                    wx.OK | wx.ICON_ERROR,
                )

    def on_rate(self, event):
        """Open the rating modal from the Rate button."""
        self.show_rating_dialog()

    def show_rating_dialog(self):
        """Show the board rating modal. Used by the Rate button and by the
        automatic one-time prompt when a board finishes."""
        if self._is_closing or not self.board_id:
            return
        try:
            dialog = BoardRatingDialog(self._frame, self.client, self.board_id)
            dialog.ShowModal()
            dialog.Destroy()
        except Exception as e:
            print(f"Error showing rating dialog: {str(e)}")

    def on_download(self, event):
        """Render the solution currently selected in the dropdown."""
        revision_number = self.revisions_list.GetValue()
        if not revision_number or revision_number == "----":
            wx.MessageBox(
                "Please select a solution to render.",
                "No Selection",
                wx.OK | wx.ICON_WARNING,
            )
            return
        number = int(revision_number)
        # The dropdown is filled from this same board, so the lookup only
        # misses if the list went stale; the number alone still renders.
        revision = self.deeppcb_board.get_revision(number) or Revision(number)
        self._render_revision(revision, report_errors=True)

    def _on_sync_render(self, revision, download_result) -> None:
        """SolutionSync's render callback.

        During a start the newest one waits for _on_start_done, so nothing
        changes the open board under the progress dialog (R-8).
        """
        if self._is_gone():
            return
        if self._start_in_progress:
            self._held_render = (revision, download_result)
            return
        self._render_revision(revision, download_result)

    def _render_revision(
        self, revision, download_result=None, report_errors=False
    ) -> bool:
        """Render exactly `revision` onto the open board.

        Passed in rather than read from the dropdown, so a background render
        cannot pick up a selection the user changed in the meantime.
        """
        if self._is_closing:
            return False
        number = revision.revision_number
        solution_filename = self._sync.solution_path(number)
        result = download_result or self._sync.download(number)

        if not result.get("success"):
            message = f"Failed to download solution {number}: {result.get('error')}"
            self._handle_render_failure(message, revision, report_errors)
            return False

        try:
            load_and_render_board(solution_filename)
        except Exception as e:
            message = f"Failed to render solution {number}: {e}"
            self._handle_render_failure(message, revision, report_errors)
            return False

        self._sync.mark_handled(revision)
        self._clear_pending_solution()
        return True

    def _handle_render_failure(
        self, message: str, revision, report_errors: bool
    ) -> None:
        """Report a failed render once, and never auto-retry that revision.

        Render Solution reports it in a modal. A background render opens none
        (NFH-3): the pending solution line offers the revision instead, and a
        retry on every tick would fail the same way.
        """
        if report_errors:
            wx.MessageBox(message, "Render Error", wx.OK | wx.ICON_ERROR)
            return
        self._sync.mark_handled(revision)
        self._show_pending_solution(revision.revision_number)

    def _show_pending_solution(self, revision_number: int) -> None:
        """Offer a solution that arrived but was deliberately not auto-rendered.

        Idempotent: the tick re-offers the same revision until the user loads
        it, and relaying out the pane every time would be churn.
        """
        if self._is_closing:
            return
        revision_number = int(revision_number)
        # Revision 0 is the board as uploaded, not a routing result.
        if revision_number <= 0:
            return
        if (
            self._pending_solution_revision == revision_number
            and self.pending_solution_label.IsShown()
        ):
            return
        self._pending_solution_revision = revision_number
        self.pending_solution_label.SetLabel(
            f"Solution {revision_number} is ready - use Render Solution under "
            "Advanced Settings to load it onto this board."
        )
        self._wrap(self.pending_solution_label, BUDGET_TEXT_WRAP)
        self.pending_solution_label.Show()
        self.Layout()
        self.update_panel_size()

    def _offer_solution(self, revision_number: int) -> None:
        self._show_pending_solution(revision_number)

    def _clear_pending_solution(self) -> None:
        self._pending_solution_revision = None
        if self._is_closing:
            return
        if self.pending_solution_label.IsShown():
            self.pending_solution_label.Hide()
            self.Layout()
            self.update_panel_size()

    def trigger_chat_turn_refresh(self):
        """Called from ChatPanel after an assistant turn completes.

        The one-shot tick catches an already-committed change; the poll window
        covers one that lands a few seconds later.
        """
        if self._is_closing:
            return

        self._sync.bump_window()
        # Before a panel read's answer applies there is no baseline, and a
        # tick would offer the revision already on the canvas as a new
        # solution. That answer starts the sync itself.
        if not self._reads.first_applied:
            return
        self._sync.tick_now()
        self._sync.start()

    def on_panel_close(self):
        """Cleanup when panel is closed - stops all processing."""
        self._is_closing = True
        # A late estimate result is dropped, and no owed read goes out (R-9).
        self._estimates.close()
        self._stop_owed_estimate_timer()
        self._sync.stop()

        if self._on_panel_closed_callback:
            try:
                self._on_panel_closed_callback()
            except Exception:
                pass
