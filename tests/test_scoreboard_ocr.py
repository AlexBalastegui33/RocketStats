"""Unit tests for the EAC-safe post-match scoreboard OCR parser."""

from __future__ import annotations

from src.collectors.scoreboard_ocr import (
    OcrLine,
    parse_competitive_menu_ocr_lines,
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

    # Wrong direction (OCR misread a negative delta on a Win) must be rejected!
    rejected = parse_scoreboard_ocr_lines(
        loss_lines,
        player_name="AlexBalastegui",
        expected_mmr=1445,
        expected_result="W",
    )
    assert rejected is None

    # Non-scoreboard menu text must be ignored.
    menu_lines = [
        OcrLine(x=100.0, y=200.0, h=24.0, text="PLAY ONLINE"),
        OcrLine(x=100.0, y=240.0, h=24.0, text="[ESTA] AlexBalastegui"),
    ]
    assert parse_scoreboard_ocr_lines(menu_lines, player_name="AlexBalastegui") is None


def test_parse_merged_single_line_ocr_from_real_logs() -> None:
    """Reproduces exact lines from rocketstats.log where OCR merges MMR + name + MVP."""
    # Match #1 log line: '+13 1455 [ESTA] AlexBalastegui @ 937'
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

    # Match #5 log line: '+12 1428 [ESTA] AlexBalastegui'
    lines_m5 = [
        OcrLine(x=400.0, y=60.0, h=20.0, text="SCOREBOARD"),
        OcrLine(x=120.0, y=190.0, h=28.0, text="+12 1428 [ESTA] AlexBalastegui"),
    ]
    r5 = parse_scoreboard_ocr_lines(
        lines_m5,
        player_name="AlexBalastegui",
        expected_mmr=1416,
        expected_result="W",
    )
    assert r5 is not None
    assert r5.mmr == 1428
    assert r5.delta == 12


def test_parse_competitive_menu_card_mmr() -> None:
    """Reproduces exact Play -> Competitive card OCR from rocketstats.log line 70."""
    lines = [
        OcrLine(x=420.0, y=180.0, h=22.0, text="DOUBLES"),
        OcrLine(x=430.0, y=220.0, h=20.0, text="GRAND CHAMPION I"),
        OcrLine(x=430.0, y=250.0, h=18.0, text="DIVISION I"),
        OcrLine(x=430.0, y=290.0, h=20.0, text="2v2"),
        OcrLine(x=440.0, y=330.0, h=24.0, text="1442 .i-"),
        OcrLine(x=900.0, y=290.0, h=20.0, text="HOOPS"),
        OcrLine(x=900.0, y=330.0, h=24.0, text="757 .i-"),
    ]
    res = parse_competitive_menu_ocr_lines(
        lines,
        playlist_id=11,
        expected_mmr=1455,
        expected_result="L",
    )
    assert res is not None
    assert res.mmr == 1442
