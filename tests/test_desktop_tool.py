"""Desktop tool: workspace-window matching, bounded regions and action flow."""

import os

import pytest

from agent.tools.desktop import desktop_service
from agent.tools.desktop.desktop_service import (
    DesktopError,
    path_within_workspace,
    validate_region,
)


# --- workspace matching -------------------------------------------------

def test_window_executable_must_live_under_the_workspace(tmp_path):
    root = str(tmp_path)
    assert path_within_workspace(os.path.join(root, "dist", "MyApp.exe"), root)
    # Sibling directories that merely share a prefix are not inside.
    assert not path_within_workspace(root + "-other" + os.sep + "app.exe", root)
    assert not path_within_workspace(os.path.join(os.path.dirname(root), "elsewhere.exe"), root)
    assert not path_within_workspace("", root)


# --- region bounds ------------------------------------------------------

WINDOW = {"id": "42", "width": 800, "height": 600}


def test_region_inside_the_window_is_accepted():
    assert validate_region(10, 20, 100, 200, WINDOW) == {
        "x": 10, "y": 20, "width": 100, "height": 200,
    }


def test_region_reaching_the_edges_is_accepted():
    assert validate_region(700, 500, 100, 100, WINDOW) == {
        "x": 700, "y": 500, "width": 100, "height": 100,
    }


def test_region_past_the_window_names_the_allowed_range():
    with pytest.raises(DesktopError) as exc:
        validate_region(750, 0, 100, 50, WINDOW)
    message = str(exc.value)
    assert "750" in message
    assert "0..800" in message and "0..600" in message

    with pytest.raises(DesktopError) as exc:
        validate_region(0, 590, 10, 20, WINDOW)
    assert "0..600" in str(exc.value)


def test_region_must_be_positive_and_not_negative():
    for x, y, w, h in [(-1, 0, 10, 10), (0, -1, 10, 10), (0, 0, 0, 10), (0, 0, 10, 0)]:
        with pytest.raises(DesktopError):
            validate_region(x, y, w, h, WINDOW)


def test_region_values_must_be_integers():
    with pytest.raises(DesktopError):
        validate_region("10", 0, 10, 10, WINDOW)
    with pytest.raises(DesktopError):
        validate_region(True, 0, 10, 10, WINDOW)


# --- tool action flow ---------------------------------------------------

class _FakeImage:
    size = (120, 80)

    def __init__(self):
        self.saved = None

    def save(self, path, fmt):
        self.saved = (path, fmt)
        with open(path, "wb") as handle:
            handle.write(b"\x89PNG\r\n\x1a\n")


def _window(tmp_path):
    return {
        "id": "101",
        "title": "Demo",
        "executable": os.path.join(str(tmp_path), "Demo.exe"),
        "left": 10, "top": 20, "width": 640, "height": 480,
    }


def test_list_windows_action_reports_workspace_and_bounds(tmp_path, monkeypatch):
    from agent.tools.desktop.desktop_tool import DesktopTool

    monkeypatch.setattr(desktop_service, "list_windows", lambda root: [_window(tmp_path)])
    result = DesktopTool({"cwd": str(tmp_path)}).execute({"action": "list_windows"})

    assert result.status == "success"
    assert result.result["workspace"] == str(tmp_path)
    window = result.result["windows"][0]
    assert (window["id"], window["width"], window["height"]) == ("101", 640, 480)


def test_list_windows_action_notes_when_no_window_matches(tmp_path, monkeypatch):
    from agent.tools.desktop.desktop_tool import DesktopTool

    monkeypatch.setattr(desktop_service, "list_windows", lambda root: [])
    result = DesktopTool({"cwd": str(tmp_path)}).execute({"action": "list_windows"})

    assert result.status == "success"
    assert result.result["windows"] == []
    assert "notice" in result.result


