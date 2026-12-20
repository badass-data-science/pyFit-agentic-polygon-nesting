import math

import pytest
from shapely.geometry import Polygon, box

from pyfit.api import run_nest
from pyfit.clearance import enlarge

SQUARE = [[0, 0], [1, 0], [1, 1], [0, 1]]
EQUILATERAL = [[0, 0], [1, 0], [0.5, math.sqrt(3) / 2]]


def _job(parts, width=3.0, height=2.0):
    return {"sheet": {"width": width, "height": height}, "parts": parts}


def _min_gaps(result, sheet):
    """The smallest distance between two parts on one sheet, and from any
    part to its sheet's edge."""
    edge = box(0, 0, sheet.width, sheet.height).exterior
    between, to_edge = math.inf, math.inf
    for s in range(result.sheets_used):
        shapes = [Polygon(p.polygon) for p in result.placements if p.sheet_index == s]
        for i, a in enumerate(shapes):
            assert box(0, 0, sheet.width, sheet.height).buffer(1e-9).contains(a)
            to_edge = min(to_edge, a.exterior.distance(edge))
            for b in shapes[:i]:
                between = min(between, a.distance(b))
    return between, to_edge


def test_enlarging_keeps_a_triangle_a_triangle_with_every_edge_moved_out_by_the_distance():
    grown = enlarge([tuple(v) for v in EQUILATERAL], 0.05)

    assert len(grown) == 3
    moved = [_line_distance(a, b) for a, b in zip(grown, grown[1:] + grown[:1])]
    assert moved == pytest.approx([0.05, 0.05, 0.05])


def _line_distance(a, b):
    # the triangle's centroid sits 1/(2*sqrt(3)) from each of its edges, so
    # an edge moved out by d sits 1/(2*sqrt(3)) + d from it
    cx, cy = 0.5, math.sqrt(3) / 6
    (ax, ay), (bx, by) = a, b
    d = abs((bx - ax) * (ay - cy) - (ax - cx) * (by - ay)) / math.hypot(bx - ax, by - ay)
    return d - 1 / (2 * math.sqrt(3))


def test_enlarging_keeps_the_winding_direction():
    clockwise = [(0.0, 0.0), (0.0, 1.0), (1.0, 1.0), (1.0, 0.0)]

    def signed_area(points):
        return sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]))

    assert signed_area(enlarge(clockwise, 0.1)) < 0
    assert signed_area(enlarge(list(reversed(clockwise)), 0.1)) > 0


def test_zero_spacing_and_margin_change_nothing():
    job = _job([{"name": "sq", "polygon": SQUARE, "quantity": 5}])

    _, plain = run_nest(job, 90)
    _, explicit = run_nest(job, 90, spacing=0.0, sheet_margin=0.0)

    assert explicit == plain


def test_spacing_and_margin_hold_and_the_result_shows_true_outlines():
    # six unit squares tile a 3x2 sheet exactly; with a 0.1 gap and a 0.05
    # margin, two stacked squares need 0.05 + 1 + 0.1 + 1 + 0.05 = 2.2 of the
    # sheet's 2 units of height, so each sheet holds one row of two
    job = _job([{"name": "sq", "polygon": SQUARE, "quantity": 6}])

    sheet, result = run_nest(job, 90, spacing=0.1, sheet_margin=0.05)

    between, to_edge = _min_gaps(result, sheet)
    assert between >= 0.1 - 1e-7
    assert to_edge >= 0.05 - 1e-7
    assert result.sheets_used == 3
    # outlines are the true unit squares, at the reported positions
    for p in result.placements:
        assert Polygon(p.polygon).area == pytest.approx(1.0)
    # utilization is measured against the real 3x2 sheet
    on_first = sum(p.sheet_index == 0 for p in result.placements)
    assert result.utilization_by_sheet[0] == pytest.approx(on_first / 6.0)


def test_a_margin_alone_keeps_parts_off_the_edges():
    job = _job([{"name": "sq", "polygon": SQUARE, "quantity": 2}])

    sheet, result = run_nest(job, 90, sheet_margin=0.25)

    _, to_edge = _min_gaps(result, sheet)
    assert to_edge == pytest.approx(0.25, abs=1e-7)
    assert result.placements[0].position == pytest.approx((0.25, 0.25))


def test_a_spacing_alone_lets_parts_touch_the_edges():
    job = _job([{"name": "sq", "polygon": SQUARE, "quantity": 2}])

    sheet, result = run_nest(job, 90, spacing=0.2)

    between, to_edge = _min_gaps(result, sheet)
    assert between >= 0.2 - 1e-7
    assert to_edge == pytest.approx(0.0, abs=1e-7)


def test_paired_triangles_keep_the_spacing_too():
    job = _job([{"name": "e", "polygon": EQUILATERAL, "quantity": 8}], 3.0, 3.0)

    sheet, result = run_nest(job, 30, pair_triangles=True, spacing=0.05)

    between, _ = _min_gaps(result, sheet)
    assert between >= 0.05 - 1e-7
    assert len(result.placements) == 8
    assert {p.part_name for p in result.placements} == {"e"}


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"spacing": -0.1}, "--spacing"),
        ({"spacing": math.nan}, "--spacing"),
        ({"sheet_margin": -1.0}, "--sheet-margin"),
        ({"sheet_margin": 1.0}, "--sheet-margin"),
    ],
)
def test_out_of_range_clearance_raises(options, message):
    job = _job([{"name": "sq", "polygon": SQUARE, "quantity": 1}])
    with pytest.raises(ValueError, match=message):
        run_nest(job, 90, **options)
