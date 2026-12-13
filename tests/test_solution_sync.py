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
import unittest
from unittest import mock

from package_loader import load_package_module

sync_module = load_package_module("helpers.solution_sync")
contracts = load_package_module("helpers.contracts")
gate_module = load_package_module("helpers.board_read_gate")


def board_response(status, revisions):
    workflow = {
        "jobType": "Routing",
        "startedOn": "2026-12-13T10:00:00.1234567Z",
        "revisions": [
            {
                "revisionNumber": n,
                "result": {"createdOn": f"2026-12-13T10:0{n}:00Z"},
            }
            for n in revisions
        ],
    }
    text = json.dumps(
        {
            "boardStatus": status,
            "boardPId": "p1",
            "workflow": workflow,
            "workflows": [workflow],
        }
    )
    return contracts.BoardStatusResponse(
        status=200,
        success=True,
        board=contracts.DeepPCBBoard.from_dict(contracts.parse_json(text)),
        raw_response=text,
    )


class FakeClient:
    def __init__(self, response):
        self.response = response

    def check_board_status(self, board_id):
        return self.response


class StampingClient(FakeClient):
    """Takes a stamp while the read is out, as a panel read started then would."""

    def check_board_status(self, board_id):
        self.stamp_during_read = gate_module.next_read_stamp()
        return self.response


class Recorder:
    """Stands in for the panel; the sink runs each post at once."""

    def __init__(self, response, client=None):
        self.posts = []
        self.sync = sync_module.SolutionSync(
            client or FakeClient(response),
            "board-1",
            "proj",
            "unused-directory",
            on_status=lambda *args: self.posts.append(("status",) + args),
            on_render=lambda *args: self.posts.append(("render",) + args),
            on_solution_available=lambda *args: self.posts.append(("offer",) + args),
            ui_sink=lambda callback, *args: callback(*args),
        )

    def kinds(self):
        return [post[0] for post in self.posts]


class NoBaselineTickTest(unittest.TestCase):
    def test_tick_without_baseline_offers_nothing(self):
        # Story 1 AC: after an offline open no answer has set the baseline;
        # the first tick, inside a Cooper turn's window too, posts the board
        # only, so the revision already on the canvas is never offered.
        recorder = Recorder(board_response("Stopped", (0, 1, 2)))
        recorder.sync.bump_window()
        recorder.sync.tick()
        self.assertEqual(recorder.kinds(), ["status"])

    def test_tick_after_baseline_offers_a_newer_revision(self):
        # Story 1 AC: once an answer set the baseline, a newer revision is
        # offered as before.
        recorder = Recorder(board_response("Stopped", (0, 1, 2)))
        recorder.sync.set_baseline(board_response("Stopped", (0, 1)).board)
        recorder.sync.tick()
        self.assertEqual(recorder.kinds(), ["status", "offer"])
        self.assertEqual(recorder.posts[1][1], 2)

    def test_tick_after_baseline_on_the_latest_offers_nothing(self):
        # Story 1 AC: the revision the baseline holds is not new.
        response = board_response("Stopped", (0, 1, 2))
        recorder = Recorder(response)
        recorder.sync.set_baseline(response.board)
        recorder.sync.tick()
        self.assertEqual(recorder.kinds(), ["status"])


class BaselineTest(unittest.TestCase):
    def test_running_board_polls_fast_from_open(self):
        # FR-4, story AC: the open read's board seeds the sync, so a running
        # board polls every 5 s from the first interval, not after a 60 s
        # first tick.
        for status in ("Running", "ReceivingRevisions", "Starting"):
            with self.subTest(status=status):
                response = board_response(status, (0, 1))
                recorder = Recorder(response)
                self.assertEqual(
                    recorder.sync.poll_interval_seconds(),
                    sync_module.IDLE_POLL_INTERVAL_SECONDS,
                )
                recorder.sync.set_baseline(response.board)
                self.assertIs(recorder.sync.board, response.board)
                self.assertEqual(
                    recorder.sync.poll_interval_seconds(),
                    sync_module.ACTIVE_POLL_INTERVAL_SECONDS,
                )
                self.assertEqual(recorder.sync.handled.revision_number, 1)

    def test_finished_board_stays_idle(self):
        # FR-4: a finished board keeps the 60 s interval, and the baseline
        # opens no auto-render window (it is not bump_window).
        response = board_response("Stopped", (0, 1))
        recorder = Recorder(response)
        recorder.sync.set_baseline(response.board)
        self.assertEqual(
            recorder.sync.poll_interval_seconds(),
            sync_module.IDLE_POLL_INTERVAL_SECONDS,
        )
        self.assertFalse(recorder.sync.auto_render_allowed())

    def test_board_with_no_revision(self):
        # Story 1 AC: a board with no revision still sets the baseline, and
        # its first revision counts as new (review C-5: the tick proves it).
        opened = board_response("Running", ())
        recorder = Recorder(board_response("Stopped", (1,)))
        recorder.sync.set_baseline(opened.board)
        self.assertTrue(recorder.sync.baseline_set)
        self.assertIsNone(recorder.sync.handled)
        recorder.sync.tick()
        self.assertEqual(recorder.kinds(), ["status", "offer"])
        self.assertEqual(recorder.posts[1][1], 1)


