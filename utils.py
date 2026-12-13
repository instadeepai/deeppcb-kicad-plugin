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

import os
import pcbnew
import time
from .helpers import DeepPCBClient


def download_and_save_board(
    client: DeepPCBClient, board_id: str, revision_number: int, output_filename: str
):
    """
    Download a board revision and save it to a file.

    Opens no dialog: a tick runs this on its worker thread, where wx allows no
    GUI call. The returned "error" reaches BoardStatusPanel._render_revision,
    which shows "Render Error" for Render Solution and the pending solution
    line for a background render (NFH-3, review C-1).

    Parameters:
        client: DeepPCBClient instance
        board_id: The unique identifier of the board
        revision_number: The revision number to download
        output_filename: Path to save the downloaded board
    """
    response = client.download_board(
        board_id=board_id, type="KicadFile", revision_number=revision_number
    )

    if response.success:
        try:
            output_dir = os.path.dirname(output_filename)
            if output_dir and not os.path.exists(output_dir):
                os.makedirs(output_dir, exist_ok=True)

            with open(output_filename, "w", encoding="utf-8") as f:
                f.write(response.content)

            print(f"Board downloaded successfully and saved as: {output_filename}")
            return {
                "success": True,
                "status": response.status,
                "file_path": os.path.abspath(output_filename),
                "message": "Board downloaded and saved successfully",
            }
        except Exception as e:
            return {
                "success": False,
                "status": response.status,
                "error": f"Failed to save file: {e}",
            }
    else:
        return {
            "success": False,
            "status": response.status,
            "error": f"Download failed: {response.error}",
        }


def create_track_from_dict(board, track_dict):
    """
    Create a pcbnew track object from a track dictionary.
    """
    try:
        track_type = track_dict.get("type")

        if track_type == "segment":
            track = pcbnew.PCB_TRACK(board)
            if "start" in track_dict:
                start = track_dict["start"]
                track.SetStart(
                    pcbnew.VECTOR2I(
                        pcbnew.FromMM(float(start["x"])),
                        pcbnew.FromMM(float(start["y"])),
                    )
                )
            if "end" in track_dict:
                end = track_dict["end"]
                track.SetEnd(
                    pcbnew.VECTOR2I(
                        pcbnew.FromMM(float(end["x"])), pcbnew.FromMM(float(end["y"]))
                    )
                )
            if "width" in track_dict:
                track.SetWidth(pcbnew.FromMM(float(track_dict["width"])))
            if "layer" in track_dict:
                layer_id = board.GetLayerID(track_dict["layer"])
                if layer_id != pcbnew.UNDEFINED_LAYER:
                    track.SetLayer(layer_id)
            if "net" in track_dict:
                net_code = track_dict["net"]
                net = board.FindNet(net_code)
                if not net:
                    for net_info in board.GetNetsByName():
                        if net_info.GetNetCode() == net_code:
                            net = net_info
                            break
                if net:
                    track.SetNet(net)
            return track

        elif track_type == "arc":
            track = pcbnew.PCB_ARC(board)
            if "start" in track_dict:
                start = track_dict["start"]
                track.SetStart(
                    pcbnew.VECTOR2I(
                        pcbnew.FromMM(float(start["x"])),
                        pcbnew.FromMM(float(start["y"])),
                    )
                )
            if "mid" in track_dict:
                mid = track_dict["mid"]
                track.SetMid(
                    pcbnew.VECTOR2I(
                        pcbnew.FromMM(float(mid["x"])), pcbnew.FromMM(float(mid["y"]))
                    )
                )
            if "end" in track_dict:
                end = track_dict["end"]
                track.SetEnd(
                    pcbnew.VECTOR2I(
                        pcbnew.FromMM(float(end["x"])), pcbnew.FromMM(float(end["y"]))
                    )
                )
            if "width" in track_dict:
                track.SetWidth(pcbnew.FromMM(float(track_dict["width"])))
            if "layer" in track_dict:
                layer_id = board.GetLayerID(track_dict["layer"])
                if layer_id != pcbnew.UNDEFINED_LAYER:
                    track.SetLayer(layer_id)
            if "net" in track_dict:
                net_code = track_dict["net"]
                net = board.FindNet(net_code)
                if not net:
                    for net_info in board.GetNetsByName():
                        if net_info.GetNetCode() == net_code:
                            net = net_info
                            break
                if net:
                    track.SetNet(net)
            return track

        elif track_type == "via":
            via = pcbnew.PCB_VIA(board)
            if "at" in track_dict:
                at = track_dict["at"]
                via.SetPosition(
                    pcbnew.VECTOR2I(
                        pcbnew.FromMM(float(at["x"])), pcbnew.FromMM(float(at["y"]))
                    )
                )
            if "size" in track_dict:
                via.SetWidth(pcbnew.FromMM(float(track_dict["size"])))
            if "drill" in track_dict:
                via.SetDrill(pcbnew.FromMM(float(track_dict["drill"])))
            if "layers" in track_dict:
                layers = track_dict["layers"]
                if len(layers) >= 2:
                    top_layer = board.GetLayerID(layers[0])
                    bottom_layer = board.GetLayerID(layers[-1])
                    if (
                        top_layer != pcbnew.UNDEFINED_LAYER
                        and bottom_layer != pcbnew.UNDEFINED_LAYER
                    ):
                        via.SetLayerPair(top_layer, bottom_layer)
            if "net" in track_dict:
                net_code = track_dict["net"]
                net = board.FindNet(net_code)
                if not net:
                    for net_info in board.GetNetsByName():
                        if net_info.GetNetCode() == net_code:
                            net = net_info
                            break
                if net:
                    via.SetNet(net)
            return via

    except Exception as e:
        print(f"Error creating track: {e}")
        return None

    return None


