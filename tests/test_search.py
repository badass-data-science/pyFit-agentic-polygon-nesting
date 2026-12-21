import math
from itertools import combinations

import pytest
from shapely.geometry import Polygon

from pyfit.geometry import NestResult, Part, Placement, Sheet
from pyfit.packer import pack
from pyfit.search import BASELINE, layout_score, search, sheet_envelopes, strategies

EDGE = (math.sqrt(5) - 1) / 2
LEG = 0.546533058
EQUILATERAL = [(0.0, 0.0), (EDGE, 0.0), (EDGE / 2, EDGE * math.sqrt(3) / 2)]
ISOSCELES = [(0.0, 0.0), (EDGE, 0.0), (EDGE / 2, math.sqrt(LEG**2 - (EDGE / 2) ** 2))]
SQUARE = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]

# Two parts can share an edge with an overlap this small (from rounding the
# no-fit polygon) under the search's precise contact; see packer.py's
# CONTACT_DEPTH_TOLERANCE.
OVERLAP_AREA_TOLERANCE = 1e-7


def _assert_valid(result, sheet, expected_parts):
    assert len(result.placements) == expected_parts
    for sheet_index in range(result.sheets_used):
        shapes = [Polygon(p.polygon) for p in result.placements if p.sheet_index == sheet_index]
        assert shapes, "no sheet should be empty"
        for shape in shapes:
            minx, miny, maxx, maxy = shape.bounds
            assert minx >= -1e-9 and miny >= -1e-9
            assert maxx <= sheet.width + 1e-9 and maxy <= sheet.height + 1e-9
        for a, b in combinations(shapes, 2):
            assert a.intersection(b).area < OVERLAP_AREA_TOLERANCE


def _placement(sheet_index, polygon):
    return Placement("p", sheet_index, (0.0, 0.0), 0.0, False, polygon)


def test_sheet_envelopes_and_score():
    sheet = Sheet(4.0, 2.0)
    result = NestResult(
        sheets_used=2,
        placements=[
            _placement(0, [(0, 0), (4, 0), (4, 2), (0, 2)]),
            _placement(1, [(0, 0), (1, 0), (1, 1), (0, 1)]),
            _placement(1, [(1, 0), (2, 0), (2, 0.5), (1, 0.5)]),
        ],
        utilization_by_sheet=[1.0, 1.5 / 8],
    )

    assert sheet_envelopes(result) == [(4.0, 2.0), (2.0, 1.0)]
    # 2 sheets, plus the average of the last sheet's utilization (1.5/8)
    # and its envelope's share of the sheet (2/8)
    assert layout_score(result, sheet) == pytest.approx(2 + (1.5 / 8 + 2 / 8) / 2)


def test_fewer_sheets_always_score_better():
    sheet = Sheet(1.0, 1.0)
    full_one_sheet = NestResult(1, [_placement(0, [(0, 0), (1, 0), (1, 1), (0, 1)])], [1.0])
    tiny_two_sheets = NestResult(
        2,
        [
            _placement(0, [(0, 0), (0.1, 0), (0.1, 0.1), (0, 0.1)]),
            _placement(1, [(0, 0), (0.1, 0), (0.1, 0.1), (0, 0.1)]),
        ],
        [0.01, 0.01],
    )
    assert layout_score(full_one_sheet, sheet) < layout_score(tiny_two_sheets, sheet)


def test_pairing_finds_the_hand_laid_strip_layout_for_dome_panels():
    # A reader's hand layout of frequency-2 dome panels: 8 equilateral and
    # 13 isosceles triangles fit one 2x2 sheet as strips of alternating
    # triangles, 78.4% used. Plain bottom-left-fill needs two sheets.
    sheet = Sheet(2.0, 2.0)
    parts = [Part("iso", ISOSCELES, 13), Part("equi", EQUILATERAL, 8)]

    result = search(parts, sheet, pair=True)

    assert result.sheets_used == 1
    assert result.utilization_by_sheet[0] == pytest.approx(0.784, abs=5e-4)
    _assert_valid(result, sheet, 21)
    assert result.search["strategy"]["pair_triangles"] == "shortest"
    # the equilateral panel pairs the same way across any edge, and the
    # isosceles one's "middle" edge is one of its two equal shortest legs,
    # so the quick paired search tries two rules, in two part orders
    assert result.search["runs"] == 4


def test_the_quick_paired_search_picks_the_edge_that_suits_the_triangle():
    # 3-4-5 right triangles pair into 3x4 rectangles only across their
    # longest edge; four rectangles fill a 6x8 sheet exactly
    sheet = Sheet(6.0, 8.0)
    result = search([Part("rt", [(0, 0), (3, 0), (0, 4)], 10)], sheet, pair=True)

    assert result.sheets_used == 2
    assert result.utilization_by_sheet[0] == pytest.approx(1.0)
    assert result.search["strategy"]["pair_triangles"] == "longest"
    _assert_valid(result, sheet, 10)


def test_pairing_leaves_one_offcut_for_the_sixteen_panel_job():
    sheet = Sheet(2.0, 2.0)
    parts = [Part("iso", ISOSCELES, 8), Part("equi", EQUILATERAL, 8)]

    result = search(parts, sheet, pair=True)

    assert result.sheets_used == 1
    _assert_valid(result, sheet, 16)
    # four strips 2.5 edges long: the rest of the sheet is one strip of offcut
    width, height = result.search["envelope_by_sheet"][0]
    assert width == pytest.approx(2.5 * EDGE)
    assert height <= 2.0


