"""Windows window enumeration and region capture for the desktop tool.

Uses only ctypes and Pillow, both already dependencies of the project. Windows
are listed from the Win32 API (with DWM's extended frame bounds giving the
visible pixel rectangle), and a screenshot is taken with ``PrintWindow`` so a
window can be captured even when another window covers it. When
``PrintWindow`` returns no usable pixels (some GPU/composited surfaces), it
falls back to a screen grab of just the requested window region - never a
full-screen capture.
"""

import ctypes
import os
from typing import Any, Dict, List, Optional, Tuple

from agent.tools.desktop.desktop_service import (
    DesktopError,
    path_within_workspace,
    validate_region,
)
from common.log import logger

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PW_RENDERFULLCONTENT = 0x00000002
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_BI_RGB = 0


class _BitmapInfoHeader(ctypes.Structure):
    """BITMAPINFOHEADER (the leading part of BITMAPINFO) for GetDIBits."""

    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _WinApi:
    """Lazily bound Win32 API functions with explicit argtypes/restypes.

    argtypes matter on 64-bit Windows: without them ctypes truncates 64-bit
    handles (HWND/HDC/HBITMAP) to C int.
    """

    def __init__(self):
        from ctypes import wintypes as wt

        self.wt = wt
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            self.dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        except OSError:
            self.dwmapi = None
        self._bind()

    def _bind(self) -> None:
        wt = self.wt
        u32, g32, k32 = self.user32, self.gdi32, self.kernel32

        self.enum_proc_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        u32.EnumWindows.argtypes = [self.enum_proc_type, wt.LPARAM]
        u32.EnumWindows.restype = wt.BOOL

        for fn in ("IsWindow", "IsWindowVisible", "IsIconic"):
            getattr(u32, fn).argtypes = [wt.HWND]
            getattr(u32, fn).restype = wt.BOOL

        u32.GetWindowTextLengthW.argtypes = [wt.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int

        u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        u32.GetWindowThreadProcessId.restype = wt.DWORD
        u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
        u32.GetWindowRect.restype = wt.BOOL

        u32.GetWindowDC.argtypes = [wt.HWND]
        u32.GetWindowDC.restype = wt.HDC
        u32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
        u32.ReleaseDC.restype = ctypes.c_int
        u32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
        u32.PrintWindow.restype = wt.BOOL

        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.OpenProcess.restype = wt.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)
        ]
        k32.QueryFullProcessImageNameW.restype = wt.BOOL
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL

        g32.CreateCompatibleDC.argtypes = [wt.HDC]
        g32.CreateCompatibleDC.restype = wt.HDC
        g32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
        g32.CreateCompatibleBitmap.restype = wt.HBITMAP
        g32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
        g32.SelectObject.restype = wt.HGDIOBJ
        g32.DeleteObject.argtypes = [wt.HGDIOBJ]
        g32.DeleteObject.restype = wt.BOOL
        g32.DeleteDC.argtypes = [wt.HDC]
        g32.DeleteDC.restype = wt.BOOL
        g32.GetDIBits.argtypes = [
            wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT,
            ctypes.c_void_p, ctypes.c_void_p, wt.UINT,
        ]
        g32.GetDIBits.restype = ctypes.c_int

        if self.dwmapi is not None:
            self.dwmapi.DwmGetWindowAttribute.argtypes = [
                wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD
            ]
            self.dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    # ------------------------------------------------------------------
    # Window inspection helpers
    # ------------------------------------------------------------------

    @staticmethod
    def as_int(value) -> int:
        if isinstance(value, int):
            return value
        if value is None:
            return 0
        try:
            return int(ctypes.cast(value, ctypes.c_void_p).value or 0)
        except Exception:
            return 0

    def window_title(self, hwnd: int) -> str:
        length = self.user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        self.user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value

    def process_executable(self, hwnd: int) -> str:
        pid = self.wt.DWORD(0)
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        handle = self.kernel32.OpenProcess(
            _PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value
        )
        if not handle:
            return ""
        try:
            size = self.wt.DWORD(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            if not self.kernel32.QueryFullProcessImageNameW(
                handle, 0, buf, ctypes.byref(size)
            ):
                return ""
            return buf.value
        finally:
            self.kernel32.CloseHandle(handle)

    def window_rect(self, hwnd: int) -> Optional[Tuple[int, int, int, int]]:
        """GetWindowRect as (left, top, width, height)."""
        rect = self.wt.RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)

    def visible_rect(self, hwnd: int) -> Optional[Tuple[int, int, int, int]]:
        """DWM extended frame bounds (the visible window), when available."""
        if self.dwmapi is None:
            return None
        rect = self.wt.RECT()
        try:
            hr = self.dwmapi.DwmGetWindowAttribute(
                hwnd,
                _DWMWA_EXTENDED_FRAME_BOUNDS,
                ctypes.cast(ctypes.byref(rect), ctypes.c_void_p),
                ctypes.sizeof(rect),
            )
        except Exception:
            return None
        if hr != 0:
            return None
        return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)

    def inspect_window(self, hwnd: int):
        """Return (public window dict, full Win32 rect) or (None, None)."""
        if not hwnd or not self.user32.IsWindow(hwnd):
            return None, None
        full = self.window_rect(hwnd)
        if not full or full[2] <= 0 or full[3] <= 0:
            return None, None
        exe = self.process_executable(hwnd)
        if not exe:
            return None, None

        visible = self.visible_rect(hwnd)
        # Use the visible frame only when it sits inside the Win32 window rect
        # we render from; PrintWindow draws the full rect, so the offset is
        # needed to line the two up.
        if not visible or visible[2] <= 0 or visible[3] <= 0 or not (
            visible[0] >= full[0]
            and visible[1] >= full[1]
            and visible[0] + visible[2] <= full[0] + full[2]
            and visible[1] + visible[3] <= full[1] + full[3]
        ):
            visible = full

        info = {
            "id": str(hwnd),
            "title": self.window_title(hwnd),
            "executable": exe,
            "left": visible[0],
            "top": visible[1],
            "width": visible[2],
            "height": visible[3],
        }
        return info, full


