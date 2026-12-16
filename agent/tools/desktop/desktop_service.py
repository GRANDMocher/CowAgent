"""Cross-platform entry points for the desktop tool.

Only Windows is implemented at the moment (Win32 + DWM via ctypes, no extra
dependencies). ``DesktopTool.is_available()`` is False on other platforms, so
the tool is not offered to the model there. The helper functions below are kept
platform-neutral so they can be unit tested anywhere.
"""

import os
import sys
from typing import Any, Dict, List


class DesktopError(RuntimeError):
    """A recoverable desktop-tool failure (unknown window, region out of range...)."""


def path_within_workspace(executable: str, workspace_root: str) -> bool:
    """Whether a process executable lives under the Agent's workspace directory.

    The match is a directory containment check (case-insensitive on Windows,
    symlinks resolved where possible), never a string-prefix match, so
    ``/work/app2/foo.exe`` does not count as inside ``/work/app``.
    """
    if not executable or not workspace_root:
        return False
    try:
        exe = os.path.normcase(os.path.realpath(os.path.expanduser(str(executable))))
        root = os.path.normcase(os.path.realpath(os.path.expanduser(str(workspace_root))))
        if not exe or not root:
            return False
        return os.path.commonpath([exe, root]) == root
    except (OSError, ValueError):
        # Different drives (Windows) or malformed paths.
        return False


def validate_region(x: int, y: int, width: int, height: int,
                    window: Dict[str, Any]) -> Dict[str, int]:
    """Check a window-local screenshot region and return it as a clean dict.

    Coordinates are relative to the window's top-left corner (0, 0). The whole
    region must fit inside the window's pixel range; an out-of-range request
    fails with the allowed range spelled out so the model can correct itself.
    """
    if not all(isinstance(v, int) and not isinstance(v, bool)
               for v in (x, y, width, height)):
        raise DesktopError("x, y, width and height must be integer pixel values.")

    win_w = int(window.get("width") or 0)
    win_h = int(window.get("height") or 0)
    if win_w <= 0 or win_h <= 0:
        raise DesktopError("The window has no drawable pixel area.")

    window_id = window.get("id", "?")
    if width <= 0 or height <= 0:
        raise DesktopError(
            f"width and height must be positive; window {window_id}'s pixel range is "
            f"x in 0..{win_w}, y in 0..{win_h} ({win_w}x{win_h} px)."
        )
    if x < 0 or y < 0 or x + width > win_w or y + height > win_h:
        raise DesktopError(
            f"Requested region x={x}, y={y}, width={width}, height={height} is outside "
            f"window {window_id}'s pixel range: x in 0..{win_w}, y in 0..{win_h} "
            f"({win_w}x{win_h} px). Choose a region with x + width <= {win_w} "
            f"and y + height <= {win_h}."
        )
    return {"x": x, "y": y, "width": width, "height": height}


def list_windows(workspace_root: str) -> List[Dict[str, Any]]:
    """Visible windows whose executable lives under ``workspace_root``."""
    if sys.platform != "win32":
        raise DesktopError(
            "The desktop tool is only supported on Windows (no window backend for this platform)."
        )
    # Imported lazily: windows.py binds Win32 DLLs with ctypes.
    from agent.tools.desktop import windows as backend
    return backend.list_windows(workspace_root)


def capture_region(workspace_root: str, window_id: str,
                   x: int, y: int, width: int, height: int) -> Dict[str, Any]:
    """Capture a region inside one workspace window.

    Returns ``{"image": PIL.Image, "window": {...}, "region": {...}}``. The
    capture is always bounded to the chosen window, never the whole screen.
    """
    if sys.platform != "win32":
        raise DesktopError(
            "The desktop tool is only supported on Windows (no window backend for this platform)."
        )
    from agent.tools.desktop import windows as backend
    return backend.capture_region(workspace_root, window_id, x, y, width, height)
