"""宿主文件夹选择（取消/超时/单飞/不可用）与允许根内目录浏览器。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException

from src.build import folders


def test_native_picker_argv_platform_matrix(monkeypatch):
    assert folders.native_picker_argv("darwin", env={}, which=lambda name: "/usr/bin/osascript")[0] == "/usr/bin/osascript"
    assert folders.native_picker_argv("linux", env={}, which=lambda name: "/usr/bin/zenity") is None
    argv = folders.native_picker_argv("linux", env={"DISPLAY": ":0"}, which=lambda name: "/usr/bin/zenity" if name == "zenity" else None)
    assert argv and argv[0] == "/usr/bin/zenity"
    assert folders.native_picker_argv("linux", env={"DISPLAY": ":0"}, which=lambda name: None) is None
    assert folders.native_picker_argv("win32", env={}, which=lambda name: "powershell")[0] == "powershell"
    assert folders.native_picker_argv("plan9", env={}, which=lambda name: None) is None


def test_pick_folder_success_cancel_timeout_unavailable_and_single_flight(monkeypatch, tmp_path):
    folders.reset_picker_state()
    monkeypatch.setattr(folders, "native_picker_argv", lambda: ["stub-picker"])
    target = tmp_path / "chosen"
    target.mkdir()

    async def run():
        # success
        async def ok_runner(argv, timeout):
            return 0, f"{target}\n", ""

        result = await folders.pick_folder_native(runner=ok_runner, timeout=1)
        assert result == {"status": "selected", "path": str(target.resolve()), "name": "chosen"}

        # cancel -> 200 cancelled
        async def cancel_runner(argv, timeout):
            return 1, "", "execution error: User canceled. (-128)"

        assert await folders.pick_folder_native(runner=cancel_runner, timeout=1) == {"status": "cancelled"}

        # timeout
        async def slow_runner(argv, timeout):
            raise TimeoutError()

        with pytest.raises(folders.PickerTimeout):
            await folders.pick_folder_native(runner=slow_runner, timeout=0.05)

        # non-directory path
        file_target = tmp_path / "file.txt"
        file_target.write_text("x")

        async def file_runner(argv, timeout):
            return 0, str(file_target), ""

        with pytest.raises(folders.PickerFailed):
            await folders.pick_folder_native(runner=file_runner, timeout=1)

        # single-flight: concurrent request rejected while picker open
        started = asyncio.Event()
        release = asyncio.Event()

        async def blocking_runner(argv, timeout):
            started.set()
            await release.wait()
            return 0, str(target), ""

        task = asyncio.create_task(folders.pick_folder_native(runner=blocking_runner, timeout=5))
        await started.wait()
        with pytest.raises(folders.PickerBusy):
            await folders.pick_folder_native(runner=blocking_runner, timeout=5)
        release.set()
        assert (await task)["status"] == "selected"

        # unavailable (no GUI command) -> PickerUnavailable
        monkeypatch.setattr(folders, "native_picker_argv", lambda: None)
        with pytest.raises(folders.PickerUnavailable):
            await folders.pick_folder_native(runner=ok_runner, timeout=1)

    asyncio.run(run())


def test_browse_directories_respects_allowed_roots(tmp_path):
    allowed = tmp_path / "allowed"
    nested = allowed / "nested"
    nested.mkdir(parents=True)
    (nested / "child").mkdir()
    (nested / "secret.txt").write_text("no")
    outside = tmp_path / "outside"
    outside.mkdir()
    (allowed / "link").symlink_to(outside)

    roots = folders.browse_directories([allowed], "")
    assert roots["roots"] == [str(allowed.resolve())]
    assert [e["name"] for e in roots["entries"]] == ["allowed"]

    listing = folders.browse_directories([allowed], str(nested))
    assert listing["path"] == str(nested.resolve())
    assert listing["parent"] == str(allowed.resolve())
    # only real dirs, no files, no symlinks
    assert [e["name"] for e in listing["entries"]] == ["child"]

    top = folders.browse_directories([allowed], str(allowed))
    assert top["parent"] is None
    assert "link" not in [e["name"] for e in top["entries"]]

    with pytest.raises(HTTPException) as outside_err:
        folders.browse_directories([allowed], str(outside))
    assert outside_err.value.status_code == 403
    with pytest.raises(HTTPException) as file_err:
        folders.browse_directories([allowed], str(nested / "secret.txt"))
    assert file_err.value.status_code == 422
