"""Synthetic recovery policy/manager tests: no live modules or sockets."""

import subprocess
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from aw_qt.manager import Manager, Module


@pytest.fixture
def host():
    with patch.object(Manager, "discover_modules"):
        manager = Manager(testing=True)
    now = [0.0]
    manager._recovery.clock = lambda: now[0]
    module = Module("synthetic", Path("/synthetic/module"), "bundled")
    manager.modules = [module]
    return manager, module, now


def running(module):
    process = MagicMock(spec=subprocess.Popen)
    process.returncode = None
    process.wait.side_effect = lambda: setattr(process, "returncode", 0)
    module._process = process
    module.started = True
    return process


def launcher(module, errors):
    def start(testing, launch_guard):
        assert testing is True
        with launch_guard() as allowed:
            if allowed:
                if errors:
                    raise errors.pop(0)
                running(module)

    return start


def test_failed_initial_start_retries_without_claiming_to_be_running(host):
    manager, module, now = host
    with patch.object(
        module, "start", side_effect=launcher(module, [OSError("missing")])
    ) as start:
        with pytest.raises(OSError):
            manager.start(module.name)
        assert not module.started
        assert manager._recovery.wanted(module)
        now[0] = 4.9
        assert manager.recover_modules() == []
        assert start.call_count == 1
        now[0] = 5
        assert manager.recover_modules() == [module]
        assert module.is_alive()
        assert start.call_count == 2
        assert manager.recover_modules() == []
        assert start.call_count == 2


def test_backoff_continues_beyond_three_failures_and_caps_delay(host):
    manager, module, now = host
    with patch.object(
        module,
        "start",
        side_effect=launcher(module, [OSError("missing") for _ in range(12)]),
    ) as start:
        with pytest.raises(OSError):
            manager.start(module.name)
        for attempt, deadline in enumerate(
            [5, 15, 35, 75, 155, 315, 615, 915], start=2
        ):
            now[0] = deadline - 0.1
            manager.recover_modules()
            assert start.call_count == attempt - 1
            now[0] = deadline
            manager.recover_modules()
            assert start.call_count == attempt
            assert manager._recovery.wanted(module)
            assert not manager._starting


def test_stable_run_resets_delay(host):
    manager, module, now = host
    with patch.object(
        module, "start", side_effect=launcher(module, [OSError("missing")])
    ) as start:
        with pytest.raises(OSError):
            manager.start(module.name)
        now[0] = 5
        manager.recover_modules()
        now[0] = 6
        module._process.returncode = 1
        manager.recover_modules()
        now[0] = 15.9
        manager.recover_modules()
        assert start.call_count == 2
        now[0] = 16
        manager.recover_modules()
        assert start.call_count == 3
        now[0] = 316
        manager.recover_modules()  # Five minutes observed alive.
        now[0] = 317
        module._process.returncode = 1
        manager.recover_modules()
        now[0] = 322
        manager.recover_modules()
        assert start.call_count == 4


@pytest.mark.parametrize("action", ["stop", "stop_notify", "stop_all"])
def test_stop_cancels_failed_start_and_pending_retry(host, action):
    manager, module, now = host
    if action == "stop_notify":
        module.name = "aw-notify"
    with patch.object(module, "start", side_effect=OSError("missing")) as start:
        with pytest.raises(OSError):
            manager.start(module.name)
        getattr(manager, action)(*([module.name] if action == "stop" else []))
        now[0] = 1000
        assert manager.recover_modules() == []
        assert start.call_count == 1
        assert not manager._recovery.wanted(module)


def test_clean_exit_is_not_restarted_even_with_previous_failures(host):
    manager, module, now = host
    manager._recovery.request(module)
    manager._recovery.failed(module)
    running(module).returncode = 0
    now[0] = 1000
    with patch.object(module, "start") as start:
        assert manager.recover_modules() == []
        start.assert_not_called()
    assert not module.started
    assert not manager._recovery.wanted(module)


def test_one_broken_health_check_does_not_block_another_module(host):
    manager, module, now = host
    other = Module("other", Path("/synthetic/other"), "bundled")
    manager.modules.append(other)
    for child in manager.modules:
        manager._recovery.request(child)
        manager._recovery.failed(child)
    now[0] = 5
    with patch.object(
        module, "is_alive", side_effect=RuntimeError("synthetic")
    ), patch.object(other, "start", side_effect=launcher(other, [])):
        assert manager.recover_modules() == [other]


