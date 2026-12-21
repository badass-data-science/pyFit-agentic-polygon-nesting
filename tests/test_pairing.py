import math
from itertools import combinations

import pytest
from shapely.geometry import Polygon
from shapely.ops import unary_union

from pyfit.geometry import Part, Placement, Sheet, transform_polygon
from pyfit.pairing import (
    PAIR_EDGE_RULES,
    STRIP_RULES,
    longest_strip,
    pair_parts,
    pair_polygon,
    pair_shape,
    pair_triangles,
    unpair_placements,
)

# pyLair's frequency-2 icosahedron panels (radius 1): an equilateral
# triangle with side 1/phi and an isosceles one with two 0.546533058 legs
# and the same base. Irrational coordinates, unlike the integer squares most
# other tests use, which is what exposes rounding problems.
EDGE = (math.sqrt(5) - 1) / 2
LEG = 0.546533058
EQUILATERAL = [(0.0, 0.0), (EDGE, 0.0), (EDGE / 2, EDGE * math.sqrt(3) / 2)]
ISOSCELES = [(0.0, 0.0), (EDGE, 0.0), (EDGE / 2, math.sqrt(LEG**2 - (EDGE / 2) ** 2))]
RIGHT = [(0.0, 0.0), (3.0, 0.0), (0.0, 4.0)]


def _area(polygon):
    return Polygon(polygon).area


@pytest.mark.parametrize("triangle", [EQUILATERAL, ISOSCELES, RIGHT])
@pytest.mark.parametrize("rule", PAIR_EDGE_RULES)
def test_a_pair_is_a_parallelogram_exactly_covered_by_its_two_triangles(triangle, rule):
    outline, pair, side_length = pair_polygon(triangle, rule)

    assert len(outline) == 4
    assert _area(outline) == pytest.approx(2 * _area(triangle))
    # opposite sides of a parallelogram are equal and parallel
    (ax, ay), (bx, by), (cx, cy), (dx, dy) = outline
    assert (bx - ax, by - ay) == pytest.approx((cx - dx, cy - dy))
    # one side lies along the x axis, with the length reported
    horizontal = [
        math.dist(outline[i], outline[(i + 1) % 4])
        for i in range(4)
        if abs(outline[i][1] - outline[(i + 1) % 4][1]) < 1e-12
    ]
    assert side_length == pytest.approx(horizontal[0])

    members = [
        transform_polygon(triangle, rotation, False, ox, oy) for rotation, (ox, oy) in pair.members
    ]
    union = unary_union([Polygon(m) for m in members])
    assert union.symmetric_difference(Polygon(outline)).area < 1e-12
    assert Polygon(members[0]).intersection(Polygon(members[1])).area < 1e-12


def test_a_right_triangle_paired_across_its_hypotenuse_makes_a_rectangle():
    outline, _, _ = pair_polygon(RIGHT, "longest")

    xs = sorted({round(x, 9) for x, _ in outline})
    ys = sorted({round(y, 9) for _, y in outline})
    assert len(xs) == 2 and len(ys) == 2  # axis-aligned rectangle
    assert {round(xs[1] - xs[0], 9), round(ys[1] - ys[0], 9)} == {3.0, 4.0}


def test_only_triangles_can_be_paired():
    with pytest.raises(ValueError, match="Only triangles"):
        pair_polygon([(0, 0), (1, 0), (1, 1), (0, 1)], "shortest")


def test_unknown_rules_are_refused():
    sheet = Sheet(2.0, 2.0)
    with pytest.raises(ValueError, match="pairing edge rule"):
        pair_polygon(EQUILATERAL, "sideways")
    with pytest.raises(ValueError, match="strip rule"):
        pair_triangles([Part("t", EQUILATERAL, 4)], "shortest", "forever", sheet)


@pytest.mark.parametrize("strip", STRIP_RULES)
def test_pairing_keeps_every_triangle_and_passes_other_parts_through(strip):
    sheet = Sheet(2.0, 2.0)
    square = Part("sq", [(0, 0), (1, 0), (1, 1), (0, 1)], 3)
    lonely = Part("lonely", RIGHT, 1)
    parts = [Part("iso", ISOSCELES, 13), square, lonely]

    packing_parts, compounds = pair_triangles(parts, "shortest", strip, sheet)

    triangles = sum(
        p.quantity * (len(compounds[p.name].members) if p.name in compounds else 1)
        for p in packing_parts
        if p.name.startswith("iso")
    )
    assert triangles == 13
    assert next(p for p in packing_parts if p.name == "iso").quantity == 1  # odd one out
    assert square in packing_parts and lonely in packing_parts
    for p in packing_parts:
        if p.name in compounds:
            members = len(compounds[p.name].members)
            assert p.name == f"iso*{members}"
            assert _area(p.polygon) == pytest.approx(members * _area(ISOSCELES))


