from itertools import combinations, groupby

import pytest
from shapely.geometry import Polygon

from pyfit.geometry import Part, Sheet
from pyfit.packer import pack


def _assert_no_overlaps_per_sheet(result):
    by_sheet = sorted(result.placements, key=lambda p: p.sheet_index)
    for _, group in groupby(by_sheet, key=lambda p: p.sheet_index):
        polygons = [Polygon(p.polygon) for p in group]
        for a, b in combinations(polygons, 2):
            assert a.intersection(b).area < 1e-9


def _assert_within_sheet_bounds(result, sheet):
    for placement in result.placements:
        xs = [x for x, y in placement.polygon]
        ys = [y for x, y in placement.polygon]
        assert min(xs) >= -1e-6
        assert max(xs) <= sheet.width + 1e-6
        assert min(ys) >= -1e-6
        assert max(ys) <= sheet.height + 1e-6


def test_unit_squares_pack_perfectly_onto_an_exactly_sized_sheet():
    # six unit squares have exactly the area of a 3x2 sheet, and are
    # perfectly tileable -- this is a strong check that the candidate
    # point search finds the tight-fitting positions, not just any
    # valid ones
    square = [(0, 0), (1, 0), (1, 1), (0, 1)]
    parts = [Part(name="sq", polygon=square, quantity=6, allow_mirror=False)]
    sheet = Sheet(width=3, height=2)

    result = pack(parts, sheet, rotation_step_degrees=90)

    assert result.sheets_used == 1
    assert result.utilization_by_sheet[0] == pytest.approx(1.0)
    assert len(result.placements) == 6
    _assert_no_overlaps_per_sheet(result)
    _assert_within_sheet_bounds(result, sheet)


def test_triangles_all_get_placed_without_overlap_or_going_out_of_bounds():
    triangle = [(0, 0), (3, 0), (0, 4)]
    parts = [Part(name="tri", polygon=triangle, quantity=10, allow_mirror=True)]
    sheet = Sheet(width=6, height=8)

    result = pack(parts, sheet, rotation_step_degrees=15)

    assert len(result.placements) == 10
    _assert_no_overlaps_per_sheet(result)
    _assert_within_sheet_bounds(result, sheet)


def test_mixed_shapes_all_get_placed_without_overlap():
    square = [(0, 0), (1, 0), (1, 1), (0, 1)]
    triangle = [(0, 0), (1, 0), (0, 1)]
    parts = [
        Part(name="sq", polygon=square, quantity=3, allow_mirror=False),
        Part(name="tri", polygon=triangle, quantity=5, allow_mirror=True),
    ]
    sheet = Sheet(width=5, height=5)

    result = pack(parts, sheet, rotation_step_degrees=30)

    assert len(result.placements) == 8
    _assert_no_overlaps_per_sheet(result)
    _assert_within_sheet_bounds(result, sheet)


def test_mirror_disallowed_part_is_never_mirrored():
    triangle = [(0, 0), (2, 0), (0, 1)]  # scalene -- mirroring is a real, detectable change
    parts = [Part(name="tri", polygon=triangle, quantity=8, allow_mirror=False)]
    sheet = Sheet(width=6, height=6)

    result = pack(parts, sheet, rotation_step_degrees=30)

    assert len(result.placements) == 8
    assert all(not p.mirrored for p in result.placements)


def test_overflow_to_multiple_sheets_when_parts_dont_fit_on_one():
    square = [(0, 0), (1, 0), (1, 1), (0, 1)]
    parts = [Part(name="sq", polygon=square, quantity=5, allow_mirror=False)]
    sheet = Sheet(width=2, height=2)  # only room for 4 unit squares per sheet

    result = pack(parts, sheet, rotation_step_degrees=90)

    assert result.sheets_used == 2
    assert len(result.placements) == 5
    _assert_no_overlaps_per_sheet(result)