def test_explicit_restart_resets_delay(host):
    manager, module, now = host
    manager._recovery.request(module)
    for _ in range(7):
        manager._recovery.failed(module)
    with patch.object(module, "start", side_effect=launcher(module, [])):
        assert manager.restart(module)
        module._process.returncode = 1
        manager.recover_modules()
        now[0] = 5
        assert manager.recover_modules() == [module]


@pytest.mark.parametrize("action", ["stop", "stop_notify", "stop_all"])
def test_stop_during_retry_preparation_cancels_spawn_without_resurrection(host, action):
    manager, module, now = host
    if action == "stop_notify":
        module.name = "aw-notify"
    manager._recovery.request(module)
    manager._recovery.failed(module)
    now[0] = 5
    entered, release = threading.Event(), threading.Event()

    def environment():
        entered.set()
        assert release.wait(5)
        return {}

    with patch(
        "aw_qt.manager.child_environment", side_effect=environment
    ), patch.object(module, "_probe_external_server", return_value=False), patch(
        "aw_qt.manager.subprocess.Popen"
    ) as spawn:
        worker = threading.Thread(target=manager.recover_modules, daemon=True)
        worker.start()
        try:
            assert entered.wait(2)
            # A simultaneous poll must not duplicate the in-flight retry.
            assert manager.recover_modules() == []
            spawn.assert_not_called()
            getattr(manager, action)(*([module.name] if action == "stop" else []))
            # A second recovery poll cannot create a duplicate while preparing.
            assert manager.recover_modules() == []
        finally:
            release.set()
            worker.join(5)
        assert not worker.is_alive()
        spawn.assert_not_called()
        assert not module.started
        assert not manager._recovery.wanted(module)
        assert not manager._starting


def test_reentrant_shutdown_while_retiring_child_cannot_create_restart_claim(host):
    manager, module, now = host
    manager._recovery.request(module)
    manager._recovery.failed(module)
    now[0] = 5
    with patch.object(module, "stop", side_effect=manager.stop_all), patch.object(
        module, "start"
    ) as start:
        assert manager.recover_modules() == []
        start.assert_not_called()
        assert not manager._starting


def test_tray_toggle_can_stop_a_failed_start_waiting_for_retry(host):
    manager, module, now = host
    with patch.object(
        module, "start", side_effect=launcher(module, [OSError("missing")])
    ) as start:
        with pytest.raises(OSError):
            manager.start(module.name)
        assert manager.wants_running(module)
        assert manager.toggle(module) is False
        assert not manager.wants_running(module)
        now[0] = 1000
        assert manager.recover_modules() == []
        assert start.call_count == 1


def test_unrequested_stopped_module_is_never_started(host):
    manager, module, now = host
    now[0] = 1000
    with patch.object(module, "start") as start:
        assert manager.recover_modules() == []
        start.assert_not_called()


def test_reentrant_shutdown_during_retry_spawn_retires_the_new_child(host):
    manager, module, now = host
    manager._recovery.request(module)
    manager._recovery.failed(module)
    now[0] = 5
    process = MagicMock(spec=subprocess.Popen)
    process.returncode = None
    process.wait.side_effect = lambda: setattr(process, "returncode", 0)

    def spawn(*args, **kwargs):
        manager.stop_all()
        return process

    with patch.object(module, "_probe_external_server", return_value=False), patch(
        "aw_qt.manager.subprocess.Popen", side_effect=spawn
    ):
        assert manager.recover_modules() == []
        process.terminate.assert_called_once()
        assert not module.started
        assert not manager._starting
        assert not manager.wants_running(module)


def test_cancelled_retry_does_not_report_replacement_manual_start_as_recovery(host):
    manager, module, now = host
    manager._recovery.request(module)
    manager._recovery.failed(module)
    now[0] = 5

    def interrupted_start(testing, launch_guard):
        manager.stop(module.name)
        with patch.object(module, "start", side_effect=launcher(module, [])):
            manager.start(module.name)
        with launch_guard() as allowed:
            assert not allowed

    with patch.object(module, "start", side_effect=interrupted_start):
        assert manager.recover_modules() == []
        assert module.is_alive()
        assert manager.wants_running(module)
        assert not manager._starting
