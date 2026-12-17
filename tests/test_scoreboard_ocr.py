"""Unit tests for the lean, scoreboard-only post-match OCR confirmer."""

from __future__ import annotations

from src.collectors.scoreboard_ocr import (
    OcrLine,
    is_main_menu_or_searching,
    parse_scoreboard_ocr_lines,
)


def test_parse_scoreboard_ocr_win_mmr_and_mvp() -> None:
    lines = [
        OcrLine(x=1294.0, y=255.0, h=21.0, text="SCOREBOARD"),
        OcrLine(x=1495.0, y=346.0, h=16.0, text="SCORE"),
        OcrLine(x=1633.0, y=345.0, h=17.0, text="GOALS"),
        OcrLine(x=639.0, y=405.0, h=24.0, text="+15 1456.i."),
        OcrLine(x=1027.0, y=385.0, h=30.0, text="[ESTA] AlexBalastegui"),
        OcrLine(x=1417.0, y=389.0, h=44.0, text="@ 818"),
        OcrLine(x=1497.0, y=477.0, h=24.0, text="488"),
        OcrLine(x=1497.0, y=670.0, h=24.0, text="464"),
    ]
    res = parse_scoreboard_ocr_lines(
        lines,
        player_name="AlexBalastegui",
        expected_mmr=1441,
        expected_result="W",
    )
    assert res is not None
    assert res.mmr == 1456
    assert res.delta == 15
    assert res.is_mvp is True


def test_parse_scoreboard_ocr_loss_and_plausibility_guards() -> None:
    loss_lines = [
        OcrLine(x=1294.0, y=255.0, h=21.0, text="SCOREBOARD"),
        OcrLine(x=1495.0, y=346.0, h=16.0, text="SCORE"),
        OcrLine(x=640.0, y=670.0, h=24.0, text="-16 1429 .i-"),
        OcrLine(x=1027.0, y=665.0, h=30.0, text="[ESTA] AlexBalastegui"),
        OcrLine(x=1497.0, y=670.0, h=24.0, text="464"),
    ]
    res = parse_scoreboard_ocr_lines(
        loss_lines,
        player_name="AlexBalastegui",
        expected_mmr=1445,
        expected_result="L",
    )
    assert res is not None
    assert res.mmr == 1429
    assert res.delta == -16
    assert res.is_mvp is None

    # Wrong direction (negative delta on a Win) must be rejected.
    rejected = parse_scoreboard_ocr_lines(
        loss_lines,
        player_name="AlexBalastegui",
        expected_mmr=1445,
        expected_result="W",
    )
    assert rejected is None


def test_parse_merged_single_line_ocr() -> None:
    lines_m1 = [
        OcrLine(x=400.0, y=60.0, h=20.0, text="SCOREBOARD"),
        OcrLine(x=520.0, y=140.0, h=18.0, text="SCORE"),
        OcrLine(x=120.0, y=190.0, h=28.0, text="+13 1455 [ESTA] AlexBalastegui @ 937"),
    ]
    r1 = parse_scoreboard_ocr_lines(
        lines_m1,
        player_name="AlexBalastegui",
        expected_mmr=1442,
        expected_result="W",
    )
    assert r1 is not None
    assert r1.mmr == 1455
    assert r1.delta == 13
    assert r1.is_mvp is True

    # Real bug from rocketstats.log line 120: prior un-reconciled -12 Loss left expected_mmr=1450,
    # then current Win gave '+11 1449' (1449 < 1450!). Explicit +11 delta MUST be accepted!
    lines_m3 = [
        OcrLine(x=400.0, y=60.0, h=20.0, text="SCOREBOARD"),
        OcrLine(x=520.0, y=140.0, h=18.0, text="SCORE"),
        OcrLine(x=120.0, y=190.0, h=28.0, text="+11 1449 [ESTA] AlexBalastegui"),
    ]
    r3 = parse_scoreboard_ocr_lines(
        lines_m3,
        player_name="AlexBalastegui",
        expected_mmr=1450,
        expected_result="W",
    )
    assert r3 is not None
    assert r3.mmr == 1449
    assert r3.delta == 11