def test_part_too_large_for_an_empty_sheet_raises_a_clear_error():
    huge_square = [(0, 0), (10, 0), (10, 10), (0, 10)]
    parts = [Part(name="huge", polygon=huge_square, quantity=1, allow_mirror=False)]
    sheet = Sheet(width=2, height=2)

    with pytest.raises(ValueError, match="does not fit"):
        pack(parts, sheet, rotation_step_degrees=90)


def test_scrap_on_an_earlier_sheet_is_reused_instead_of_opening_a_new_one():
    # constructed (and confirmed against a from-scratch "try only the
    # last sheet" variant) so the two algorithms genuinely disagree:
    # "big" leaves a 1-wide strip on sheet 0 -- plenty of room for
    # "small" -- while "med" (processed next, since its area is smaller
    # than "big"'s but doesn't fit in that 1-wide strip) fills sheet 1
    # so tightly that "small" doesn't fit there. A packer that only ever
    # tries the most-recently-opened sheet is forced to open a 3rd sheet
    # for "small"; one that reuses earlier scrap fits everything on 2.
    sheet = Sheet(width=3, height=2)
    big = [(0, 0), (2, 0), (2, 2), (0, 2)]
    med = [(0, 0), (2.5, 0), (2.5, 1.5), (0, 1.5)]
    small = [(0, 0), (0.6, 0), (0.6, 0.6), (0, 0.6)]
    parts = [
        Part(name="big", polygon=big, quantity=1, allow_mirror=False),
        Part(name="med", polygon=med, quantity=1, allow_mirror=False),
        Part(name="small", polygon=small, quantity=1, allow_mirror=False),
    ]

    result = pack(parts, sheet, rotation_step_degrees=90)

    assert result.sheets_used == 2
    small_placement = next(p for p in result.placements if p.part_name == "small")
    assert small_placement.sheet_index == 0
    _assert_no_overlaps_per_sheet(result)
    _assert_within_sheet_bounds(result, sheet)


def test_on_progress_fires_at_least_once_per_placed_instance():
    square = [(0, 0), (1, 0), (1, 1), (0, 1)]
    parts = [Part(name="sq", polygon=square, quantity=6, allow_mirror=False)]
    sheet = Sheet(width=3, height=2)
    calls = []

    result = pack(
        parts,
        sheet,
        rotation_step_degrees=90,
        on_progress=lambda placed, total, sheet_index: calls.append((placed, total, sheet_index)),
    )

    assert result.sheets_used == 1
    assert len(calls) >= 6  # at least once per instance; more if a sheet retry happens
    assert all(total == 6 for _, total, _ in calls)
    # placed counts are non-decreasing and start at 0 (nothing placed yet
    # for the very first call)
    assert calls[0][0] == 0
    assert [c[0] for c in calls] == sorted(c[0] for c in calls)
    assert calls[-1][0] == 5  # last call happens before the 6th (final) instance is placed


def test_on_progress_reports_a_higher_sheet_index_when_earlier_sheets_are_full():
    # same fixture as the scrap-reuse test above: "small" has to be
    # offered sheet 0 (where it fits) after "med" fills sheet 1, so
    # on_progress should see sheet_index 0 among its calls for "small",
    # not just whatever the previous part happened to end on
    sheet = Sheet(width=3, height=2)
    big = [(0, 0), (2, 0), (2, 2), (0, 2)]
    med = [(0, 0), (2.5, 0), (2.5, 1.5), (0, 1.5)]
    small = [(0, 0), (0.6, 0), (0.6, 0.6), (0, 0.6)]
    parts = [
        Part(name="big", polygon=big, quantity=1, allow_mirror=False),
        Part(name="med", polygon=med, quantity=1, allow_mirror=False),
        Part(name="small", polygon=small, quantity=1, allow_mirror=False),
    ]
    sheet_indices_seen = []

    pack(
        parts,
        sheet,
        rotation_step_degrees=90,
        on_progress=lambda placed, total, sheet_index: sheet_indices_seen.append(sheet_index),
    )

    assert 0 in sheet_indices_seen
    assert max(sheet_indices_seen) >= 1


