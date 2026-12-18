"""Tests for EAC-safe Win32 Z-order synchronization (above RL, below covering windows)."""

from __future__ import annotations

from src.system.window_zorder import (
    HWND_NOTOPMOST,
    HWND_TOP,
    HWND_TOPMOST,
    sync_overlays_above_target,
)


class _FakeZOrderBackend:
    """In-memory simulation of Win32 topmost + non-topmost Z-order bands."""

    def __init__(
        self,
        *,
        topmost: list[int] | None = None,
        normal: list[int] | None = None,
        foreground: int | None = None,
        iconic: set[int] | None = None,
        hidden: set[int] | None = None,
    ) -> None:
        self.topmost: list[int] = list(topmost or [])
        self.normal: list[int] = list(normal or [])
        self.foreground = foreground
        self.iconic: set[int] = set(iconic or ())
        self.hidden: set[int] = set(hidden or ())
        self.calls: list[tuple[int, int]] = []

    def _all_order(self) -> list[int]:
        return self.topmost + self.normal

    def is_window(self, hwnd: int) -> bool:
        return hwnd in self.topmost or hwnd in self.normal

    def is_window_visible(self, hwnd: int) -> bool:
        return self.is_window(hwnd) and hwnd not in self.hidden

    def is_iconic(self, hwnd: int) -> bool:
        return hwnd in self.iconic

    def get_foreground_window(self) -> int | None:
        return self.foreground

    def get_prev_window(self, hwnd: int) -> int | None:
        order = self._all_order()
        if hwnd not in order:
            return None
        idx = order.index(hwnd)
        return order[idx - 1] if idx > 0 else None

    def is_topmost(self, hwnd: int) -> bool:
        return hwnd in self.topmost

    def set_window_pos(self, hwnd: int, insert_after: int) -> None:
        self.calls.append((hwnd, insert_after))
        if hwnd in self.topmost:
            self.topmost.remove(hwnd)
        if hwnd in self.normal:
            self.normal.remove(hwnd)

        if insert_after == HWND_TOPMOST:
            self.topmost.insert(0, hwnd)
        elif insert_after == HWND_NOTOPMOST or insert_after == HWND_TOP:
            self.normal.insert(0, hwnd)
        elif insert_after in self.normal:
            idx = self.normal.index(insert_after)
            self.normal.insert(idx + 1, hwnd)
        elif insert_after in self.topmost:
            idx = self.topmost.index(insert_after)
            self.topmost.insert(idx + 1, hwnd)
        else:
            self.normal.insert(0, hwnd)


def test_overlays_stay_topmost_when_rl_is_foreground_and_drop_behind_chrome() -> None:
    RL = 100
    CHROME = 200
    OV_MMR = 301
    OV_RANK = 302

    # 1. Rocket League is foreground -> both overlays become HWND_TOPMOST
    backend = _FakeZOrderBackend(
        topmost=[],
        normal=[RL, CHROME, OV_MMR, OV_RANK],
        foreground=RL,
    )
    minimized = sync_overlays_above_target(RL, [OV_MMR, OV_RANK], backend=backend)
    assert minimized is False
    assert backend.is_topmost(OV_MMR)
    assert backend.is_topmost(OV_RANK)

    # 2. User switches to Chrome on top of Rocket League -> overlays drop topmost
    #    and slot strictly BELOW Chrome and strictly ABOVE Rocket League!
    backend.normal = [CHROME, RL]
    backend.foreground = CHROME
    backend.calls.clear()

    minimized = sync_overlays_above_target(RL, [OV_MMR, OV_RANK], backend=backend)
    assert minimized is False
    assert not backend.is_topmost(OV_MMR)
    assert not backend.is_topmost(OV_RANK)
    assert backend.normal == [CHROME, OV_MMR, OV_RANK, RL]

    # 3. Repeated polling tick while already in exact slot -> zero redundant SetWindowPos calls!
    backend.calls.clear()
    minimized = sync_overlays_above_target(RL, [OV_MMR, OV_RANK], backend=backend)
    assert minimized is False
    assert backend.calls == []

    # 4. User clicks Rocket League again -> overlays return to HWND_TOPMOST
    backend.normal = [RL, CHROME, OV_MMR, OV_RANK]
    backend.foreground = RL
    minimized = sync_overlays_above_target(RL, [OV_MMR, OV_RANK], backend=backend)
    assert minimized is False
    assert backend.is_topmost(OV_MMR)
    assert backend.is_topmost(OV_RANK)


def test_overlays_hide_when_rl_minimized_and_stay_topmost_during_f9_unlock() -> None:
    RL = 100
    CHROME = 200
    OV_MMR = 301

    backend = _FakeZOrderBackend(
        topmost=[OV_MMR],
        normal=[CHROME, RL],
        foreground=CHROME,
        iconic={RL},
    )

    # Locked + RL minimized -> reports minimized=True so overlays hide cleanly
    assert sync_overlays_above_target(RL, [OV_MMR], force_topmost=False, backend=backend) is True

    # F9 unlocked -> force_topmost keeps overlay visible and topmost for editing
    backend.topmost.clear()
    backend.normal.append(OV_MMR)
    assert sync_overlays_above_target(RL, [OV_MMR], force_topmost=True, backend=backend) is False
    assert backend.is_topmost(OV_MMR)