def plan_footprint_updates(board, footprint_dicts):
    """
    Match the solution's footprints to the board's by UUID (tstamp) and build
    each one's new position, orientation and layer. Changes nothing, so bad
    footprint data raises before the board is touched.

    Returns:
        tuple: (updates, not_found_list); each update is (footprint,
        position or None, orientation or None, layer id or None), for
        apply_footprint_updates
    """
    # Build a map of existing footprints by UUID (tstamp)
    existing_footprints = {}
    for footprint in board.GetFootprints():
        uuid = str(footprint.m_Uuid.AsString())
        existing_footprints[uuid] = footprint

    print(f"Found {len(existing_footprints)} footprints on current board")

    updates = []
    not_found = []

    for fp_dict in footprint_dicts:
        tstamp = fp_dict.get("tstamp")
        reference = fp_dict.get("reference", "Unknown")

        if not tstamp:
            print(
                f"Warning: Footprint {reference} without UUID/tstamp found in solution file, skipping"
            )
            continue

        tstamp_clean = str(tstamp).strip('"').strip("'")

        if tstamp_clean in existing_footprints:
            position = None
            if "at" in fp_dict:
                at = fp_dict["at"]
                position = pcbnew.VECTOR2I(
                    pcbnew.FromMM(float(at["x"])), pcbnew.FromMM(float(at["y"]))
                )

            orientation = None
            if "rotation" in fp_dict:
                rotation_degrees = float(fp_dict["rotation"])
                orientation = pcbnew.EDA_ANGLE(rotation_degrees, pcbnew.DEGREES_T)

            layer_id = None
            if "layer" in fp_dict:
                found_layer = board.GetLayerID(fp_dict["layer"])
                if found_layer != pcbnew.UNDEFINED_LAYER:
                    layer_id = found_layer

            updates.append(
                (existing_footprints[tstamp_clean], position, orientation, layer_id)
            )
        else:
            not_found.append(f"{reference} (UUID: {tstamp_clean[:8]}...)")

    return updates, not_found


def apply_footprint_updates(updates) -> None:
    """Move the footprints plan_footprint_updates matched."""
    for footprint, position, orientation, layer_id in updates:
        if position is not None:
            footprint.SetPosition(position)
        if orientation is not None:
            footprint.SetOrientation(orientation)
        if layer_id is not None:
            footprint.SetLayer(layer_id)


def _detach_track(board, track) -> None:
    """Take a track off the board without giving Python ownership of it.

    Remove() transfers the C++ object to its Python wrapper, so the track is
    destroyed once that wrapper is collected - while KiCad's view, undo stack
    and connectivity cache still point at it. The board handle degrades to a
    bare SWIG pointer soon after, and every later render fails with "No active
    board". RemoveNative() leaves ownership in C++; where it is missing,
    clearing thisown has the same effect.
    """
    remove_native = getattr(board, "RemoveNative", None)
    if remove_native is not None:
        remove_native(track)
        return
    board.Remove(track)
    try:
        track.thisown = False
    except Exception:
        pass