# pyLair's frequency-2 icosahedron panels (radius 1), with irrational
# coordinates -- see tests/test_pairing.py
_EDGE = (5**0.5 - 1) / 2
_LEG = 0.546533058
_EQUILATERAL = [(0.0, 0.0), (_EDGE, 0.0), (_EDGE / 2, _EDGE * 3**0.5 / 2)]
_ISOSCELES = [(0.0, 0.0), (_EDGE, 0.0), (_EDGE / 2, (_LEG**2 - (_EDGE / 2) ** 2) ** 0.5)]


def _check_placements(result, expected):
    got = [(p.part_name, p.position, p.rotation_degrees, p.mirrored) for p in result.placements]
    assert len(got) == len(expected)
    for (name, position, rotation, mirrored), (e_name, e_position, e_rotation, e_mirrored) in zip(
        got, expected
    ):
        assert (name, rotation, mirrored) == (e_name, e_rotation, e_mirrored)
        assert position == pytest.approx(e_position, abs=1e-9)


def test_default_packing_output_is_unchanged():
    # Golden values for pack()'s default (the "left" priority, by each
    # outline's leftmost vertex, with precise contact). If this fails, the change altered default behavior, and
    # published results (sheet counts, utilizations, placement reports)
    # need re-running.
    parts = [Part("iso", _ISOSCELES, 4), Part("equi", _EQUILATERAL, 4)]

    result = pack(parts, Sheet(width=2.0, height=2.0), rotation_step_degrees=30)

    assert result.sheets_used == 1
    assert result.utilization_by_sheet[0] == pytest.approx(0.3046962796356756, abs=1e-12)
    _check_placements(
        result,
        [
            ("equi", (0.0, 0.0), 0.0, False),
            ("equi", (0.0, 0.356822091), 30.0, False),
            ("equi", (0.0, 0.974856079), 0.0, False),
            ("equi", (0.0, 1.33167817), 30.0, False),
            ("iso", (0.280071927, 0.813156477), 330.0, False),
            ("iso", (0.906960426, 2.0), 180.0, False),
            ("iso", (0.309016995, 0.535233135), 300.0, False),
            ("iso", (0.927050983, 1.510089214), 180.0, False),
        ],
    )
    assert all(not str(c).startswith("-0.0") for p in result.placements for c in p.position)


def test_origin_priority_without_precise_contact_reproduces_earlier_pyfit():
    # Golden values recorded from pyFit before its default became the
    # "left" priority with precise contact (commit 6f5264e): the "origin"
    # priority on the coarse grid must still reproduce them exactly.
    from pyfit.geometry import polygon_area
    from pyfit.packer import _candidate_orientations, _pack_sequence

    parts = [Part("iso", _ISOSCELES, 4), Part("equi", _EQUILATERAL, 4)]
    instances = [part for part in parts for _ in range(part.quantity)]
    instances.sort(key=lambda p: polygon_area(p.polygon), reverse=True)
    orientations = [list(_candidate_orientations(p, 30)) for p in instances]

    result = _pack_sequence(instances, orientations, Sheet(width=2.0, height=2.0), "origin")

    assert result.utilization_by_sheet[0] == pytest.approx(0.3046962796356756, abs=1e-12)
    _check_placements(
        result,
        [
            ("equi", (0.0, 0.0), 0.0, False),
            ("equi", (0.0, 0.356821904), 30.0, False),
            ("equi", (0.0, 0.974856), 0.0, False),
            ("equi", (0.0, 1.331677904), 30.0, False),
            ("iso", (0.280072171, 0.813156213), 330.0, False),
            ("iso", (0.288926328, 2.0), 180.0, True),
            ("iso", (0.309016953, 1.510089069), 180.0, True),
            ("iso", (0.309017066, 0.535233135), 300.0, False),
        ],
    )


