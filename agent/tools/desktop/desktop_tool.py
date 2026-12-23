"""Desktop tool - inspect and screenshot GUI windows of workspace programs.

Unlike the browser tool (which drives a page through Playwright), this targets
ordinary desktop applications started from the Agent's current workspace. It
never takes a full-screen screenshot: ``list_windows`` reports each matching
window's pixel rectangle, and ``screenshot`` captures only the window-local
region the Agent picks inside it.
"""

import os
import sys
import uuid
from typing import Any, Dict

from agent.tools.base_tool import BaseTool, ToolResult, _as_int
from agent.tools.desktop import desktop_service
from common.log import logger


class DesktopTool(BaseTool):
    """List workspace GUI windows and capture a pixel region inside one."""

    name: str = "desktop"
    description: str = (
        "Inspect desktop GUI windows of programs running from the current workspace "
        "(e.g. a local .exe you launched to test a UI). Actions: list_windows, screenshot.\n\n"
        "- list_windows: list visible windows whose executable is under the workspace. "
        "Each entry gives the window id, title, executable and its screen pixel range "
        "(left, top, width, height).\n"
        "- screenshot: capture a pixel region inside one of those windows. Pass window "
        "(the id from list_windows) and x, y, width, height as integer pixels relative "
        "to the window's top-left corner (0, 0). The region must fit inside the window's "
        "width and height; an out-of-range request fails and reports the allowed range.\n\n"
        "Workflow: call list_windows first to see the window and its pixel range, then "
        "screenshot a region within that window. Screenshots are never full-screen - "
        "they are bounded to the chosen window and region. The saved PNG path is "
        "returned and the screenshot is attached to you directly when the model "
        "supports image input; otherwise use the vision tool with that path "
        "(or send it to the user). If a window "
        "is missing, the program may not be running, its window may be minimized, or its "
        "executable may live outside the workspace."
    )

    params: dict = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "description": "The desktop action to perform: list_windows or screenshot.",
                "enum": ["list_windows", "screenshot"],
            },
            "window": {
                "type": "string",
                "description": ("Window id returned by list_windows (for 'screenshot')."),
            },
            "x": {
                "type": "integer",
                "description": (
                    "Left pixel offset from the window's top-left corner (for 'screenshot'); "
                    "0 <= x, and x + width must not exceed the window width from list_windows."
                ),
            },
            "y": {
                "type": "integer",
                "description": (
                    "Top pixel offset from the window's top-left corner (for 'screenshot'); "
                    "0 <= y, and y + height must not exceed the window height from list_windows."
                ),
            },
            "width": {
                "type": "integer",
                "description": (
                    "Width in pixels of the region to capture (for 'screenshot'); must be "
                    "positive and fit inside the window."
                ),
            },
            "height": {
                "type": "integer",
                "description": (
                    "Height in pixels of the region to capture (for 'screenshot'); must be "
                    "positive and fit inside the window."
                ),
            },
        },
        "required": ["action"],
    }

    def __init__(self, config: dict = None):
        self.config = config or {}
        self.cwd = self.config.get("cwd", os.getcwd())

    @staticmethod
    def is_available() -> bool:
        """Only offered on Windows desktops."""
        return sys.platform == "win32"

    def _workspace_root(self) -> str:
        return os.path.abspath(os.path.expanduser(self.cwd or os.getcwd()))

    def execute(self, args: Dict[str, Any]) -> ToolResult:
        args = args or {}
        action = str(args.get("action") or "").strip().lower()
        if action == "list_windows":
            return self._list_windows()
        if action == "screenshot":
            return self._screenshot(args)
        return ToolResult.fail("Error: unknown action. Use 'list_windows' or 'screenshot'.")

    def _list_windows(self) -> ToolResult:
        root = self._workspace_root()
        if not os.path.isdir(root):
            return ToolResult.fail(f"Error: workspace directory not found: {root}")
        try:
            windows = desktop_service.list_windows(root)
        except desktop_service.DesktopError as e:
            return ToolResult.fail(f"Error: {e}")
        except Exception as e:
            logger.warning(f"[Desktop] list_windows failed: {e}")
            return ToolResult.fail(f"Error listing desktop windows: {e}")

        payload: Dict[str, Any] = {"workspace": root, "windows": windows}
        if not windows:
            payload["notice"] = (
                f"No visible window found for a program whose executable is under {root}. "
                "Start the program from this workspace and make sure its window is not minimized."
            )
        return ToolResult.success(payload)

    def _screenshot(self, args: Dict[str, Any]) -> ToolResult:
        root = self._workspace_root()
        if not os.path.isdir(root):
            return ToolResult.fail(f"Error: workspace directory not found: {root}")

        raw_window = args.get("window")
        if raw_window is None or not str(raw_window).strip():
            return ToolResult.fail(
                "Error: 'window' is required for screenshot; call list_windows first and pass its id."
            )

        values: Dict[str, int] = {}
        for key in ("x", "y", "width", "height"):
            value = _as_int(args.get(key))
            if value is None:
                return ToolResult.fail(
                    f"Error: '{key}' must be an integer pixel value for screenshot "
                    "(window-local coordinates); call list_windows for the window's pixel range."
                )
            values[key] = value

        try:
            shot = desktop_service.capture_region(
                root,
                str(raw_window).strip(),
                values["x"],
                values["y"],
                values["width"],
                values["height"],
            )
        except desktop_service.DesktopError as e:
            return ToolResult.fail(f"Error: {e}")
        except Exception as e:
            logger.warning(f"[Desktop] screenshot failed: {e}")
            return ToolResult.fail(f"Error capturing desktop window: {e}")

        image = shot["image"]
        tmp_dir = os.path.join(root, "tmp")
        os.makedirs(tmp_dir, exist_ok=True)
        path = os.path.join(tmp_dir, f"desktop_{uuid.uuid4().hex[:8]}.png")
        try:
            image.save(path, "PNG")
        except Exception as e:
            return ToolResult.fail(f"Error saving screenshot: {e}")

        window = shot["window"]
        region = shot["region"]
        message = (
            f"Screenshot saved to: {path}\n"
            f"Window {window['id']} ({window.get('title') or 'untitled'}) "
            f"at screen ({window['left']}, {window['top']}), size "
            f"{window['width']}x{window['height']} px; captured window-local region "
            f"x={region['x']}, y={region['y']}, "
            f"{region['width']}x{region['height']} px."
        )
        return ToolResult.success(
            {
                "path": path,
                "window": window,
                "region": region,
                "width": image.size[0],
                "height": image.size[1],
                "message": message,
            },
            ext_data={"images": [path]},
        )