_API: Optional[_WinApi] = None


def _api() -> _WinApi:
    global _API
    if _API is None:
        _API = _WinApi()
    return _API


def _parse_hwnd(value) -> int:
    text = str(value).strip()
    if not text:
        raise DesktopError("window id is required; call list_windows first.")
    try:
        hwnd = int(text, 16) if text.lower().startswith("0x") else int(text)
    except ValueError:
        raise DesktopError(f"invalid window id: {value!r} (use the id returned by list_windows).") from None
    if hwnd <= 0:
        raise DesktopError(f"invalid window id: {value!r} (use the id returned by list_windows).")
    return hwnd


# ----------------------------------------------------------------------
# Public backend API
# ----------------------------------------------------------------------

def list_windows(workspace_root: str) -> List[Dict[str, Any]]:
    """Visible windows whose owning executable is under ``workspace_root``."""
    api = _api()
    found: List[Dict[str, Any]] = []

    def _callback(hwnd, _lparam):
        try:
            h = api.as_int(hwnd)
            if not h:
                return True
            if not api.user32.IsWindowVisible(h) or api.user32.IsIconic(h):
                return True
            info, _full = api.inspect_window(h)
            if not info:
                return True
            if not path_within_workspace(info["executable"], workspace_root):
                return True
            found.append(info)
        except Exception as e:
            logger.debug(f"[Desktop] window inspection failed: {e}")
        return True

    callback = api.enum_proc_type(_callback)
    api.user32.EnumWindows(callback, 0)
    found.sort(key=lambda item: (-(item["width"] * item["height"]), item["id"]))
    return found


