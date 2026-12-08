from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, Literal

HarnessHookPhase = Literal[
    "before_prompt",
    "before_tool",
    "after_tool",
    "before_compact",
    "before_settle",
]
HarnessHook = Callable[[dict[str, Any]], dict[str, Any] | None]


class HarnessHookRegistry:
    """Trusted in-process policy hooks; no repository discovery or dynamic loading."""

    def __init__(self) -> None:
        self._hooks: dict[HarnessHookPhase, list[HarnessHook]] = {}
        self._lock = threading.RLock()

    def register(self, phase: HarnessHookPhase, hook: HarnessHook) -> None:
        if not callable(hook):
            raise TypeError("Harness hook must be callable.")
        with self._lock:
            self._hooks.setdefault(phase, []).append(hook)

    def unregister(self, phase: HarnessHookPhase, hook: HarnessHook) -> None:
        with self._lock:
            hooks = self._hooks.get(phase)
            if hooks and hook in hooks:
                hooks.remove(hook)

    def run(self, phase: HarnessHookPhase, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            hooks = list(self._hooks.get(phase, ()))
        current = dict(payload)
        for hook in hooks:
            replacement = hook(dict(current))
            if replacement is not None:
                if not isinstance(replacement, dict):
                    raise TypeError(f"Harness hook for {phase} must return a dict or None.")
                current = replacement
        return current

    def clear(self) -> None:
        with self._lock:
            self._hooks.clear()


harness_hooks = HarnessHookRegistry()
