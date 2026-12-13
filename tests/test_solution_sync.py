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
        # its first revision counts as new.
        response = board_response("Running", ())
        recorder = Recorder(response)
        recorder.sync.set_baseline(response.board)
        self.assertTrue(recorder.sync.baseline_set)
        self.assertIsNone(recorder.sync.handled)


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
