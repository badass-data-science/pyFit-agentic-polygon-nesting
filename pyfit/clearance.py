"""Clearance between parts and from the sheet's edges: room for the cutter.

A laser beam, router bit, or saw blade removes a strip of material as it
cuts (its kerf), so parts packed flush against each other, or against the
sheet's edge, can't all be cut at full size. Two options leave room:

- `spacing`: the smallest gap between any two parts' outlines. pyFit packs
  each part's outline enlarged by half the spacing on every side, so two
  enlarged outlines that touch leave their true outlines at least `spacing`
  apart.
- `sheet_margin`: the smallest gap between any part and the sheet's edge,
  for rough or out-of-square stock edges, or clamps.

The packing core never sees either option: `with_clearance` turns a job
into one with enlarged parts on an adjusted sheet, and `restore` turns the
result back into placements of the true outlines, with utilization measured
against the real sheet. Reports and DXF files therefore always show the
true outlines, at the positions the cutter should follow.

Outlines are enlarged with mitred (sharp) corners, not rounded ones: the
enlarged outline keeps the original's vertex count, so no-fit polygons stay
as cheap to compute, and a triangle stays a triangle, so triangle pairing
(see `pairing.py`) still applies. A mitred corner reaches further out than
a rounded one would, so gaps at corners can be wider than `spacing`, never
narrower.
"""

from __future__ import annotations

import math
from dataclasses import replace

from shapely.geometry import Polygon

from .geometry import NestResult, Part, Point, Sheet, transform_polygon
from .sheet import sheet_utilization

# How far a mitred corner may reach, as a multiple of the offset distance,
# before shapely bevels it off. A corner of angle A reaches 1 / sin(A / 2)
# times the distance, so this keeps corners sharper than about 0.12 degrees
# mitred -- every practical part. (A bevel would still keep the clearance;
# it only adds vertices.)
MITRE_LIMIT = 1000.0


def check_clearance(spacing: float, sheet_margin: float) -> None:
    """Raise ValueError unless both options are finite and zero or more."""
    if not (math.isfinite(spacing) and spacing >= 0):
        raise ValueError("spacing (CLI: --spacing) must be zero or more.")
    if not (math.isfinite(sheet_margin) and sheet_margin >= 0):
        raise ValueError("sheet_margin (CLI: --sheet-margin) must be zero or more.")


def _drop_collinear(points: list[Point]) -> list[Point]:
    """`points` without vertices that lie on the line through their two
    neighbors (shapely's buffer sometimes leaves one)."""
    kept: list[Point] = []
    n = len(points)
    for i in range(n):
        (ax, ay), (bx, by), (cx, cy) = points[i - 1], points[i], points[(i + 1) % n]
        cross = (bx - ax) * (cy - by) - (by - ay) * (cx - bx)
        scale = math.hypot(bx - ax, by - ay) * math.hypot(cx - bx, cy - by)
        if abs(cross) > 1e-12 * max(scale, 1e-300):
            kept.append((bx, by))
    return kept


def _signed_area(points: list[Point]) -> float:
    return 0.5 * sum(
        x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1])
    )


def enlarge(polygon: list[Point], distance: float) -> list[Point]:
    """`polygon` offset outward by `distance` on every side, with mitred
    corners, in the same local coordinates (so the same rotation, mirroring,
    and position place both the same way)."""
    if distance == 0:
        return list(polygon)
    grown = Polygon(polygon).buffer(distance, join_style="mitre", mitre_limit=MITRE_LIMIT)
    if not isinstance(grown, Polygon) or grown.is_empty:
        raise ValueError("Could not enlarge a part outline for spacing.")
    coords = _drop_collinear([(float(x), float(y)) for x, y in grown.exterior.coords[:-1]])
    # keep the original's winding direction
    if (_signed_area(coords) > 0) != (_signed_area(list(polygon)) > 0):
        coords.reverse()
    return coords


def with_clearance(
    parts: list[Part], sheet: Sheet, spacing: float, sheet_margin: float
) -> tuple[list[Part], Sheet, float]:
    """The job to pack instead: each part enlarged by half of `spacing`, on
    a sheet adjusted so that an enlarged outline inside it keeps the true
    outline `sheet_margin` from the real sheet's edge. Returns the enlarged
    parts, that sheet, and the shift (the same in x and y) that carries a
    position on it back onto the real sheet."""
    half = spacing / 2
    # an enlarged outline reaches `half` beyond the true one, so it may come
    # within (margin - half) of the real edge; that may be negative, and the
    # sheet to pack on is then larger than the real one
    inset = sheet_margin - half
    width, height = sheet.width - 2 * inset, sheet.height - 2 * inset
    if width <= 0 or height <= 0:
        raise ValueError(
            "sheet_margin (CLI: --sheet-margin) leaves no room on the sheet: it must be"
            " less than half the sheet's width and height."
        )
    grown = [replace(part, polygon=enlarge(part.polygon, half)) for part in parts]
    return grown, Sheet(width=width, height=height), inset


def restore(result: NestResult, parts: list[Part], sheet: Sheet, shift: float) -> NestResult:
    """`result` (packed on `with_clearance`'s job) as placements of the true
    outlines of `parts` on the real `sheet`: each position moved by `shift`,
    each outline recomputed from the true part, and utilization measured
    against the real sheet. The `search` summary, if any, is kept as the
    search computed it, on the enlarged outlines."""
    by_name = {part.name: part for part in parts}
    placements = []
    for p in result.placements:
        dx, dy = p.position[0] + shift + 0.0, p.position[1] + shift + 0.0
        outline = transform_polygon(
            by_name[p.part_name].polygon, p.rotation_degrees, p.mirrored, dx, dy
        )
        placements.append(replace(p, position=(dx, dy), polygon=outline))
    utilization = [
        sheet_utilization(sheet, [p for p in placements if p.sheet_index == i])
        for i in range(result.sheets_used)
    ]
    return replace(result, placements=placements, utilization_by_sheet=utilization)