def test_strip_rules_give_the_expected_strip_lengths_on_a_two_by_two_sheet():
    sheet = Sheet(2.0, 2.0)
    parts = [Part("e", EQUILATERAL, 8)]

    pairs, _ = pair_triangles(parts, "shortest", "pairs", sheet)
    longest, _ = pair_triangles(parts, "shortest", "longest", sheet)

    # four pairs; a strip of two pairs (1.545 long) fits a 2-wide sheet,
    # three (2.163) don't
    assert [(p.name, p.quantity) for p in pairs] == [("e*2", 4)]
    assert [(p.name, p.quantity) for p in longest] == [("e*4", 2)]


def test_longest_strip_fits_the_sheet():
    sheet = Sheet(2.0, 2.0)
    outline, pair, side_length = pair_polygon(EQUILATERAL, "shortest")
    k = longest_strip(outline, side_length, sheet)

    from pyfit.pairing import strip_polygon

    fits, _ = strip_polygon(outline, pair, side_length, k)
    too_long, _ = strip_polygon(outline, pair, side_length, k + 1)
    width = max(x for x, _ in fits) - min(x for x, _ in fits)
    assert width <= sheet.width
    assert max(x for x, _ in too_long) - min(x for x, _ in too_long) > sheet.width


def test_a_pair_name_that_already_exists_is_refused():
    sheet = Sheet(2.0, 2.0)
    parts = [Part("t", EQUILATERAL, 2), Part("t*2", RIGHT, 1)]
    with pytest.raises(ValueError, match="already a part name"):
        pair_triangles(parts, "shortest", "pairs", sheet)


@pytest.mark.parametrize("rotation", [0.0, 37.5, 90.0, 215.0])
@pytest.mark.parametrize("mirrored", [False, True])
@pytest.mark.parametrize("strip", ["pairs", "longest"])
def test_unpaired_triangles_exactly_cover_their_placed_compound(rotation, mirrored, strip):
    # the transform each triangle is given must reproduce exactly the region
    # its compound occupied, for any rotation and mirror the packer chose
    sheet = Sheet(4.0, 4.0)
    part = Part("iso", ISOSCELES, 8)
    packing_parts, compounds = pair_triangles([part], "shortest", strip, sheet)
    compound_part = packing_parts[0]
    position = (1.25, 0.75)
    placed = Placement(
        part_name=compound_part.name,
        sheet_index=0,
        position=position,
        rotation_degrees=rotation,
        mirrored=mirrored,
        polygon=transform_polygon(compound_part.polygon, rotation, mirrored, *position),
    )

    triangles = unpair_placements([placed], compounds)

    assert len(triangles) == len(compounds[compound_part.name].members)
    for t in triangles:
        assert t.part_name == "iso" and t.mirrored == mirrored and t.sheet_index == 0
        # the reported transform and the reported outline agree
        expected = transform_polygon(part.polygon, t.rotation_degrees, t.mirrored, *t.position)
        assert [c for point in t.polygon for c in point] == pytest.approx(
            [c for point in expected for c in point]
        )
    shapes = [Polygon(t.polygon) for t in triangles]
    assert unary_union(shapes).symmetric_difference(Polygon(placed.polygon)).area < 1e-9
    for a, b in combinations(shapes, 2):
        assert a.intersection(b).area < 1e-9


def test_other_placements_pass_through_unpairing_unchanged():
    placement = Placement("sq", 0, (0.0, 0.0), 0.0, False, [(0, 0), (1, 0), (1, 1), (0, 1)])
    assert unpair_placements([placement], {}) == [placement]


# Shapes other than triangles (see pairing.pair_shape).
SYMMETRIC_L = [(0.0, 0.0), (2.0, 0.0), (2.0, 1.0), (1.0, 1.0), (1.0, 2.0), (0.0, 2.0)]
UNEVEN_L = [(0.0, 0.0), (1.2, 0.0), (1.2, 0.4), (0.4, 0.4), (0.4, 1.0), (0.0, 1.0)]
TRAPEZOID = [(0.0, 0.0), (3.0, 0.0), (2.0, 1.0), (1.0, 1.0)]
RIGHT_TRAPEZOID = [(0.0, 0.0), (3.0, 0.0), (2.0, 1.0), (0.0, 1.0)]
T_SHAPE = [(0, 0), (3, 0), (3, 1), (2, 1), (2, 3), (1, 3), (1, 1), (0, 1)]
SQUARE = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
HEXAGON = [(math.cos(math.pi * k / 3), math.sin(math.pi * k / 3)) for k in range(6)]