def capture_region(workspace_root: str, window_id: str,
                   x: int, y: int, width: int, height: int) -> Dict[str, Any]:
    """Capture a region inside a workspace window (never the whole screen)."""
    api = _api()
    hwnd = _parse_hwnd(window_id)

    if not api.user32.IsWindow(hwnd):
        raise DesktopError(
            f"Window {window_id} was not found; it may have closed. Call list_windows again."
        )
    if not api.user32.IsWindowVisible(hwnd) or api.user32.IsIconic(hwnd):
        raise DesktopError(
            f"Window {window_id} is hidden or minimized; restore it first, then call list_windows again."
        )

    window, full = api.inspect_window(hwnd)
    if not window or not full:
        raise DesktopError(
            f"Window {window_id} could not be inspected; call list_windows again."
        )
    if not path_within_workspace(window["executable"], workspace_root):
        raise DesktopError(
            f"Window {window_id} ({window.get('title') or 'untitled'}) belongs to "
            f"{window['executable']}, which is not under the workspace {workspace_root}. "
            "Only windows of programs in the workspace can be captured; call list_windows."
        )

    region = validate_region(x, y, width, height, window)

    # PrintWindow renders the full Win32 window rect. Convert the requested
    # window-local region into a crop inside that bitmap using the offset of
    # the visible frame.
    offset_x = window["left"] - full[0]
    offset_y = window["top"] - full[1]
    crop_box = (
        offset_x + region["x"],
        offset_y + region["y"],
        offset_x + region["x"] + region["width"],
        offset_y + region["y"] + region["height"],
    )

    image = None
    try:
        image = _grab_printwindow(api, hwnd, full[2], full[3], crop_box)
    except Exception as e:
        logger.debug(f"[Desktop] PrintWindow failed for {hwnd}: {e}")

    if image is None:
        # Fallback: grab only the requested window-local rectangle from the
        # screen. Still bounded to the window, not a full-screen capture.
        try:
            image = _grab_screen_region(api, window, region)
        except Exception as e:
            raise DesktopError(
                f"Could not capture window {window_id} ({(window.get('title') or 'untitled')}): {e}. "
                "Make sure the window is visible on screen and not covered by a secure/UAC prompt."
            ) from None

    return {"image": image, "window": window, "region": region}


def _grab_printwindow(api: _WinApi, hwnd: int, full_w: int, full_h: int,
                      crop_box: Tuple[int, int, int, int]):
    """Render the window via PrintWindow and return the cropped region image."""
    from PIL import Image

    if crop_box[0] < 0 or crop_box[1] < 0 or crop_box[2] > full_w or crop_box[3] > full_h:
        return None
    if crop_box[2] <= crop_box[0] or crop_box[3] <= crop_box[1]:
        return None

    user32, gdi32 = api.user32, api.gdi32
    hdc_window = user32.GetWindowDC(hwnd)
    if not hdc_window:
        return None
    hdc_mem = None
    hbmp = None
    old = None
    try:
        hdc_mem = gdi32.CreateCompatibleDC(hdc_window)
        if not hdc_mem:
            return None
        hbmp = gdi32.CreateCompatibleBitmap(hdc_window, full_w, full_h)
        if not hbmp:
            return None
        old = gdi32.SelectObject(hdc_mem, hbmp)
        if not old:
            return None

        # PW_RENDERFULLCONTENT makes DWM-composited windows render; the plain
        # flag is the fallback for older systems that reject it.
        ok = user32.PrintWindow(hwnd, hdc_mem, _PW_RENDERFULLCONTENT)
        if not ok:
            ok = user32.PrintWindow(hwnd, hdc_mem, 0)
        if not ok:
            return None

        # GetDIBits requires the bitmap not be selected into a DC.
        gdi32.SelectObject(hdc_mem, old)
        old = None

        buf = (ctypes.c_ubyte * (full_w * full_h * 4))()
        bmi = _BitmapInfoHeader()
        bmi.biSize = ctypes.sizeof(_BitmapInfoHeader)
        bmi.biWidth = full_w
        bmi.biHeight = -full_h  # negative height = top-down rows
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = _BI_RGB
        got = gdi32.GetDIBits(
            hdc_window, hbmp, 0, full_h,
            ctypes.cast(buf, ctypes.c_void_p),
            ctypes.cast(ctypes.byref(bmi), ctypes.c_void_p),
            0,
        )
        if got == 0:
            return None

        img = Image.frombuffer("RGBA", (full_w, full_h), buf, "raw", "BGRA", 0, 1)
        if img.getbbox() is None:
            # All-black frames are the classic PrintWindow failure for some
            # GPU/composited windows; let the caller try the screen fallback.
            return None
        return img.crop(crop_box)
    finally:
        if hdc_mem and old:
            gdi32.SelectObject(hdc_mem, old)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_window)


def _grab_screen_region(api: _WinApi, window: Dict[str, Any], region: Dict[str, int]):
    """Grab just the requested window-local rectangle from the screen."""
    from PIL import ImageGrab

    left = window["left"] + region["x"]
    top = window["top"] + region["y"]
    bbox = (
        left,
        top,
        left + region["width"],
        top + region["height"],
    )
    try:
        return ImageGrab.grab(bbox=bbox, all_screens=True)
    except TypeError:
        # Older Pillow without the all_screens keyword.
        return ImageGrab.grab(bbox=bbox)
