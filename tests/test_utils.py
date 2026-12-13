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

"""utils.py's solution download and render, on a fake pcbnew and a fake board."""

import os
import shutil
import sys
import tempfile
import types
import unittest

from package_loader import ROOT_PACKAGE, load_package_module


class FakeItem:
    """A track, via or footprint: records every Set call."""

    def __init__(self, *args):
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("Set"):
            return lambda *args: self.calls.append((name, args))
        if name.startswith("Get"):
            return lambda: None
        raise AttributeError(name)


class FakeFootprint(FakeItem):
    def __init__(self, uuid):
        super().__init__()
        self.m_Uuid = types.SimpleNamespace(AsString=lambda: uuid)


class FakeBoard:
    def __init__(self, tracks, footprints, bad_layers=()):
        self.tracks = list(tracks)
        self.footprints = list(footprints)
        self.bad_layers = bad_layers
        self.removed = []
        self.added = []

    def GetTracks(self):
        return list(self.tracks)

    def GetFootprints(self):
        return list(self.footprints)

    def GetLayerID(self, name):
        if name in self.bad_layers:
            raise KeyError(name)
        return {"F.Cu": 0, "B.Cu": 31}.get(name, -1)

    def FindNet(self, code):
        return ("net", code)

    def GetNetsByName(self):
        return []

    def RemoveNative(self, track):
        self.removed.append(track)
        self.tracks.remove(track)

    def Add(self, track):
        self.added.append(track)
        self.tracks.append(track)


fake_pcbnew = types.ModuleType("pcbnew")
fake_pcbnew.board = None
fake_pcbnew.refreshes = []
fake_pcbnew.GetBoard = lambda: fake_pcbnew.board
fake_pcbnew.Refresh = lambda: fake_pcbnew.refreshes.append(True)
fake_pcbnew.PCB_TRACK = FakeItem
fake_pcbnew.PCB_ARC = FakeItem
fake_pcbnew.PCB_VIA = FakeItem
fake_pcbnew.VECTOR2I = lambda x, y: (x, y)
fake_pcbnew.FromMM = lambda mm: round(mm * 1000000)
fake_pcbnew.EDA_ANGLE = lambda degrees, unit: ("angle", degrees)
fake_pcbnew.DEGREES_T = "degrees"
fake_pcbnew.UNDEFINED_LAYER = -1


def _load_utils():
    """Load utils.py with the fake pcbnew and with wx blocked, so an `import
    wx` fails the load. utils imports DeepPCBClient from helpers for its
    annotations only; a stand-in holds it, so the client's imports stay out.
    """
    helpers_name = ROOT_PACKAGE + ".helpers"
    helpers = types.ModuleType(helpers_name)
    helpers.__path__ = []
    helpers.DeepPCBClient = object
    stand_ins = {"pcbnew": fake_pcbnew, "wx": None, helpers_name: helpers}
    saved = {name: sys.modules.get(name) for name in stand_ins}
    sys.modules.update(stand_ins)
    try:
        return load_package_module("utils")
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


utils = _load_utils()

# KiCad 8 writes each closing parenthesis on its own line.
SOLUTION = """(kicad_pcb
\t(footprint "R_0603"
\t\t(layer "{footprint_layer}")
\t\t(uuid "fp-1")
\t\t(at 10 20 90)
\t\t(property "Reference" "R1"
\t\t)
\t)
\t(segment
\t\t(start 0 0)
\t\t(end 1 1)
\t\t(width 0.25)
\t\t(layer "F.Cu")
\t\t(net 1)
\t)
\t(segment
\t\t(start 1 1)
\t\t(end 2 2)
\t\t(width 0.25)
\t\t(layer "{second_track_layer}")
\t\t(net 1)
\t)
)
"""


class DownloadAndSaveBoardTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory)

    def download(self, response, path):
        client = types.SimpleNamespace(download_board=lambda **kwargs: response)
        return utils.download_and_save_board(client, "board-1", 7, path)

    def test_failed_download_returns_the_error(self):
        # Story AC, NFH-3 (review C-1): a tick runs the download on its
        # worker thread, so a failure comes back for the panel to show and
        # opens no dialog; utils loads with wx blocked.
        path = os.path.join(self.directory, "solution_0007.kicad_pcb")
        response = types.SimpleNamespace(
            success=False, status=502, error="Bad gateway", content=""
        )
        self.assertEqual(
            self.download(response, path),
            {"success": False, "status": 502, "error": "Download failed: Bad gateway"},
        )
        self.assertFalse(os.path.exists(path))

    def test_failed_save_returns_the_error(self):
        # Review C-1: the save half reports through the result too.
        response = types.SimpleNamespace(
            success=True, status=200, error=None, content="(kicad_pcb)"
        )
        # A folder where the file should go makes open() fail.
        result = self.download(response, self.directory)
        self.assertFalse(result["success"])
        self.assertTrue(result["error"].startswith("Failed to save file: "))


class LoadAndRenderBoardTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        self.path = os.path.join(directory, "solution_0004.kicad_pcb")
        self.old_track = FakeItem()
        self.footprint = FakeFootprint("fp-1")
        fake_pcbnew.refreshes.clear()

    def render(self, footprint_layer="F.Cu", second_track_layer="B.Cu", bad_layers=()):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(
                SOLUTION.format(
                    footprint_layer=footprint_layer,
                    second_track_layer=second_track_layer,
                )
            )
        board = FakeBoard([self.old_track], [self.footprint], bad_layers)
        fake_pcbnew.board = board
        utils.load_and_render_board(self.path)
        return board

    def assert_untouched(self):
        board = fake_pcbnew.board
        self.assertEqual(board.tracks, [self.old_track])
        self.assertEqual(board.removed, [])
        self.assertEqual(board.added, [])
        self.assertEqual(self.footprint.calls, [])
        self.assertEqual(fake_pcbnew.refreshes, [])

    def test_solution_replaces_tracks_and_moves_footprints(self):
        board = self.render()
        self.assertEqual(board.removed, [self.old_track])
        self.assertEqual(len(board.added), 2)
        self.assertEqual(board.tracks, board.added)
        self.assertEqual(
            self.footprint.calls,
            [
                ("SetPosition", ((10000000, 20000000),)),
                ("SetOrientation", (("angle", 90.0),)),
                ("SetLayer", (0,)),
            ],
        )
        self.assertEqual(fake_pcbnew.refreshes, [True])

    def test_track_that_cannot_be_built_leaves_the_board_as_it_was(self):
        # Review C-3: the second track fails to build. The render raises
        # before the first change, so the pending solution line it leads to
        # offers a board that holds the user's tracks.
        with self.assertRaises(ValueError) as raised:
            self.render(second_track_layer="Bad.Cu", bad_layers=("Bad.Cu",))
        self.assertIn("track 2 of 2", str(raised.exception))
        self.assert_untouched()

    def test_footprint_that_cannot_be_read_leaves_the_board_as_it_was(self):
        # Review C-3: footprint data is checked before any change too.
        with self.assertRaises(KeyError):
            self.render(footprint_layer="Bad.Cu", bad_layers=("Bad.Cu",))
        self.assert_untouched()


if __name__ == "__main__":
    unittest.main()
