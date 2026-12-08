# Module recovery

The tray host supervises modules requested through its manager while aw-qt is
running. Unexpected nonzero exits and failed launches retry with exponential
delay: 5, 10, 20, 40, 80, 160, then 300 seconds. Further attempts remain five
minutes apart. The tray polls every five seconds, so deadlines are earliest retry
times, not precise scheduling promises. A continuously observed five-minute run
resets the delay.

Manual stops, notification disable and tray shutdown cancel pending recovery.
The module checkbox stays checked while a retry is pending, so clicking it can
stop recovery as well as a running process.
A clean exit (code 0) ends the request, preserving notification opt-in behavior.
Recovery never changes saved autostart settings or starts an unrequested module.
The real process-started flag remains false after a failed launch; desired state
and retry deadlines are separate and only held in memory.

Automatic and manual restarts use the manager's same locked claim and guarded
spawn path. A cancelled request cannot publish a replacement child; an in-flight
start is not duplicated by another recovery poll. Failures are handled per module
and the tray always reschedules its status timer, even if a poll or notification
fails.

This policy uses platform-independent Python and the existing module launch
implementation for Windows, Linux and macOS. Synthetic policy/manager tests are
not native Linux/macOS, login or installed-host acceptance evidence. The tray
itself is not restarted by this mechanism, hung but still-live modules are not
detected, and activity missed during downtime is not reconstructed.

## Feature and integration branches

`feat/module-recovery` starts from upstream master
`3540365be59b689821773e81d58214535b77ce08` and contains only recovery code, tests
and this document. It excludes module-action menus, application-specific watchers,
the separate autostart-test correction and unrelated UI/server features.

No PR or publishing is part of this phase. After the remaining feature branches
are reviewed, merge the selected branches into dedicated test branches on current
master in each affected repository. Build the combined installer from those
explicit component revisions, then test the installation and lifecycle together.
Do not treat a source-only unit run as an installed combined-release result.

## Local validation

Use the project's Python/Qt dependencies and an isolated writable temporary
directory. Run the new recovery suite and the existing lifecycle, tray-status,
failed-autostart and persisted-toggle regressions:

```powershell
python -m pytest tests/test_recovery.py tests/test_start_lifecycle.py tests/test_tray_status.py tests/test_autostart_launch_failure.py tests/test_persist_toggles.py -q
```

Full-suite HTTP tests additionally need loopback networking. Native login/reboot,
actual child-process crash/relaunch on each operating system and the combined
installer remain separate acceptance checks. No workflows or production
configuration changes are introduced by this feature.


### Feature-branch checks on 2026-12-08

87 focused recovery/lifecycle/tray/persisted-toggle tests pass; one existing test
is skipped. This includes failed initial startup, repeated failed relaunch beyond
three attempts, capped delay, stable-run reset, clean exit, independent module
failure, an unrequested stopped module, pending-retry menu state, manual stop,
notification disable, concurrent polls, cancelled/replaced claims and shutdown
both before and during child publication. Python 3.8 syntax parsing also passes;
runtime testing used Python 3.12 and Qt 6.5.3 with restored local cached dependencies.
No test doubles replaced dependencies; module launches in the synthetic tests
are mocked, and actual production modules are not started or stopped.

A preliminary broader run completed with 368 passed, 28 failed, 16 skipped and
one deselected test. HTTP/dashboard/supporter tests cannot connect under this
session's loopback restrictions. The deselected Windows autostart test is the
separate known real-registry isolation defect; it is deliberately not mixed into
this feature. Clean master at the exact base SHA was then tested in a separate
worktree with the same dependencies and options: 351 passed, 28 failed, 16 skipped
and one deselected. All 28 failing test identifiers match the preliminary feature
run exactly. The final guarded-publication refinement was followed by another
87-pass focused run; this comparison does not certify full HTTP compatibility.
Full installer/platform acceptance is pending.
