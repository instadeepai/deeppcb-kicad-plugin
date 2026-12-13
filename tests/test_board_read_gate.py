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

"""The Status panel's read rules (NFH-3 and story 1's panel criteria)."""

import threading
import unittest

from module_loader import load

gate_module = load("helpers/board_read_gate.py", "board_read_gate")
BoardReadGate = gate_module.BoardReadGate
next_read_stamp = gate_module.next_read_stamp


class NextReadStampTest(unittest.TestCase):
    def test_stamps_increase_across_threads(self):
        # NFH-3: panel reads stamp on the UI thread and ticks on workers; no
        # two reads share a stamp, and a later read gets a higher one.
        stamps = []
        lock = threading.Lock()

        def take():
            for _ in range(200):
                stamp = next_read_stamp()
                with lock:
                    stamps.append(stamp)

        threads = [threading.Thread(target=take) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(set(stamps)), 800)
        self.assertLess(max(stamps), next_read_stamp())


class PanelReadTest(unittest.TestCase):
    def test_newest_read_wins(self):
        # Story 1 AC: an answer older than the newest applied panel read never
        # repaints the card.
        gate = BoardReadGate()
        older = gate.begin("key-1")
        newer = gate.begin("key-1")
        self.assertEqual(gate.finish(newer, "key-1"), (True, False))
        self.assertEqual(gate.finish(older, "key-1"), (False, False))

    def test_answers_in_order_all_apply(self):
        # NFH-3: answers that land in the order they went out each repaint.
        gate = BoardReadGate()
        first = gate.begin("key-1")
        second = gate.begin("key-1")
        self.assertTrue(gate.finish(first, "key-1")[0])
        self.assertTrue(gate.finish(second, "key-1")[0])

    def test_old_key_answer_is_dropped(self):
        # Story 1 AC, R-12: an answer read with an old API key never repaints
        # the card, and the read after the key change still applies.
        gate = BoardReadGate()
        old_key = gate.begin("key-1")
        new_key = gate.begin("key-2")
        self.assertEqual(gate.finish(old_key, "key-2"), (False, False))
        self.assertEqual(gate.finish(new_key, "key-2"), (True, False))

    def test_in_flight_counts_every_answer(self):
        # Story 1 AC: Refresh starts no read while a panel read is in flight;
        # a dropped answer still lands, so the count returns to 0.
        gate = BoardReadGate()
        old_key = gate.begin("key-1")
        new_key = gate.begin("key-2")
        self.assertEqual(gate.in_flight, 2)
        gate.finish(old_key, "key-2")
        self.assertEqual(gate.in_flight, 1)
        gate.finish(new_key, "key-2")
        self.assertEqual(gate.in_flight, 0)

    def test_dropped_first_answer_is_not_first_applied(self):
        # Story 1 AC: a Cooper turn before the first board read lands only
        # bumps the poll window. An answer dropped for an old key sets no
        # baseline, so it keeps the guard closed.
        gate = BoardReadGate()
        open_read = gate.begin("key-1")
        key_change_read = gate.begin("key-2")
        gate.finish(open_read, "key-2")
        self.assertFalse(gate.first_applied)
        gate.finish(key_change_read, "key-2")
        self.assertTrue(gate.first_applied)

    def test_failed_answer_applies(self):
        # Story 1 AC: a panel opened offline still fills once the network
        # returns; the gate never looks at the answer, so a failure applies,
        # shows "Unavailable" and starts the sync.
        gate = BoardReadGate()
        open_read = gate.begin("key-1")
        self.assertEqual(gate.finish(open_read, "key-1"), (True, False))
        self.assertTrue(gate.first_applied)


class TickReadTest(unittest.TestCase):
    def test_tick_older_than_applied_panel_read_is_dropped(self):
        # Story 1 AC: a tick that went out before the after-Stop read and
        # lands after it never repaints the card with the pre-Stop board.
        gate = BoardReadGate()
        tick_stamp = next_read_stamp()
        after_stop = gate.begin("key-1")
        gate.finish(after_stop, "key-1")
        self.assertFalse(gate.accept_tick(tick_stamp))

    def test_panel_read_older_than_applied_tick_is_dropped(self):
        # Story 1 AC: a panel read the session retried lands after a tick
        # that went out later; the older snapshot never repaints the card.
        gate = BoardReadGate()
        after_stop = gate.begin("key-1")
        self.assertTrue(gate.accept_tick(next_read_stamp()))
        self.assertEqual(gate.finish(after_stop, "key-1"), (False, False))

    def test_newer_tick_applies(self):
        # NFH-3: the tick keeps the card current between panel reads.
        gate = BoardReadGate()
        gate.finish(gate.begin("key-1"), "key-1")
        self.assertTrue(gate.accept_tick(next_read_stamp()))
        self.assertTrue(gate.accept_tick(next_read_stamp()))


class RefreshReportTest(unittest.TestCase):
    def test_refresh_reports_its_own_failure(self):
        # NFH-3: Refresh is a user action, so its failure opens a modal.
        gate = BoardReadGate()
        refresh = gate.begin("key-1", report_errors=True)
        self.assertEqual(gate.finish(refresh, "key-1"), (True, True))

    def test_click_during_an_automatic_read_reports_once(self):
        # Story 1 AC: Refresh starts no read while one is in flight. The click
        # makes the read in flight report its failure, once.
        gate = BoardReadGate()
        open_read = gate.begin("key-1")
        gate.owe_report()
        gate.owe_report()
        self.assertEqual(gate.finish(open_read, "key-1"), (True, True))
        later = gate.begin("key-1")
        self.assertEqual(gate.finish(later, "key-1"), (True, False))

    def test_owed_report_goes_to_the_answer_that_applies(self):
        # Story 1 AC: the old-key answer is dropped, so the key-change read
        # that applies carries the report.
        gate = BoardReadGate()
        old_key = gate.begin("key-1")
        new_key = gate.begin("key-2")
        gate.owe_report()
        self.assertEqual(gate.finish(old_key, "key-2"), (False, False))
        self.assertEqual(gate.finish(new_key, "key-2"), (True, True))

    def test_owed_report_lapses_with_no_read_left(self):
        # NFH-3: a report owed to a read that was dropped never reaches a later
        # automatic read, such as the one after Stop.
        gate = BoardReadGate()
        open_read = gate.begin("key-1")
        gate.owe_report()
        gate.finish(open_read, "key-2")
        after_stop = gate.begin("key-2")
        self.assertEqual(gate.finish(after_stop, "key-2"), (True, False))


if __name__ == "__main__":
    unittest.main()