class StopRequestedPollTest(unittest.TestCase):
    def test_stop_requested_polls_fast_without_auto_render(self):
        # AC-3.9: while the board is StopRequested the panel refreshes at its
        # active rate; a stopped run never renders a revision unasked.
        response = board_response("StopRequested", (0, 1))
        recorder = Recorder(response)
        recorder.sync.set_baseline(response.board)
        self.assertEqual(
            recorder.sync.poll_interval_seconds(),
            sync_module.ACTIVE_POLL_INTERVAL_SECONDS,
        )
        self.assertFalse(recorder.sync.auto_render_allowed())

    def test_stop_requested_tick_shortens_the_idle_wait(self):
        # AC-3.9 (story 5 review C-2): a tick that brings StopRequested to a
        # board seeded idle makes the next wait 5 s, not 60 s.
        idle = board_response("Stopped", (0,))
        sync = Recorder(board_response("StopRequested", (0,))).sync
        sync.set_baseline(idle.board)
        self.assertEqual(
            sync.poll_interval_seconds(), sync_module.IDLE_POLL_INTERVAL_SECONDS
        )
        sync.tick()
        self.assertEqual(
            sync.poll_interval_seconds(), sync_module.ACTIVE_POLL_INTERVAL_SECONDS
        )


class FailedDownloadTest(unittest.TestCase):
    def test_failed_download_reaches_the_panel(self):
        # Story AC, NFH-3 (review C-1): the tick claims a revision it may
        # render, and its download fails. The failure goes to the panel's
        # render callback, which offers the revision with no modal, instead
        # of leaving it claimed and never offered.
        recorder = Recorder(board_response("Running", (0, 1, 2)))
        recorder.sync.set_baseline(board_response("Running", (0, 1)).board)
        failure = {"success": False, "status": 502, "error": "Download failed: "}
        recorder.sync.download = lambda revision_number: failure
        recorder.sync.tick()
        self.assertEqual(recorder.kinds(), ["status", "render"])
        _kind, revision, result = recorder.posts[1]
        self.assertEqual(revision.revision_number, 2)
        self.assertIs(result, failure)
        self.assertEqual(recorder.sync.handled.revision_number, 2)


class FakeClock:
    """Stands in for solution_sync's time module. sleep() moves the clock and
    runs each (second, action) event the clock reaches, in order."""

    def __init__(self, events=()):
        self.start = 1000.0
        self.now = self.start
        self.events = list(events)

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        while self.events and self.start + self.events[0][0] <= self.now:
            self.events.pop(0)[1]()


class LoopTest(unittest.TestCase):
    def first_tick(self, events):
        """Seconds from the loop's start to its first tick, on a Pending
        board seeded at open (the idle 60 s rate)."""
        response = board_response("Pending", (0,))
        recorder = Recorder(response)
        sync = recorder.sync
        sync.set_baseline(response.board)
        clock = FakeClock((second, getattr(sync, name)) for second, name in events)
        ticks = []
        sync.tick = lambda: ticks.append(clock.now - clock.start)
        sync._is_cancelled = lambda: bool(ticks)
        with mock.patch.object(sync_module, "time", clock):
            sync._loop()
        return ticks[0]

    def test_idle_board_waits_the_idle_interval(self):
        self.assertEqual(self.first_tick(()), sync_module.IDLE_POLL_INTERVAL_SECONDS)

    def test_bump_shortens_the_wait_under_way(self):
        # Story Objective, AC-3.5, FR-4 (review C-2): Start Routing or a
        # Cooper turn bumps the window 5 s into the idle wait; the next tick
        # comes within 5 s, not at 60 s.
        self.assertLessEqual(self.first_tick([(5, "bump_window")]), 10)

    def test_slow_tick_still_waits_the_interval(self):
        # FR-4 (story 5 verification): each wait counts from the end of the
        # last tick, as v1.3.0's did. A running board's read that takes 30 s
        # (a dead network waits out the request timeout) is followed by the
        # 5 s wait, not by the next read at once.
        response = board_response("Running", (0,))
        sync = Recorder(response).sync
        sync.set_baseline(response.board)
        clock = FakeClock()
        ticks = []

        def slow_tick():
            ticks.append(clock.now - clock.start)
            clock.now += 30

        sync.tick = slow_tick
        sync._is_cancelled = lambda: len(ticks) >= 2
        with mock.patch.object(sync_module, "time", clock):
            sync._loop()
        self.assertEqual(ticks, [5, 40])


class TickStampTest(unittest.TestCase):
    def test_tick_posts_the_stamp_taken_before_its_read(self):
        # Story 1 AC: the panel orders a tick's answer against its own reads
        # by this stamp, so it must be taken before the read goes out: a
        # panel read that starts while the tick's read is out stamps higher.
        client = StampingClient(board_response("Stopped", (0,)))
        recorder = Recorder(client.response, client)
        before = gate_module.next_read_stamp()
        recorder.sync.tick()
        kind, _response, stamp = recorder.posts[0]
        self.assertEqual(kind, "status")
        self.assertLess(before, stamp)
        self.assertLess(stamp, client.stamp_during_read)


if __name__ == "__main__":
    unittest.main()