@pytest.mark.parametrize(
    ("width", "height", "quantity", "sheet"),
    [(1.0, 1.0, 6, (3.0, 2.0)), (6.0, 4.0, 2, (6.0, 8.0)), (3.0, 4.0, 4, (6.0, 8.0))],
)
def test_rectangles_and_squares_still_tile_exactly(width, height, quantity, sheet):
    # Each job tiles its sheet exactly with upright parts. Ranking positions
    # by bounding-box corners instead of the outline's leftmost vertex fails
    # all three: a tilted square or 3x4 rectangle has a bounding box reaching
    # lower than any upright position (though the part itself doesn't), and
    # breaking ties toward the narrower outline stands a 6x4 rectangle on end.
    rectangle = [(0.0, 0.0), (width, 0.0), (width, height), (0.0, height)]

    result = pack([Part("r", rectangle, quantity)], Sheet(*sheet), 15)

    assert result.sheets_used == 1
    assert result.utilization_by_sheet == [pytest.approx(1.0)]
    assert {p.rotation_degrees for p in result.placements} == {0.0}


def test_precise_contact_lets_parts_with_irrational_coordinates_sit_flush():
    # Two copies of a parallelogram made of two equilateral panels, stood
    # on end: the second can only sit flush on top of the first if a
    # sliver of overlap from rounding the no-fit polygon is tolerated.
    # Plain packing rejects that position (and puts the second copy
    # elsewhere); precise contact accepts it.
    from pyfit.packer import _pack_sequence
    from pyfit.pairing import pair_triangles

    sheet = Sheet(width=2.0, height=2.0)
    parts, _ = pair_triangles([Part("e", _EQUILATERAL, 4)], "shortest", "pairs", sheet)
    instances = [parts[0], parts[0]]
    orientations = [[(90.0, False)], [(90.0, False)]]

    plain = _pack_sequence(instances, orientations, sheet, "left")
    precise = _pack_sequence(instances, orientations, sheet, "left", precise_contact=True)

    first, second = precise.placements
    assert first.position[0] == pytest.approx(second.position[0])
    assert second.position[1] - first.position[1] == pytest.approx(_EDGE)
    assert plain.placements[1].position[1] - plain.placements[0].position[1] != pytest.approx(_EDGE)
    _assert_no_overlaps_per_sheet_within(precise, 1e-7)


def _assert_no_overlaps_per_sheet_within(result, tolerance):
    by_sheet = sorted(result.placements, key=lambda p: p.sheet_index)
    for _, group in groupby(by_sheet, key=lambda p: p.sheet_index):
        for a, b in combinations([Polygon(p.polygon) for p in group], 2):
            assert a.intersection(b).area < tolerance


@pytest.mark.parametrize("priority", ["left", "bottom", "envelope"])
def test_bounding_box_priorities_put_the_first_part_in_the_corner(priority):
    # whatever the part's local origin, a lone part ends up touching the
    # sheet's corner under every bounding-box priority
    from pyfit.packer import _pack_sequence

    offset_triangle = [(5.0, 5.0), (6.0, 5.0), (5.0, 7.0)]
    part = Part("t", offset_triangle, 1)
    result = _pack_sequence([part], [[(0.0, False), (90.0, False)]], Sheet(3.0, 3.0), priority)

    xs = [x for x, _ in result.placements[0].polygon]
    ys = [y for _, y in result.placements[0].polygon]
    assert min(xs) == pytest.approx(0.0, abs=1e-9)
    assert min(ys) == pytest.approx(0.0, abs=1e-9)


def test_an_unknown_priority_is_refused():
    from pyfit.packer import _pack_sequence

    with pytest.raises(ValueError, match="priority"):
        _pack_sequence([], [], Sheet(1.0, 1.0), "diagonal")
