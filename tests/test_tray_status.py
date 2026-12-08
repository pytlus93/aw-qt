"""Exercise the tray's scheduled crash-detection callback without a Qt event loop."""

import subprocess
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch

import pytest

from aw_qt.manager import Manager, Module
from aw_qt.trayicon import TrayIcon


def make_tray(module, manager):
    """Build a TrayIcon stand-in carrying the attributes _build_rootmenu uses."""
    tray = SimpleNamespace(
        manager=manager,
        _parent=None,
        profile="default",
        port=5600,
        root_url="http://localhost:5600",
        testing=True,
        _build_modulemenu=MagicMock(),
        _on_notify_toggled=MagicMock(),
        _refresh_notify_action=MagicMock(),
        _refresh_support_action=MagicMock(),
        setContextMenu=MagicMock(),
        showMessage=MagicMock(),
    )
    return tray


def enter_tray_patches(stack, module):
    """Enter the Qt and aw-notify surfaces _build_rootmenu touches."""
    stack.enter_context(patch("aw_qt.trayicon.QMenu"))
    stack.enter_context(patch("aw_qt.trayicon.QIcon"))
    stack.enter_context(
        patch("aw_qt.trayicon.autostart.is_supported", return_value=False)
    )
    stack.enter_context(patch("aw_qt.trayicon.read_notify_enabled", return_value=False))

    def start(testing, launch_guard):
        with launch_guard() as allowed:
            if allowed:
                module._process = MagicMock(spec=subprocess.Popen)
                module._process.returncode = None
                module.started = True

    stack.enter_context(patch.object(module, "start", side_effect=start))
    stack.enter_context(patch.object(module, "stop", wraps=module.stop))
    single_shot = stack.enter_context(patch("aw_qt.trayicon.QtCore.QTimer.singleShot"))
    return single_shot


def scheduled_status_callback(single_shot):
    """Return the callback scheduled on the 5s status-check timer."""
    callbacks = [
        call.args[1] for call in single_shot.call_args_list if call.args[0] == 5000
    ]
    assert len(callbacks) == 1
    return callbacks[0]


def make_module(name, returncode):
    module = Module(name, Path(f"/bundled/{name}"), "bundled")
    process = MagicMock(spec=subprocess.Popen)
    process.returncode = returncode
    module._process = process
    module.started = True
    return module, process


def make_manager(module):
    with patch.object(Manager, "discover_modules"):
        manager = Manager(testing=True)
    manager.modules = [module]
    manager._recovery.request(module)
    manager._recovery.clock = lambda: 0
    return manager


@pytest.mark.parametrize("returncode", [0, 1, -15])
def test_status_check_only_restarts_crashes(returncode):
    module, process = make_module("aw-notify", returncode)
    manager = make_manager(module)
    tray = make_tray(module, manager)

    with ExitStack() as stack:
        single_shot = enter_tray_patches(stack, module)
        TrayIcon._build_rootmenu(tray)
        check_status = scheduled_status_callback(single_shot)
        check_status()
        if returncode != 0:
            module.start.assert_not_called()
            manager._recovery.clock = lambda: 5
            check_status()

        if returncode == 0:
            module.start.assert_not_called()
            module.stop.assert_not_called()
            tray.showMessage.assert_not_called()
        else:
            module.stop.assert_called_once_with()
            module.start.assert_called_once_with(True, launch_guard=ANY)
            tray.showMessage.assert_called_once()

        assert module.started is (returncode != 0)
        if returncode == 0:
            assert module._process is None
        else:
            assert module.is_alive()
        assert module._last_process is process
        single_shot.assert_called_with(5000, check_status)
        # The cleared process must not be handled again on the next poll.
        check_status()
        assert module.start.call_count == (0 if returncode == 0 else 1)


def test_clean_exit_clears_pending_retry():
    module, _ = make_module("aw-notify", 0)
    manager = make_manager(module)
    manager._recovery.request(module)
    manager._recovery.failed(module)
    tray = make_tray(module, manager)
    with ExitStack() as stack:
        single_shot = enter_tray_patches(stack, module)
        TrayIcon._build_rootmenu(tray)
        scheduled_status_callback(single_shot)()
        assert not manager._recovery.wanted(module)
        module.start.assert_not_called()


@pytest.mark.parametrize("checked", [False, True])
@pytest.mark.parametrize("saved", [False, True])
def test_notify_toggle_retains_only_saved_state_when_refresh_fails(
    checked, saved, monkeypatch
):
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QApplication

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    action = QAction("Enable notifications")
    action.setCheckable(True)
    action.setChecked(not checked)
    tray = SimpleNamespace(
        _notify_action=action,
        port=5600,
        manager=MagicMock(),
        _parent=None,
        _notify_generation=0,
        # The async re-read is covered in test_supporter_menu.py.
        _refresh_notify_action=MagicMock(),
    )
    action.triggered.connect(lambda: TrayIcon._on_notify_toggled(tray))
    with (
        patch("aw_qt.trayicon.write_notify_enabled", return_value=saved) as write,
        patch("aw_qt.trayicon.QMessageBox"),
    ):
        action.trigger()
    write.assert_called_once_with(5600, checked)
    assert action.isChecked() == (checked if saved else not checked)
    assert tray.manager._start_notify_locked.call_count == int(saved and checked)
    assert tray.manager.stop_notify.call_count == int(saved and not checked)
    assert tray._notify_generation == 1
    assert app is not None


def test_recovery_callback_keeps_polling_after_error():
    module, _ = make_module("aw-watcher-afk", 1)
    manager = make_manager(module)
    tray = make_tray(module, manager)
    with ExitStack() as stack:
        single_shot = enter_tray_patches(stack, module)
        TrayIcon._build_rootmenu(tray)
        callback = scheduled_status_callback(single_shot)
        single_shot.reset_mock()
        stack.enter_context(
            patch.object(
                manager, "recover_modules", side_effect=RuntimeError("synthetic")
            )
        )
        callback()
        single_shot.assert_called_once_with(5000, callback)
        module.start.assert_not_called()


def test_recovery_callback_does_not_start_after_shutdown():
    module, _ = make_module("aw-watcher-afk", 1)
    manager = make_manager(module)
    tray = make_tray(module, manager)
    with ExitStack() as stack:
        single_shot = enter_tray_patches(stack, module)
        TrayIcon._build_rootmenu(tray)
        callback = scheduled_status_callback(single_shot)
        callback()  # Observe crash, schedule retry.
        manager._recovery.clock = lambda: 5
        manager.stop_all()
        callback()
        module.start.assert_not_called()
        assert not manager._starting


def test_module_menu_keeps_pending_retry_checked():
    module, _ = make_module("aw-watcher-afk", 1)
    module.started = False
    manager = make_manager(module)
    manager._recovery.failed(module)
    tray = make_tray(module, manager)
    menu = MagicMock()
    entry = MagicMock()
    menu.addAction.side_effect = [MagicMock(), entry, MagicMock()]
    TrayIcon._build_modulemenu(tray, menu)
    entry.setChecked.assert_called_once_with(True)