def test_competitive_menu_screens_are_strictly_ignored() -> None:
    """Menus (e.g. Competitive playlist cards with 1438/757) must ALWAYS return None."""
    menu_lines = [
        OcrLine(x=90.0, y=30.0, h=30.0, text="COMPETITIVE"),
        OcrLine(x=90.0, y=65.0, h=26.0, text="UNRANKED"),
        OcrLine(x=760.0, y=130.0, h=22.0, text="1438"),
        OcrLine(x=480.0, y=318.0, h=22.0, text="DOUBLES"),
        OcrLine(x=410.0, y=385.0, h=22.0, text="757"),
        OcrLine(x=130.0, y=578.0, h=22.0, text="RUMBLE"),
        OcrLine(x=100.0, y=900.0, h=24.0, text="[ESTA] AlexBalastegui"),
    ]
    assert parse_scoreboard_ocr_lines(menu_lines, player_name="AlexBalastegui") is None


def test_spanish_scoreboard_and_main_menu_early_exit() -> None:
    """Spanish RL client headers work, and Main Menu/Queue triggers clean early-exit."""
    es_lines = [
        OcrLine(x=533.0, y=114.0, h=44.0, text="NARANJA"),
        OcrLine(x=1086.0, y=144.0, h=17.0, text="PUNTUACIÓN"),
        OcrLine(x=1224.0, y=144.0, h=17.0, text="GOLES"),
        OcrLine(x=533.0, y=383.0, h=43.0, text="AZUL"),
        OcrLine(x=310.0, y=544.0, h=29.0, text="1396 [ESTA] AlexBalastegui"),
        OcrLine(x=236.0, y=549.0, h=24.0, text="-10"),
    ]
    assert is_main_menu_or_searching(es_lines) is False
    res = parse_scoreboard_ocr_lines(
        es_lines,
        player_name="AlexBalastegui",
        expected_mmr=1427,
        expected_result="L",
    )
    assert res is not None
    assert res.mmr == 1396
    assert res.delta == -10

    searching_lines = [
        OcrLine(x=200.0, y=100.0, h=24.0, text="SEARCHING"),
        OcrLine(x=200.0, y=140.0, h=20.0, text="Searching for Competitive - Doubles in: Europe"),
        OcrLine(x=200.0, y=180.0, h=20.0, text="@ CANCEL SEARCH"),
    ]
    assert is_main_menu_or_searching(searching_lines) is True
    assert parse_scoreboard_ocr_lines(searching_lines, player_name="AlexBalastegui") is None


def test_parse_slashed_zero_ocr_lookalikes_from_real_match() -> None:
    """Reproduces 11:58 real match where RL's slashed '0' was read as '@' ('14@7') and 'Ü' ('141Ü')."""
    lines = [
        OcrLine(x=407.0, y=75.0, h=24.0, text="WINNER"),
        OcrLine(x=321.0, y=117.0, h=43.0, text="S BLUE"),
        OcrLine(x=958.0, y=144.0, h=17.0, text="SCORE"),
        OcrLine(x=881.0, y=188.0, h=44.0, text="@ 683"),
        OcrLine(x=107.0, y=204.0, h=23.0, text="+11 14@7.i. [ESTA] AlexBalastegui"),
        OcrLine(x=490.0, y=260.0, h=30.0, text="[AAL] aliyo"),
        OcrLine(x=108.0, y=280.0, h=23.0, text="+17 141Ü"),
    ]
    res = parse_scoreboard_ocr_lines(
        lines,
        player_name="AlexBalastegui",
        expected_mmr=1396,
        expected_result="W",
    )
    assert res is not None
    assert res.mmr == 1407
    assert res.delta == 11
    assert res.is_mvp is True

    # Also verify '141Ü' repairs cleanly to 1410 for another player row
    res_teammate = parse_scoreboard_ocr_lines(
        lines,
        player_name="aliyo",
        expected_mmr=1393,
        expected_result="W",
    )
    assert res_teammate is not None
    assert res_teammate.mmr == 1410
    assert res_teammate.delta == 17