def load_and_render_board(solution_filename):
    """Load a solution file onto the open board.

    Raises on failure and opens no dialog: the caller
    (BoardStatusPanel._render_revision) shows "Render Error" for Render
    Solution and the pending solution line for a background render, which
    may never open a modal (NFH-3).
    """
    from .parser import (
        parse_sexp_string,
        extract_tracks_from_sexp,
        extract_footprints_from_sexp,
    )

    if not os.path.isfile(solution_filename):
        raise FileNotFoundError(f"File does not exist: {solution_filename}")

    board = pcbnew.GetBoard()
    if not board or not hasattr(board, "GetTracks"):
        raise RuntimeError(
            "No active board found. Please open your .kicad_pcb file in the PCB Editor."
        )

    with open(solution_filename, "r", encoding="utf-8") as f:
        file_content = f.read()

    parsed_data = parse_sexp_string(file_content)
    track_dicts = extract_tracks_from_sexp(parsed_data)
    footprint_dicts = extract_footprints_from_sexp(parsed_data)

    # Build every new track and footprint move before the first change, so a
    # solution that fails to load leaves the board as it was and the pending
    # solution line tells the truth; KiCad keeps no undo entry for these
    # edits (review C-3).
    new_tracks = []
    for index, track_dict in enumerate(track_dicts, start=1):
        track = create_track_from_dict(board, track_dict)
        if track is None:
            raise ValueError(
                f"Could not build track {index} of {len(track_dicts)} "
                "from the solution file"
            )
        new_tracks.append(track)
    footprint_updates, not_found = plan_footprint_updates(board, footprint_dicts)

    existing_tracks = list(board.GetTracks())
    for track in existing_tracks:
        _detach_track(board, track)

    # Add the tracks from the solution file
    for track in new_tracks:
        print(
            f"Track created: {track.GetStart()}, {track.GetEnd()}, {track.GetWidth()}, {track.GetLayer()}, {track.GetNet()}"
        )
        board.Add(track)

    print(f"Added {len(new_tracks)} tracks from solution file")

    # Update footprint positions and rotations
    apply_footprint_updates(footprint_updates)
    print(f"Updated {len(footprint_updates)} footprint positions from solution file")
    if not_found:
        print(
            f'Warning: {len(not_found)} footprints not found on current board: {", ".join(not_found)}'
        )

    # Refresh the display
    pcbnew.Refresh()


def poll_board_status(
    client: DeepPCBClient,
    board_id: str,
    expected_status: str,
    timeout: int = 10,
    poll_interval: int = 1,
):
    """
    Polls the board status repeatedly until it matches the expected status or timeout.

    Parameters:
        client: DeepPCBClient instance
        board_id: The unique identifier of the board to check
        expected_status: The expected board status to wait for (e.g., "Running", "Completed")
        timeout: Maximum time to wait in seconds (default: 10)
        poll_interval: Time between polls in seconds (default: 1)

    Returns:
        Dict containing:
            - success (bool): True if expected status was reached
            - status (int): HTTP status code of last response
            - board_status (str): The board status from the response
            - message (str): Status message
            - response (dict): Full board response if successful
    """
    start_time = time.time()
    last_response = None

    while time.time() - start_time < timeout:
        response = client.check_board_status(board_id)
        last_response = response

        if response.success and response.board:
            current_status = response.board.board_status

            if current_status == expected_status:
                return {
                    "success": True,
                    "status": response.status,
                    "board_status": current_status,
                    "message": f"Board status reached: {expected_status}",
                    "board": response.board,
                }

            time.sleep(poll_interval)
        else:
            time.sleep(poll_interval)

    if last_response and last_response.success and last_response.board:
        current_status = last_response.board.board_status
        return {
            "success": False,
            "status": last_response.status,
            "board_status": current_status,
            "message": f"Timeout: Expected '{expected_status}', got '{current_status}'",
            "timeout": True,
        }

    return {
        "success": False,
        "status": last_response.status if last_response else None,
        "board_status": None,
        "message": "Failed to get board status - timeout reached without successful response",
        "timeout": True,
    }