def test_the_first_run_of_a_multi_start_is_plain_pyfit_and_never_beaten_by_the_result():
    sheet = Sheet(3.0, 3.0)
    parts = [
        Part("tri", [(0, 0), (1.3, 0), (0, 0.9)], 7, allow_mirror=False),
        Part("sq", SQUARE, 3),
    ]

    plain = pack(parts, sheet, rotation_step_degrees=30)
    result = search(parts, sheet, rotation_step_degrees=30, restarts=3)

    assert result.search["first_run_score"] == pytest.approx(layout_score(plain, sheet))
    assert result.search["score"] <= result.search["first_run_score"]
    assert result.search["runs"] == 4
    _assert_valid(result, sheet, 10)
    # mirror images stay forbidden through every strategy
    assert not any(p.mirrored for p in result.placements if p.part_name == "tri")


def test_annealing_starts_from_the_best_multi_start_layout_and_only_keeps_improvements():
    sheet = Sheet(4.0, 3.0)
    parts = [
        Part("sq", SQUARE, 5),
        Part("tri", [(0, 0), (1.3, 0), (0, 0.9)], 9, allow_mirror=False),
        Part("L", [(0, 0), (1.2, 0), (1.2, 0.4), (0.4, 0.4), (0.4, 1), (0, 1)], 4),
    ]

    result = search(parts, sheet, pair=True, restarts=2, anneal_iterations=40, seed=3)

    s = result.search
    assert s["runs"] == 43
    assert s["score"] <= s["multi_start_score"] <= s["first_run_score"]
    assert s["annealing_improved"] == (s["score"] < s["multi_start_score"])
    assert layout_score(result, sheet) == pytest.approx(s["score"])
    _assert_valid(result, sheet, 18)


def test_enough_restarts_are_never_worse_than_the_quick_paired_search():
    # the quick paired runs come straight after the plain run in a
    # multi-start, so six restarts cover all of them (here the quick
    # search beats plain pyFit, so the multi-start must find that too)
    sheet = Sheet(4.0, 3.0)
    parts = [
        Part("sq", SQUARE, 5),
        Part("tri", [(0, 0), (1.3, 0), (0, 0.9)], 9, allow_mirror=False),
    ]

    quick = search(parts, sheet, rotation_step_degrees=30, pair=True)
    multi = search(parts, sheet, rotation_step_degrees=30, pair=True, restarts=6)

    assert quick.search["score"] < multi.search["first_run_score"]
    assert multi.search["score"] <= quick.search["score"]


def test_the_same_seed_gives_the_same_layout():
    sheet = Sheet(3.0, 3.0)
    parts = [Part("tri", [(0, 0), (1.3, 0), (0, 0.9)], 6), Part("sq", SQUARE, 2)]

    def run():
        result = search(parts, sheet, rotation_step_degrees=45, restarts=2, anneal_iterations=15)
        return [
            (p.part_name, p.position, p.rotation_degrees, p.mirrored) for p in result.placements
        ]

    assert run() == run()


def test_a_time_limit_stops_the_search_after_at_least_one_run():
    sheet = Sheet(3.0, 3.0)
    parts = [Part("tri", [(0, 0), (1.3, 0), (0, 0.9)], 6)]

    result = search(parts, sheet, restarts=50, time_limit_seconds=1e-9)

    assert result.search["stopped_early"] is True
    assert result.search["runs"] == 1
    _assert_valid(result, sheet, 6)


def test_progress_reports_count_runs_upward():
    sheet = Sheet(3.0, 3.0)
    parts = [Part("tri", [(0, 0), (1.3, 0), (0, 0.9)], 4)]
    calls = []

    search(
        parts,
        sheet,
        rotation_step_degrees=90,
        restarts=2,
        anneal_iterations=3,
        on_progress=lambda *args: calls.append(args),
    )

    assert calls
    assert all(planned == 6 for _, planned, _, _, _ in calls)
    progress = [run + placed / total for run, _, placed, total, _ in calls]
    assert progress == sorted(progress)


def test_strategies_start_with_plain_pyfit_and_contain_no_duplicates():
    sheet = Sheet(2.0, 2.0)
    parts = [Part("iso", ISOSCELES, 13), Part("equi", EQUILATERAL, 8)]

    for pair in (False, True):
        plan = strategies(parts, sheet, 15.0, pair, 0)
        assert plan[0] == BASELINE
        assert len(plan) == len(set(plan))


def test_bad_search_options_are_refused():
    sheet = Sheet(1.0, 1.0)
    parts = [Part("sq", SQUARE, 1)]
    with pytest.raises(ValueError, match="zero or more"):
        search(parts, sheet, restarts=-1)
    with pytest.raises(ValueError, match="time_limit"):
        search(parts, sheet, restarts=1, time_limit_seconds=0)


def test_pairing_other_shapes_puts_eight_l_shapes_on_one_sheet():
    # two L shapes with equal arms make a 3x2 rectangle, and four of those
    # fill a 6x4 sheet; plain pyFit needs a second sheet
    sheet = Sheet(6.0, 4.0)
    parts = [Part("L", [(0, 0), (2, 0), (2, 1), (1, 1), (1, 2), (0, 2)], 8, allow_mirror=False)]

    result = search(parts, sheet, pair=True)

    assert result.sheets_used == 1
    assert result.utilization_by_sheet[0] == pytest.approx(1.0)
    assert result.search["strategy"]["pair_other_shapes"] is True
    _assert_valid(result, sheet, 8)
    assert not any(p.mirrored for p in result.placements)
