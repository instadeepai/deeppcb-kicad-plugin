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

"""Which board reads may repaint the Status panel's card.

Two readers feed the card: the panel's own reads on workers (open, Refresh,
after Start, after Stop, after a key change) and the SolutionSync tick. Their
answers land in any order, so every read takes a stamp when it goes out, and
an answer stamped before the newest applied one never repaints the card.

Standard library only, so the tests load it without wx.
"""

import itertools
import threading
from typing import NamedTuple, Optional, Tuple

_stamps = itertools.count(1)
_stamps_lock = threading.Lock()


def next_read_stamp() -> int:
    """The stamp for a read about to go out; later reads get higher stamps.

    Both readers take their stamps here, from any thread, so a panel read and
    a tick order by when each went out.
    """
    with _stamps_lock:
        return next(_stamps)


class PanelRead(NamedTuple):
    stamp: int
    api_key: Optional[str]
    report_errors: bool


class BoardReadGate:
    """The panel's read bookkeeping. Runs on the UI thread only."""

    def __init__(self):
        self._applied_stamp = 0
        self._in_flight = 0
        self._first_applied = False
        self._report_owed = False

    @property
    def in_flight(self) -> int:
        """Panel reads whose answer has not landed yet."""
        return self._in_flight

    @property
    def first_applied(self) -> bool:
        """Whether a panel read's answer has repainted the card.

        Until then no answer has set the sync's baseline, so a tick would
        offer the revision already on the canvas.
        """
        return self._first_applied

    def begin(self, api_key: Optional[str], report_errors: bool = False) -> PanelRead:
        self._in_flight += 1
        return PanelRead(next_read_stamp(), api_key, report_errors)

    def finish(self, read: PanelRead, current_key: Optional[str]) -> Tuple[bool, bool]:
        """`(apply, report)` for a panel read's answer.

        Call it for every answer, a closed panel's included, so the in-flight
        count drops. `apply` when the read used the current key and no newer
        read has applied; `report` when its failure should open a modal.
        """
        self._in_flight -= 1
        apply = read.api_key == current_key and self._take_newest(read.stamp)
        report = False
        if apply:
            self._first_applied = True
            report = read.report_errors or self._report_owed
            self._report_owed = False
        if not self._in_flight:
            # No read is left to answer the click that asked for a report.
            self._report_owed = False
        return apply, report

    def accept_tick(self, stamp: int) -> bool:
        """Whether a tick's answer may repaint the card."""
        return self._take_newest(stamp)

    def owe_report(self) -> None:
        """A Refresh click while a read is in flight starts no read; the next
        answer that applies reports its failure instead."""
        self._report_owed = True

    def _take_newest(self, stamp: int) -> bool:
        if stamp <= self._applied_stamp:
            return False
        self._applied_stamp = stamp
        return True