def test_screenshot_saves_the_requested_region_to_tmp(tmp_path, monkeypatch):
    from agent.tools.desktop.desktop_tool import DesktopTool

    captured = {}
    fake_image = _FakeImage()

    def fake_capture(root, window_id, x, y, width, height):
        captured["args"] = (root, window_id, x, y, width, height)
        return {
            "image": fake_image,
            "window": _window(tmp_path),
            "region": {"x": x, "y": y, "width": width, "height": height},
        }

    monkeypatch.setattr(desktop_service, "capture_region", fake_capture)
    result = DesktopTool({"cwd": str(tmp_path)}).execute({
        "action": "screenshot", "window": "101",
        "x": "10", "y": 20, "width": 120, "height": 80,
    })

    assert result.status == "success"
    assert captured["args"] == (str(tmp_path), "101", 10, 20, 120, 80)
    path = result.result["path"]
    assert os.path.dirname(path) == os.path.join(str(tmp_path), "tmp")
    assert os.path.isfile(path)
    assert (result.result["width"], result.result["height"]) == (120, 80)
    assert result.result["region"] == {"x": 10, "y": 20, "width": 120, "height": 80}


def test_screenshot_requires_window_and_region_args(tmp_path, monkeypatch):
    from agent.tools.desktop.desktop_tool import DesktopTool

    monkeypatch.setattr(desktop_service, "capture_region",
                        lambda *args, **kwargs: pytest.fail("should not capture"))
    tool = DesktopTool({"cwd": str(tmp_path)})

    missing_window = tool.execute({"action": "screenshot", "x": 0, "y": 0, "width": 1, "height": 1})
    assert missing_window.status == "error"

    missing_region = tool.execute({"action": "screenshot", "window": "101"})
    assert missing_region.status == "error"
    assert "x" in missing_region.result


def test_screenshot_out_of_bounds_failure_reaches_the_model(tmp_path, monkeypatch):
    from agent.tools.desktop.desktop_tool import DesktopTool

    def fake_capture(root, window_id, x, y, width, height):
        raise DesktopError("Requested region is outside window 101's pixel range: x in 0..640, y in 0..480")

    monkeypatch.setattr(desktop_service, "capture_region", fake_capture)
    result = DesktopTool({"cwd": str(tmp_path)}).execute({
        "action": "screenshot", "window": "101",
        "x": 600, "y": 0, "width": 100, "height": 50,
    })
    assert result.status == "error"
    assert "0..640" in result.result


def test_unknown_action_fails(tmp_path):
    from agent.tools.desktop.desktop_tool import DesktopTool
    result = DesktopTool({"cwd": str(tmp_path)}).execute({"action": "fullscreen"})
    assert result.status == "error"


# --- platform gating and registration -----------------------------------

def test_tool_is_only_available_on_windows_desktop(monkeypatch):
    import common.deployment as deployment
    from agent.tools.desktop import desktop_tool as module

    monkeypatch.setattr(deployment, "is_mobile", lambda: False)
    monkeypatch.setattr(module.sys, "platform", "win32")
    assert module.DesktopTool.is_available() is True

    monkeypatch.setattr(module.sys, "platform", "linux")
    assert module.DesktopTool.is_available() is False

    monkeypatch.setattr(module.sys, "platform", "win32")
    monkeypatch.setattr(deployment, "is_mobile", lambda: True)
    assert module.DesktopTool.is_available() is False


def test_unsupported_platform_raises_a_clear_error(monkeypatch):
    monkeypatch.setattr(desktop_service.sys, "platform", "linux")
    with pytest.raises(DesktopError):
        desktop_service.list_windows("/tmp")


def test_desktop_is_registered_and_hidden_on_mobile():
    from agent.tools import DesktopTool
    from agent.tools import tool_manager

    assert DesktopTool.name == "desktop"
    assert tool_manager._available_here("desktop", DesktopTool)
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(tool_manager, "is_mobile", lambda: True)
        assert not tool_manager._available_here("desktop", DesktopTool)
    finally:
        monkeypatch.undo()


def test_tooling_section_summarises_desktop():
    from agent.prompt.builder import _build_tooling_section

    fake = type("_Tool", (), {"name": "desktop"})()
    for language in ("en", "zh"):
        lines = _build_tooling_section([fake], language)
        line = next(item for item in lines if item.startswith("- desktop"))
        assert line != "- desktop", f"missing summary for language={language}"
