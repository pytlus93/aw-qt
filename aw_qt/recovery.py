"""In-memory retry policy; the manager owns locking and process creation."""

from dataclasses import dataclass
from time import monotonic
from typing import Callable, Dict, Optional


@dataclass
class _RetryState:
    failures: int = 0
    retry_at: Optional[float] = None
    running_since: Optional[float] = None


class ModuleRecovery:
    """Keep requested modules eligible until explicitly stopped or exited cleanly."""

    def __init__(self, clock: Callable[[], float] = monotonic):
        self.clock = clock
        self._states: Dict[object, _RetryState] = {}

    def request(self, module: object) -> None:
        self._states[module] = _RetryState()

    def wanted(self, module: object) -> bool:
        return module in self._states

    def forget(self, module: object) -> None:
        self._states.pop(module, None)

    def clear(self) -> None:
        self._states.clear()

    def healthy(self, module: object) -> None:
        state = self._states[module]
        now = self.clock()
        if state.running_since is None:
            state.running_since = now
        if now - state.running_since >= 300:
            state.failures = 0
        state.retry_at = None

    def failed(self, module: object) -> None:
        state = self._states[module]
        state.running_since = None
        state.failures = min(state.failures + 1, 7)
        state.retry_at = self.clock() + min(300, 5 * 2 ** (state.failures - 1))

    def due(self, module: object) -> bool:
        state = self._states[module]
        # Observe a crash only once, including while its process handle remains.
        retry_at = state.retry_at
        if retry_at is None:
            self.failed(module)
            return False
        return self.clock() >= retry_at

    def waiting(self, module: object) -> bool:
        return self._states[module].retry_at is not None

    def launching(self, module: object) -> None:
        self._states[module].retry_at = None