def _members_cover(outline, compound):
    """The members of `compound`, placed in its frame, exactly fill
    `outline` without overlapping."""
    shapes = [
        Polygon(transform_polygon(compound.part.polygon, rotation, False, *offset))
        for rotation, offset in compound.members
    ]
    assert unary_union(shapes).symmetric_difference(Polygon(outline)).area < 1e-9
    for a, b in combinations(shapes, 2):
        assert a.intersection(b).area < 1e-9


@pytest.mark.parametrize(
    ("shape", "width", "height", "side"),
    [
        # two L shapes with equal arms make a 3x2 rectangle
        (SYMMETRIC_L, 3.0, 2.0, 3.0),
        # two isosceles trapezoids, joined along a slanted side, make a
        # parallelogram 4 long on the x axis (5 wide, counting its lean)
        (TRAPEZOID, 5.0, 1.0, 4.0),
        # two right-angled trapezoids make a 5x1 rectangle
        (RIGHT_TRAPEZOID, 5.0, 1.0, 5.0),
    ],
)
def test_shapes_that_pair_into_parallelograms_can_make_strips(shape, width, height, side):
    outline, compound, side_length = pair_shape(shape)

    assert len(outline) == 4
    minx, miny, maxx, maxy = Polygon(outline).bounds
    assert (maxx - minx, maxy - miny) == (pytest.approx(width), pytest.approx(height))
    assert side_length == pytest.approx(side)
    _members_cover(outline, compound)
    # the second copy is turned, never mirrored
    assert {round((r - compound.members[0][0]) % 360.0, 9) for r, _ in compound.members} == {
        0.0,
        180.0,
    }


@pytest.mark.parametrize("shape", [UNEVEN_L, T_SHAPE])
def test_a_pair_that_isnt_a_parallelogram_keeps_its_own_outline(shape):
    outline, compound, side_length = pair_shape(shape)

    assert side_length is None
    assert _area(outline) == pytest.approx(2 * _area(shape))
    _members_cover(outline, compound)
    # pairing keeps that outline (not its convex hull) and makes no strips
    packing_parts, _ = pair_parts(
        [Part("s", shape, 6)], "shortest", "longest", Sheet(10.0, 10.0), shapes=True
    )
    assert [(p.name, p.quantity) for p in packing_parts] == [("s*2", 3)]
    assert _area(packing_parts[0].polygon) == pytest.approx(2 * _area(shape))


@pytest.mark.parametrize("shape", [SQUARE, HEXAGON])
def test_shapes_that_gain_nothing_from_pairing_stay_unpaired(shape):
    assert pair_shape(shape) is None
    packing_parts, compounds = pair_parts(
        [Part("s", shape, 4)], "shortest", "longest", Sheet(10.0, 10.0), shapes=True
    )
    assert compounds == {} and packing_parts[0].quantity == 4


def test_other_shapes_are_paired_only_when_asked():
    parts = [Part("L", SYMMETRIC_L, 4), Part("e", EQUILATERAL, 4)]
    sheet = Sheet(10.0, 10.0)

    triangles_only, _ = pair_parts(parts, "shortest", "pairs", sheet)
    both, _ = pair_parts(parts, "shortest", "pairs", sheet, shapes=True)

    assert sorted(p.name for p in triangles_only) == ["L", "e*2"]
    assert sorted(p.name for p in both) == ["L*2", "e*2"]


def test_strips_of_paired_shapes_hold_the_expected_parts():
    # 3x2 rectangles of two L shapes, on a 9x2 sheet: three to a strip
    packing_parts, compounds = pair_parts(
        [Part("L", SYMMETRIC_L, 7)], "shortest", "longest", Sheet(9.0, 2.0), shapes=True
    )
    assert sorted((p.name, p.quantity) for p in packing_parts) == [("L", 1), ("L*6", 1)]
    strip = next(p for p in packing_parts if p.name == "L*6")
    _members_cover(strip.polygon, compounds["L*6"])


@pytest.mark.parametrize("rotation", [0.0, 37.5, 215.0])
@pytest.mark.parametrize("mirrored", [False, True])
def test_unpaired_shapes_exactly_cover_their_placed_compound(rotation, mirrored):
    part = Part("T", T_SHAPE, 2)
    packing_parts, compounds = pair_parts([part], "shortest", "pairs", Sheet(10, 10), shapes=True)
    compound_part = packing_parts[0]
    position = (2.5, 1.5)
    placed = Placement(
        part_name=compound_part.name,
        sheet_index=0,
        position=position,
        rotation_degrees=rotation,
        mirrored=mirrored,
        polygon=transform_polygon(compound_part.polygon, rotation, mirrored, *position),
    )

    shapes = [Polygon(t.polygon) for t in unpair_placements([placed], compounds)]

    assert len(shapes) == 2
    assert unary_union(shapes).symmetric_difference(Polygon(placed.polygon)).area < 1e-9
    assert shapes[0].intersection(shapes[1]).area < 1e-9
