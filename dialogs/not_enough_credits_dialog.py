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

import wx
import webbrowser

from ..config import BASE_URL, CREDITS_URL
from ..helpers import formats

# ShowModal's answer for "Lower the budget to {N} credits" (AC-2.4).
ID_LOWER_BUDGET = wx.NewIdRef()

# The server's message wraps here.
MESSAGE_WRAP = 400


class NotEnoughCreditsDialog(wx.Dialog):
    """The server refused the run for balance (AC-2.2 to AC-2.4, AC-4.1).

    Shows the shortfall and the server's message as sent: the plugin never
    states the welcome amount itself (AC-4.2). Both links derive from the
    configured web app address (FR-8).
    """

    def __init__(
        self,
        parent,
        short_by_text: Optional[str],
        server_message: str,
        lower_to: Optional[int],
        show_open_web_app: bool,
    ):
        super().__init__(
            parent,
            title="Not enough credits for this run",
            style=wx.DEFAULT_DIALOG_STYLE,
        )
        self._lower_to = lower_to
        self.create_ui(short_by_text, server_message, show_open_web_app)
        self.EnableLayoutAdaptation(True)

    def create_ui(self, short_by_text, server_message, show_open_web_app):
        panel = wx.Panel(self)
        panel_sizer = wx.BoxSizer(wx.VERTICAL)

        lines = []
        if short_by_text:
            lines.append(f"{short_by_text}.")
        if server_message:
            lines.append(server_message)
        for index, text in enumerate(lines):
            message = wx.StaticText(panel, label="")
            # The server's text: an "&" in it is a character, not a mnemonic.
            message.SetLabelText(text)
            message.Wrap(MESSAGE_WRAP)
            top = wx.TOP if index == 0 else 0
            panel_sizer.Add(message, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | top, 20)

        button_sizer = wx.BoxSizer(wx.HORIZONTAL)
        button_sizer.AddStretchSpacer()

        cancel_btn = wx.Button(panel, wx.ID_CANCEL, label="Cancel")
        cancel_btn.Bind(wx.EVT_BUTTON, self.on_cancel)
        button_sizer.Add(cancel_btn, 0, wx.ALL, 5)

        if self._lower_to is not None:
            lower_btn = wx.Button(
                panel, ID_LOWER_BUDGET, label=formats.lower_budget_text(self._lower_to)
            )
            lower_btn.Bind(wx.EVT_BUTTON, self.on_lower_budget)
            button_sizer.Add(lower_btn, 0, wx.ALL, 5)

        if show_open_web_app:
            web_app_btn = wx.Button(panel, label="Open DeepPCB web app")
            web_app_btn.Bind(wx.EVT_BUTTON, self.on_open_web_app)
            button_sizer.Add(web_app_btn, 0, wx.ALL, 5)

        buy_credits_btn = wx.Button(panel, label="Buy credits")
        buy_credits_btn.Bind(wx.EVT_BUTTON, self.on_buy_credits)
        button_sizer.Add(buy_credits_btn, 0, wx.ALL, 5)

        panel_sizer.Add(button_sizer, 0, wx.ALL | wx.EXPAND, 10)

        panel.SetSizer(panel_sizer)
        panel.Layout()
        best_size = panel.GetBestSize()

        dialog_sizer = wx.BoxSizer(wx.VERTICAL)
        dialog_sizer.Add(panel, 1, wx.EXPAND | wx.ALL, 0)

        self.SetSizer(dialog_sizer)
        self.SetMinSize(best_size)
        self.Fit()
        self.Centre()

    def on_buy_credits(self, event):
        webbrowser.open(CREDITS_URL)
        self.EndModal(wx.ID_CANCEL)

    def on_open_web_app(self, event):
        # The home page: the web app asks for the Terms first (AC-2.3).
        webbrowser.open(BASE_URL)
        self.EndModal(wx.ID_CANCEL)

    def on_lower_budget(self, event):
        """Closes without starting the run; the panel sets the field (AC-2.4)."""
        self.EndModal(ID_LOWER_BUDGET)

    def on_cancel(self, event):
        self.EndModal(wx.ID_CANCEL)
