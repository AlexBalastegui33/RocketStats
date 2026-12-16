"""Realistic GC2 (~1600 MMR) event simulator for offline UI and SQLite testing."""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, Signal

from src.models import (
    MatchEndedEvent,
    MatchResult,
    MatchStartedEvent,
    SkillUpdateEvent,
    utc_now,
)


@dataclass(frozen=True)
class _ScheduledStep:
    delay_ms: int
    event: SkillUpdateEvent | MatchStartedEvent | MatchEndedEvent
    description: str


class SimulatorCollector(QObject):
    """Generates realistic 2v2 and 3v3 GC2 matches without running Rocket League.

    Includes an instant-leave scenario where the match ends and Launch.log first
    emits a stale MMR (which must NOT create a false +0), followed by the real
    deferred MMR update when queuing the next match.
    """

    skill_updated = Signal(object)  # SkillUpdateEvent
    match_started = Signal(object)  # MatchStartedEvent
    match_ended = Signal(object)  # MatchEndedEvent
    log_message = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._timers: list[QTimer] = []
        self._match_counter = itertools.count(1)
        self._rng = random.Random(42)
        self._mmr_state: dict[int, int] = {11: 1615, 13: 1582, 10: 1410}
        self._running = False

    def start(self) -> None:
        """Launch the scripted demo sequence (~15 seconds total)."""
        if self._running:
            return
        self._running = True
        steps = self._build_demo_script()
        for step in steps:
            self._schedule(step.delay_ms, step.event, step.description)

    def stop(self) -> None:
        self._running = False
        for timer in self._timers:
            timer.stop()
            timer.deleteLater()
        self._timers.clear()

    def _schedule(
        self,
        delay_ms: int,
        event: SkillUpdateEvent | MatchStartedEvent | MatchEndedEvent,
        description: str,
    ) -> None:
        timer = QTimer(self)
        timer.setSingleShot(True)

        def _fire() -> None:
            if not self._running:
                return
            self._emit_event(event, description)
            if timer in self._timers:
                self._timers.remove(timer)
            timer.deleteLater()

        timer.timeout.connect(_fire)
        self._timers.append(timer)
        timer.start(delay_ms)

    def _emit_event(
        self,
        event: SkillUpdateEvent | MatchStartedEvent | MatchEndedEvent,
        description: str,
    ) -> None:
        self.log_message.emit(f"[SIM] {description}")
        if isinstance(event, SkillUpdateEvent):
            self._mmr_state[event.playlist_id] = event.mmr
            self.skill_updated.emit(
                SkillUpdateEvent(
                    playlist_id=event.playlist_id,
                    mmr=event.mmr,
                    mu=(event.mmr - 100) / 20.0,
                    sigma=2.5,
                    timestamp=utc_now(),
                    source="simulator",
                )
            )
        elif isinstance(event, MatchStartedEvent):
            self.match_started.emit(
                MatchStartedEvent(
                    playlist_id=event.playlist_id,
                    match_guid=event.match_guid,
                    timestamp=utc_now(),
                )
            )
        elif isinstance(event, MatchEndedEvent):
            self.match_ended.emit(
                MatchEndedEvent(
                    playlist_id=event.playlist_id,
                    result=event.result,
                    score_for=event.score_for,
                    score_against=event.score_against,
                    match_guid=event.match_guid,
                    is_mvp=event.is_mvp,
                    timestamp=utc_now(),
                )
            )

    def _build_demo_script(self) -> list[_ScheduledStep]:
        """Build a realistic GC2 sequence across 2v2 & 3v3 including instant leave."""
        return [
            # Initial MMR snapshot on game boot (2v2 GC2 = 1615, 3v3 GC2 = 1582)
            _ScheduledStep(
                200,
                SkillUpdateEvent(playlist_id=11, mmr=1615, source="simulator"),
                "MMR inicial 2v2: 1615 (GC2)",
            ),
            _ScheduledStep(
                400,
                SkillUpdateEvent(playlist_id=13, mmr=1582, source="simulator"),
                "MMR inicial 3v3: 1582 (GC2)",
            ),
            # Match #1 (2v2 Win 3-1, normal immediate MMR +9 -> 1624)
            _ScheduledStep(
                900,
                MatchStartedEvent(playlist_id=11, match_guid="sim-match-1"),
                "Inicio partido #1 (2v2)",
            ),
            _ScheduledStep(
                2300,
                MatchEndedEvent(
                    playlist_id=11,
                    result="W",
                    score_for=3,
                    score_against=1,
                    match_guid="sim-match-1",
                    is_mvp=True,
                ),
                "Fin partido #1 (2v2 W 3-1 ★ MVP)",
            ),
            _ScheduledStep(
                2700,
                SkillUpdateEvent(playlist_id=11, mmr=1624, source="simulator"),
                "MMR actualizado 2v2 -> 1624 (+9)",
            ),
            # Match #2 (2v2 Loss 2-3 OT, normal MMR -9 -> 1615)
            _ScheduledStep(
                3600,
                MatchStartedEvent(playlist_id=11, match_guid="sim-match-2"),
                "Inicio partido #2 (2v2)",
            ),
            _ScheduledStep(
                4900,
                MatchEndedEvent(
                    playlist_id=11, result="L", score_for=2, score_against=3, match_guid="sim-match-2"
                ),
                "Fin partido #2 (2v2 L 2-3)",
            ),
            _ScheduledStep(
                5300,
                SkillUpdateEvent(playlist_id=11, mmr=1615, source="simulator"),
                "MMR actualizado 2v2 -> 1615 (-9)",
            ),
            # Match #3 (2v2 Win 4-2, INSTANT LEAVE: stale MMR arrives first, real +10 arrives later!)
            _ScheduledStep(
                6200,
                MatchStartedEvent(playlist_id=11, match_guid="sim-match-3"),
                "Inicio partido #3 (2v2 - caso instant leave)",
            ),
            _ScheduledStep(
                7500,
                MatchEndedEvent(
                    playlist_id=11, result="W", score_for=4, score_against=2, match_guid="sim-match-3"
                ),
                "Fin partido #3 (2v2 W 4-2) -> instant leave, pendiente de MMR",
            ),
            _ScheduledStep(
                8100,
                SkillUpdateEvent(playlist_id=11, mmr=1615, source="simulator"),
                "Log repite MMR antiguo 1615 tras instant leave (ignorado, sin falso +0)",
            ),
            # Switch temporarily to 3v3 while 2v2 match #3 is still pending!
            _ScheduledStep(
                9000,
                MatchStartedEvent(playlist_id=13, match_guid="sim-match-4"),
                "Inicio partido #4 (3v3 - cambio de playlist en la misma sesión)",
            ),
            _ScheduledStep(
                10400,
                MatchEndedEvent(
                    playlist_id=13, result="W", score_for=2, score_against=0, match_guid="sim-match-4"
                ),
                "Fin partido #4 (3v3 W 2-0)",
            ),
            _ScheduledStep(
                10800,
                SkillUpdateEvent(playlist_id=13, mmr=1591, source="simulator"),
                "MMR actualizado 3v3 -> 1591 (+9, independiente de 2v2)",
            ),
            # Back to 2v2 queue: deferred MMR for Match #3 arrives (+10 -> 1625)!
            _ScheduledStep(
                11800,
                SkillUpdateEvent(playlist_id=11, mmr=1625, source="simulator"),
                "Conciliación diferida 2v2 -> 1625 (+10 asignado al partido #3)",
            ),
            # Match #5 (2v2 Win 3-2 -> +8 -> 1633, streak 2W in 2v2, net +18)
            _ScheduledStep(
                12600,
                MatchStartedEvent(playlist_id=11, match_guid="sim-match-5"),
                "Inicio partido #5 (2v2)",
            ),
            _ScheduledStep(
                13900,
                MatchEndedEvent(
                    playlist_id=11,
                    result="W",
                    score_for=3,
                    score_against=2,
                    match_guid="sim-match-5",
                    is_mvp=True,
                ),
                "Fin partido #5 (2v2 W 3-2 ★ MVP)",
            ),
            _ScheduledStep(
                14300,
                SkillUpdateEvent(playlist_id=11, mmr=1633, source="simulator"),
                "MMR actualizado 2v2 -> 1633 (+8, neto +18)",
            ),
        ]

    def trigger_single_match(self, playlist_id: int = 11, *, instant_leave: bool = False) -> None:
        """Manually inject one extra simulated match (triggered from tray menu)."""
        idx = next(self._match_counter)
        guid = f"sim-manual-{idx}"
        win = self._rng.random() >= 0.42
        result: MatchResult = "W" if win else "L"
        if win:
            score_for = self._rng.randint(2, 5)
            score_against = self._rng.randint(0, score_for - 1)
            delta = self._rng.randint(8, 10)
            is_mvp = playlist_id != 10 and self._rng.random() >= 0.45
        else:
            score_against = self._rng.randint(2, 5)
            score_for = self._rng.randint(0, score_against - 1)
            delta = -self._rng.randint(8, 10)
            is_mvp = False

        current = self._mmr_state.get(playlist_id, 1600)
        new_mmr = current + delta
        self._running = True

        self._schedule(
            100,
            MatchStartedEvent(playlist_id=playlist_id, match_guid=guid),
            f"Partido manual iniciado ({playlist_id})",
        )
        self._schedule(
            900,
            MatchEndedEvent(
                playlist_id=playlist_id,
                result=result,
                score_for=score_for,
                score_against=score_against,
                match_guid=guid,
                is_mvp=is_mvp,
            ),
            f"Partido manual finalizado ({result} {score_for}-{score_against}{' ★ MVP' if is_mvp else ''})",
        )
        mmr_delay = 2800 if instant_leave else 1300
        self._schedule(
            mmr_delay,
            SkillUpdateEvent(playlist_id=playlist_id, mmr=new_mmr, source="simulator"),
            f"MMR manual actualizado -> {new_mmr} ({delta:+d})",
        )
