"""Tests for Rocket League rank thresholds, icons, and RankViewerWindow overlay."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from src.models import PlaylistSessionStats, SessionSnapshot
from src.rank_thresholds import (
    RANK_BRONZE_I,
    RANK_SUPERSONIC_LEGEND,
    compute_rank_progress,
    resolve_rank_icon_path,
)
from src.ui.rank_viewer_window import RankViewerWindow


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_all_23_rank_icon_pngs_exist_and_load(qapp: QApplication) -> None:
    del qapp
    for tier in range(RANK_SUPERSONIC_LEGEND + 1):
        icon_path = resolve_rank_icon_path(tier)
        assert icon_path.is_file(), f"Missing rank icon for tier {tier}: {icon_path}"
        pm = QPixmap(str(icon_path))
        assert not pm.isNull(), f"Corrupt rank icon for tier {tier}: {icon_path}"


def test_rank_thresholds_2v2_3v3_1v1_and_tier_promotions() -> None:
    # Real 2v2 example: 1388 MMR -> Champion III (18) Div III (2)
    p2v2 = compute_rank_progress(11, 1388, tier=18, division=2)
    assert p2v2.current_tier == 18
    assert p2v2.current_div == 2
    assert p2v2.current_div_label == "DIV III"
    assert p2v2.next_tier == 18
    assert p2v2.next_div_label == "DIV IV"
    assert p2v2.next_mmr == 1402
    assert p2v2.delta_up == 14
    assert p2v2.prev_tier == 18
    assert p2v2.prev_div_label == "DIV II"
    assert p2v2.prev_mmr == 1367
    assert p2v2.delta_down == 21
    assert 0.5 < p2v2.progress_ratio < 0.7

    # Promotion crossing tier boundary: Champion III Div IV (1415) -> GC I Div I (1435)
    p_promo = compute_rank_progress(11, 1415, tier=18, division=3)
    assert p_promo.current_tier == 18
    assert p_promo.current_div_label == "DIV IV"
    assert p_promo.next_tier == 19
    assert p_promo.next_div_label == "DIV I"
    assert p_promo.next_mmr == 1435
    assert p_promo.delta_up == 20

    # Real 3v3 example in buffer zone: 1120 MMR with PsyNet tier=16, div=1
    p3v3 = compute_rank_progress(13, 1120, tier=16, division=1)
    assert p3v3.current_tier == 16
    assert p3v3.current_div_label == "DIV II"
    assert p3v3.next_mmr == 1128
    assert p3v3.delta_up == 8
    assert p3v3.prev_mmr == 1093
    assert p3v3.delta_down == 27

    # 1v1 compressed scale: 1205 MMR is Grand Champion I (19), not Champion II!
    p1v1 = compute_rank_progress(10, 1205)
    assert p1v1.current_tier == 19

    # Real 1v1 example in buffer zone: 930 MMR with PsyNet tier=14 (D2), div=3 (Div IV)
    p1v1_real = compute_rank_progress(10, 930, tier=14, division=3)
    assert p1v1_real.current_tier == 14
    assert p1v1_real.current_div_label == "DIV IV"
    assert p1v1_real.next_tier == 15
    assert p1v1_real.next_mmr == 935
    assert p1v1_real.delta_up == 5
    assert p1v1_real.prev_mmr == 913
    assert p1v1_real.delta_down == 17

    # Boundary tiers: Bronze I Div I and SSL
    p_bronze = compute_rank_progress(11, 80)
    assert p_bronze.current_tier == RANK_BRONZE_I
    assert p_bronze.current_div == 0

    p_ssl = compute_rank_progress(11, 1920)
    assert p_ssl.current_tier == RANK_SUPERSONIC_LEGEND
    assert p_ssl.current_div_label == "SSL"
    assert p_ssl.prev_tier == 21

    # Extra competitive playlists: Hoops (27), Rumble (28), Dropshot (29), Snow Day (30),
    # Tournaments (34), Quads 4v4 (61 -> Extra Modes fallback), Heatseeker (63 -> Extra Modes fallback)
    p_hoops = compute_rank_progress(27, 1096)
    assert p_hoops.current_tier == 19  # GC I in Hoops (~1095)

    p_tourney = compute_rank_progress(34, 1440)
    assert p_tourney.current_tier == 19  # GC I in Tournaments (~1420)

    p_quads = compute_rank_progress(61, 1080)
    assert p_quads.current_tier == 18  # Champion III in Quads (Extra Modes scale)

    p_heatseeker = compute_rank_progress(63, 752)
    assert p_heatseeker.current_tier >= 10  # Platinum/Diamond band in Extra Modes scale


def test_rank_viewer_window_render_and_f9_eye_toggle(qapp: QApplication) -> None:
    del qapp
    win = RankViewerWindow(
        x=100,
        y=100,
        ui_scale=1.0,
        locked=True,
        user_visible=True,
        show_always=True,
    )
    pl = PlaylistSessionStats(
        playlist_id=11,
        short_name="2v2",
        display_name="Ranked Doubles (2v2)",
        start_mmr=1375,
        current_mmr=1388,
        current_tier=18,
        current_division=2,
    )
    snap = SessionSnapshot(
        session_id=1,
        started_at=datetime.now(timezone.utc),
        last_activity_at=datetime.now(timezone.utc),
        active_playlist_id=11,
        in_match=False,
        total_matches=1,
        playlists={11: pl},
        matches=[],
    )
    win.set_game_active(True)
    win.update_snapshot(snap)

    # Render smoke test
    pm = QPixmap(win._canvas.size())
    win._canvas.render(pm)
    assert not pm.isNull()

    # F9 unlock + eye toggle hides when locked and ghosts when unlocked
    win.set_locked(False)
    assert win._unlock_frame.isHidden() is False
    assert win._eye_btn.isHidden() is False
    assert win.windowOpacity() == pytest.approx(1.0)

    win._eye_btn.click()
    assert win.is_user_visible is False
    assert win.isVisible() is True
    assert win.windowOpacity() < 0.6

    win.set_locked(True)
    assert win.isVisible() is False

    win.set_locked(False)
    assert win.isVisible() is True
    win._eye_btn.click()
    assert win.is_user_visible is True
    win.set_locked(True)
    assert win.isVisible() is True
    win.close()


def test_rank_viewer_independent_horizontal_and_vertical_resize_handles(
    qapp: QApplication,
) -> None:
    from PySide6.QtCore import QPoint

    del qapp
    win = RankViewerWindow(
        x=100, y=100, ui_scale=1.0, height_scale=1.0, locked=False, user_visible=True
    )
    base_w = win._canvas.width()
    base_h = win._canvas.height()

    # Vertical-only stretch changes height without changing horizontal width (icons/fonts)
    win.set_height_scale(1.5, emit=True)
    assert win._canvas.width() == base_w
    assert win._canvas.height() > base_h

    # Horizontal-only scale changes width without changing vertical length
    tall_h = win._canvas.height()
    win.set_scale(1.25, emit=True)
    assert win._canvas.width() > base_w
    assert win._canvas.height() == tall_h

    # Verify Word-style 8-handle hit testing on canvas edges & corners
    w = win._canvas.width()
    h = win._canvas.height()
    assert win._canvas.hit_test_edge(QPoint(2, 2)) == "nw"
    assert win._canvas.hit_test_edge(QPoint(w // 2, 2)) == "n"
    assert win._canvas.hit_test_edge(QPoint(w - 2, 2)) == "ne"
    assert win._canvas.hit_test_edge(QPoint(w - 2, h // 2)) == "e"
    assert win._canvas.hit_test_edge(QPoint(w - 2, h - 2)) == "se"
    assert win._canvas.hit_test_edge(QPoint(w // 2, h - 2)) == "s"
    assert win._canvas.hit_test_edge(QPoint(2, h - 2)) == "sw"
    assert win._canvas.hit_test_edge(QPoint(2, h // 2)) == "w"
    assert win._canvas.hit_test_edge(QPoint(w // 2, h // 2)) is None
    win.close()


def test_rank_viewer_visibility_rules_searching_and_post_match(qapp: QApplication) -> None:
    from src.collectors.log_watcher import LaunchLogParser

    del qapp
    # Default mode: visible ONLY while searching or post-match (not idle in Main Menu).
    win = RankViewerWindow(
        x=100,
        y=100,
        locked=True,
        user_visible=True,
        show_on_searching=True,
        show_on_post_match=True,
        show_always=False,
    )
    win.set_game_active(True)
    assert win.isVisible() is False

    # Searching starts -> overlay fades in
    win.set_searching(True)
    assert win.isVisible() is True
    assert win._fading_out is False

    # Search cancelled / match starts -> overlay starts snappy fade-out and hides on finish
    win.set_searching(False)
    assert win._fading_out is True
    win._fade_anim.stop()
    win._on_fade_finished()
    assert win.isVisible() is False

    # Post-match -> overlay fades in
    win.set_post_match(True)
    assert win.isVisible() is True
    assert win._fading_out is False

    # Leave post-match -> overlay starts snappy fade-out and hides on finish
    win.set_post_match(False)
    assert win._fading_out is True
    win._fade_anim.stop()
    win._on_fade_finished()
    assert win.isVisible() is False

    # F9 unlock -> ALWAYS visible so checkboxes can be toggled
    win.set_locked(False)
    assert win.isVisible() is True
    win._cb_always.setChecked(True)
    win.set_locked(True)
    assert win.isVisible() is True
    win.close()

    # Verify LaunchLogParser tracks real RL StartMatchmaking & Searching.Cancel() lines
    parser = LaunchLogParser()
    parser.parse_events(
        "[0024.28] Matchmaking: StartMatchmaking at 2026-12-18 in EU5 for playlists 11 on game server "
    )
    assert parser.is_searching is True
    parser.parse_events("[0052.83] Matchmaking: OnlineGameMatchmaking_X_0::Searching.Cancel()")
    assert parser.is_searching is False

    # Connecting to a match server (`ip:port/MENU_Main_p`) must NOT trigger menu_entered
    before_menu = parser.menu_entered_count
    parser.parse_events("[0041.78] DevNet: Browse: 35.180.174.17:9045/MENU_Main_p?Name=AlexBalastegui")
    assert parser.menu_entered_count == before_menu

    # Leaving post-match to local Main Menu (`Browse: MENU_Main_p`, `LoadMap: MENU_Main_p`, or Rich Presence) MUST trigger menu_entered
    parser.parse_events("[0352.41] DevNet: Browse: MENU_Main_p?closed?Name=AlexBalastegui")
    assert parser.menu_entered_count == before_menu + 1
    parser.parse_events("[0352.47] Log: LoadMap: MENU_Main_p?closed?Name=AlexBalastegui")
    assert parser.menu_entered_count == before_menu + 2
    parser.parse_events("[0353.07] DevOnline: Set rich presence to: Main Menu data: Menu")
    assert parser.menu_entered_count == before_menu + 3


def test_stats_api_emits_match_destroyed_signal_on_lobby_exit(qapp: QApplication) -> None:
    from src.collectors.stats_api_client import StatsApiClientWorker

    del qapp

    class _FakeSocket:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = list(chunks)

        def recv(self, _bufsize: int) -> bytes:
            return self._chunks.pop(0) if self._chunks else b""

    worker = StatsApiClientWorker()
    destroyed: list[str] = []
    ended: list[object] = []
    worker.match_destroyed.connect(destroyed.append)
    worker.match_ended.connect(ended.append)

    payload = (
        '{"Event":"MatchDestroyed","Data":"{\\"MatchGuid\\":\\"D360F77C11F1FAC88E7B449085745828\\"}"}\n'
    ).encode("utf-8")
    worker._read_loop(_FakeSocket([payload]))

    assert destroyed == ["D360F77C11F1FAC88E7B449085745828"]
    assert ended == []


def test_rank_viewer_no_shrink_on_f9_and_flush_right_edge(qapp: QApplication) -> None:
    from PySide6.QtCore import QPoint

    del qapp
    win = RankViewerWindow(
        x=99999,
        y=160,
        ui_scale=1.0,
        height_scale=1.0,
        locked=True,
        user_visible=True,
        show_always=True,
    )
    locked_canvas_size = win._canvas.size()

    # Right-edge clamping must be flush (left + width - canvas_w -> 0px gap!)
    screen = win.screen()
    if screen is not None:
        geo = screen.geometry()
        expected_right_x = geo.left() + geo.width() - win._canvas.width()
        assert win.x() == expected_right_x
        # Magnetic snap within 8px of right edge snaps cleanly to exact flush edge
        snapped = win._snap_to_screen_edges(QPoint(expected_right_x - 4, 160))
        assert snapped.x() == expected_right_x

    # Unlocking F9 must keep canvas dimensions 100% identical (no shrink jump)
    win.set_locked(False)
    assert win._canvas.size() == locked_canvas_size
    win.set_locked(True)
    assert win._canvas.size() == locked_canvas_size
    win.close()


def test_rank_viewer_progress_bar_flush_with_caps_and_zero_bleed(qapp) -> None:
    """Vertical progress bar must touch both 45° cap bevels with zero gap and zero bleed behind caps."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    from src.rank_thresholds import compute_rank_progress
    from src.ui.rank_viewer_window import _RankViewerCanvas

    del qapp
    canvas = _RankViewerCanvas()
    canvas.set_dimensions(1.0, 1.0)
    prog = compute_rank_progress(11, 1385)  # mid-division (~0.5..0.75 fill)
    canvas.set_progress(prog, playlist_label="2v2")

    img = QImage(canvas.size(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    canvas.render(img)

    w = canvas.width()
    h = canvas.height()
    sx = w - 54
    track_mid_x = sx - 3  # center of the 7px vertical bar

    # At x = sx - 3:
    # - top bevel diagonal is at y = 38 + (22 - 3) = 57
    # - bottom bevel diagonal is at y = (h - 38) - (22 - 3) = h - 57
    # 1) Just BELOW the top bevel (y = 59): track background must be painted (opaque, zero gap!)
    top_below = img.pixelColor(track_mid_x, 59)
    assert top_below.alpha() >= 200

    # 2) Just ABOVE the bottom bevel (y = h - 59): cyan progress fill must reach flush (zero gap!)
    bot_above = img.pixelColor(track_mid_x, h - 59)
    assert bot_above.alpha() >= 200
    assert bot_above.blue() > 170 and bot_above.green() > 110

    # 3) Strictly INSIDE bottom cap along the same column (y = h - 42):
    #    must be pure dark card color (NO bright cyan bleed through the alpha-240 cap!)
    inside_bot_cap = img.pixelColor(track_mid_x, h - 42)
    assert inside_bot_cap.blue() < 40 and inside_bot_cap.green() < 30

    # 4) Strictly INSIDE top cap along the same column (y = 42): pure dark card color
    inside_top_cap = img.pixelColor(track_mid_x, 42)
    assert inside_top_cap.blue() < 40 and inside_top_cap.green() < 30

    # 5) Test fractional UI scales (0.97x and 1.07x): ZERO 1px vertical seam along `sx`
    #    between top/bottom caps, cyan fill, and right sidebar!
    for frac_scale in (0.97, 1.07):
        canvas.set_dimensions(frac_scale, 1.0)
        img_f = QImage(canvas.size(), QImage.Format.Format_ARGB32_Premultiplied)
        img_f.fill(Qt.GlobalColor.transparent)
        canvas.render(img_f)

        wf = canvas.width()
        hf = canvas.height()
        sxf = wf - max(36, round(54.0 * frac_scale))

        # Bottom cap meets right sidebar at exact integer `sxf`: both sides fully opaque (alpha >= 230)
        left_cap_px = img_f.pixelColor(sxf - 1, hf - 20)
        right_side_px = img_f.pixelColor(sxf, hf - 20)
        assert left_cap_px.alpha() >= 230
        assert right_side_px.alpha() >= 230

        # Cyan progress fill meets right sidebar directly at `sxf - 1` (no 1px dark gap!)
        fill_right_edge_px = img_f.pixelColor(sxf - 1, hf - round(38 * frac_scale) - round(22 * frac_scale) - 10)
        assert fill_right_edge_px.alpha() >= 220
        assert fill_right_edge_px.blue() > 170 and fill_right_edge_px.green() > 110

        # Immediately inside the dark right sidebar (`x = sxf`) alongside the bottom bevel:
        # must be pure dark sidebar color with ZERO 1px cyan glow overhang!
        sidebar_bevel_px = img_f.pixelColor(sxf, hf - round(38 * frac_scale) - 4)
        assert sidebar_bevel_px.blue() < 25 and sidebar_bevel_px.green() < 20

    canvas.close()


def test_rank_viewer_f9_drawer_uses_dark_style_and_auto_flips_at_bottom(qapp) -> None:
    from src.ui.overlay_controls import F9_DRAWER_BG

    del qapp
    win = RankViewerWindow(
        x=100,
        y=99999,
        ui_scale=1.0,
        height_scale=1.0,
        locked=False,
        user_visible=True,
        show_always=True,
    )
    try:
        assert F9_DRAWER_BG in win._unlock_frame.styleSheet()
        screen = win.screen()
        if screen is not None:
            geo = screen.geometry()
            # Parked at bottom of screen -> F9 drawer flips to top while canvas stays flush at bottom!
            assert win.unlock_dock == "top"
            assert win.y() + win._canvas.y() == geo.top() + geo.height() - win._canvas.height()
    finally:
        win.close()


def test_update_thresholds_parser_from_browser_text(tmp_path) -> None:
    from tools.update_thresholds import (
        parse_distribution_text_or_html,
        update_thresholds_file,
    )

    sample_text = "\n".join(
        [
            "Bronze I\t0 - 118\t126 - 137\t140 - 156\t157 - 174",
            "Bronze II\t164 - 178\t181 - 197\t198 - 216\t217 - 221",
            "Bronze III\t226 - 238\t239 - 257\t258 - 276\t277 - 280",
            "Silver I\t288 - 298\t299 - 317\t318 - 336\t337 - 341",
            "Silver II\t351 - 358\t359 - 377\t378 - 396\t397 - 403",
            "Silver III\t410 - 418\t419 - 437\t438 - 456\t457 - 462",
            "Gold I\t469 - 478\t479 - 497\t498 - 516\t517 - 523",
            "Gold II\t530 - 538\t539 - 557\t558 - 576\t577 - 585",
            "Gold III\t590 - 598\t599 - 617\t618 - 636\t637 - 644",
            "Champion III\t1,314 - 1,333\t1,335 - 1,365\t1,368 - 1,397\t1,402 - 1,419",
            "Supersonic Legend\t1,862+",
        ]
    )
    ranks = parse_distribution_text_or_html(sample_text)
    c3 = next(r for r in ranks if r["tier"] == 18)
    assert c3["divisions"]["III"] == {"min": 1368, "max": 1397}
    ssl = next(r for r in ranks if r["tier"] == 22)
    assert ssl["divisions"]["I"]["min"] == 1862

    out = tmp_path / "thresholds.json"
    update_thresholds_file({11: ranks}, target_path=out, sync_dist=False)
    text = out.read_text(encoding="utf-8")
    assert '"Champion III"' in text
    assert '"III": {"min": 1368, "max": 1397}' in text


def test_update_thresholds_parser_from_trn_html_table_preserves_columns_and_negatives(
    tmp_path,
) -> None:
    from tools.update_thresholds import (
        detect_playlist_from_html,
        parse_distribution_text_or_html,
        update_thresholds_file,
    )

    sample_html = """
    <div class="dropdown__selected"><span class="label flex-1">Ranked Standard 3v3</span></div>
    <table class="trn-table"><tbody>
      <tr><td><div class="name">Supersonic Legend</div></td><td> — </td><td> — </td><td> — </td><td> — </td></tr>
      <tr><td><div class="name">Grand Champion III</div></td><td>1702 — 1737</td><td>1749 — 1771</td><td>1806 — 1806</td><td> — </td></tr>
      <tr><td><div class="name">Grand Champion II</div></td><td>1576 — 1598</td><td>1600 — 1636</td><td>1660 — 1660</td><td>1677 — 1699</td></tr>
      <tr><td><div class="name">Grand Champion I</div></td><td>1435 — 1458</td><td>1461 — 1494</td><td>1498 — 1534</td><td>1537 — 1565</td></tr>
      <tr><td><div class="name">Champion III</div></td><td>1315 — 1333</td><td>1335 — 1366</td><td>1371 — 1398</td><td>1402 — 1420</td></tr>
      <tr><td><div class="name">Champion II</div></td><td>1195 — 1213</td><td>1215 — 1236</td><td>1248 — 1280</td><td>1282 — 1300</td></tr>
      <tr><td><div class="name">Champion I</div></td><td>1075 — 1093</td><td>1095 — 1118</td><td>1128 — 1151</td><td>1162 — 1180</td></tr>
      <tr><td><div class="name">Diamond III</div></td><td>995 — 1003</td><td>1006 — 1026</td><td>1028 — 1049</td><td>1052 — 1065</td></tr>
      <tr><td><div class="name">Diamond II</div></td><td>915 — 923</td><td>925 — 947</td><td>952 — 952</td><td>972 — 980</td></tr>
      <tr><td><div class="name">Bronze I</div></td><td> — </td><td> — </td><td>142 — 156</td><td>162 — 172</td></tr>
      <tr><td><div class="name">Bronze II</div></td><td>-100 — 112</td><td>181 — 197</td><td>198 — 216</td><td>217 — 234</td></tr>
    </tbody></table>
    """
    assert detect_playlist_from_html(sample_html) == 13
    ranks = parse_distribution_text_or_html(sample_html)
    bronze1 = next(r for r in ranks if r["tier"] == 1)
    # Empty Div I & II must NOT shift Div III/IV into I/II
    assert "I" not in bronze1["divisions"]
    assert "II" not in bronze1["divisions"]
    assert bronze1["divisions"]["III"] == {"min": 142, "max": 156}
    assert bronze1["divisions"]["IV"] == {"min": 162, "max": 172}

    bronze2 = next(r for r in ranks if r["tier"] == 2)
    assert bronze2["divisions"]["I"] == {"min": -100, "max": 112}

    # Verify fallback preservation for empty cells when updating an existing file
    out = tmp_path / "thresholds.json"
    out.write_text(
        '{"13": {"name": "Ranked Standard (3v3)", "ranks": [{"tier": 22, "name": "Supersonic Legend", "divisions": {"I": {"min": 1864, "max": 2000}}}]}}',
        encoding="utf-8",
    )
    update_thresholds_file({13: ranks}, target_path=out, sync_dist=False)
    merged_text = out.read_text(encoding="utf-8")
    assert '"I": {"min": 1864, "max": 2000}' in merged_text
    assert '"III": {"min": 142, "max": 156}' in merged_text


def test_post_match_rank_overlay_stays_visible_on_play_again_reservation(
    qapp: QApplication,
) -> None:
    """When pressing Play Again on the post-match screen, Launch.log CheckReservation fires
    4-40s BEFORE MatchDestroyed leaves the scoreboard. Rank overlay MUST stay visible until
    MatchDestroyed (or actual match load), not disappear early on the reservation!"""
    from types import SimpleNamespace

    from src.main import TrackerController
    from src.models import MatchStartedEvent

    del qapp
    win = RankViewerWindow(
        locked=True,
        user_visible=True,
        show_on_searching=False,
        show_on_post_match=True,
        show_always=False,
    )
    try:
        win.set_game_active(True)
        win.set_post_match(True)
        assert win.is_post_match is True
        assert win.isVisible() is True

        started_calls: list[MatchStartedEvent] = []
        ocr_cancelled: list[bool] = []
        ctrl = SimpleNamespace(
            _rank_overlay=win,
            _cancel_ocr_timers=lambda: ocr_cancelled.append(True),
            _last_match_destroyed_monotonic=0.0,
            _session=SimpleNamespace(handle_match_started=started_calls.append),
        )

        # 1) Play Again reservation arrives while still on post-match scoreboard
        TrackerController._handle_match_started(
            ctrl,
            MatchStartedEvent(playlist_id=13, match_guid="RES-NEXT", is_reservation=True),
        )
        assert win.is_post_match is True
        assert win.isVisible() is True
        assert started_calls == []
        assert ocr_cancelled == []

        # 2) Actual new match load (StatsAPI MatchCreated -> is_reservation=False) hides post-match
        TrackerController._handle_match_started(
            ctrl,
            MatchStartedEvent(playlist_id=13, match_guid="GUID-NEXT", is_reservation=False),
        )
        assert win.is_post_match is False
        assert len(started_calls) == 1
        assert ocr_cancelled == [True]
    finally:
        win.close()
