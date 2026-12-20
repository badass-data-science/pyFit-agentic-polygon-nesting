#    pyFit:  A general-purpose 2D nesting (bin-packing) tool
#    Copyright (c) 2026 Emily Williams
#
#    Permission is hereby granted, free of charge, to any person obtaining a copy
#    of this software and associated documentation files (the "Software"), to deal
#    in the Software without restriction, including without limitation the rights
#    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
#    copies of the Software, and to permit persons to whom the Software is
#    furnished to do so, subject to the following conditions:
#
#    The above copyright notice and this permission notice shall be included in
#    all copies or substantial portions of the Software.
#
#    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
#    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
#    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
#    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
#    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
#    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
#    THE SOFTWARE.

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import combinations
from typing import Callable, cast

from shapely.geometry import GeometryCollection, LinearRing, MultiLineString, MultiPoint, Point, box
from shapely.geometry import Polygon as ShapelyPolygon
from shapely.geometry.base import BaseGeometry, BaseMultipartGeometry

from .geometry import (
    NestResult,
    Part,
    Placement,
    Sheet,
    bounding_box,
    polygon_area,
    transform_polygon,
)
from .nfp import PRECISE_SCALE, SCALE, no_fit_polygon
from .sheet import inner_fit_bounds, sheet_utilization

OVERLAP_AREA_TOLERANCE = 1e-9
BOUNDS_TOLERANCE = 1e-9

# With `precise_contact` (which `pack` and the search use), NFPs are computed on pyclipper's finer `PRECISE_SCALE` grid, and
# two parts may overlap by a sliver no deeper, on average along the moving
# part's outline, than this many grid steps. Without it, a part placed flush
# against another at an NFP vertex is often rejected, because rounding the
# NFP to the default grid leaves it overlapping by more than
# OVERLAP_AREA_TOLERANCE (about 3e-8 of area for two pyLair triangle pairs
# sharing an edge). Candidates also get snapped into the sheet when they
# fall outside it by no more than this.
CONTACT_DEPTH_TOLERANCE = 4.0 / PRECISE_SCALE


def _extract_points(geom: BaseGeometry) -> list[tuple[float, float]]:
    """Flattens any shapely intersection result (Point, MultiPoint,
    LineString -- from collinear/overlapping edges, MultiLineString, or a
    GeometryCollection mixing those) down to a flat list of coordinate
    points."""
    if geom.is_empty:
        return []
    if isinstance(geom, Point):
        return [(geom.x, geom.y)]
    if geom.geom_type == "LineString":
        return [(x, y) for x, y, *_ in geom.coords]
    if isinstance(geom, (MultiPoint, MultiLineString, GeometryCollection)):
        points: list[tuple[float, float]] = []
        for sub_geom in cast(BaseMultipartGeometry, geom).geoms:
            points.extend(_extract_points(sub_geom))
        return points
    return []


def _candidate_orientations(
    part: Part, rotation_step_degrees: float
) -> Iterator[tuple[float, bool]]:
    """Yields (rotation_degrees, mirrored) pairs to try for `part`: every
    multiple of `rotation_step_degrees` in [0, 360), each both unmirrored and
    (if `part.allow_mirror`) mirrored."""
    angle = 0.0
    while angle < 360.0:
        yield angle, False
        if part.allow_mirror:
            yield angle, True
        angle += rotation_step_degrees


# Placement priorities the bottom-left-fill core understands: how a part's
# valid candidate positions are ranked, best first.
#
# - "left" (what `pack` uses, and so pyFit's default): where the placed
#   outline's leftmost vertex lands (the lowest of them, if several are
#   equally far left): smallest x, then smallest y. That vertex is a point on
#   the outline itself in every orientation, so different rotations compare
#   fairly; ties go to the orientation tried first.
# - "bottom": the same with x and y swapped: the outline's lowest vertex
#   (the leftmost of them), smallest y, then smallest x.
# - "envelope": the smallest envelope (the rectangle from the sheet's origin
#   corner to the furthest extent of everything on the sheet, this part
#   included), then as "left". Keeps the used region compact, leaving the
#   rest of the sheet as one offcut.
# - "origin": the smallest x of the part's own local origin, then the
#   smallest y. Within one orientation this ranks positions the same way as
#   "left", but across orientations it compares wherever the local origin
#   happens to sit inside each rotated outline, not the outlines themselves,
#   so it can prefer an orientation whose outline sits further right. It was
#   pyFit's default before "left"; the search still tries it.
#
# (A bounding box's corner is not a fair reference instead: a tilted
# rectangle's bounding box reaches lower than any upright position, though
# the rectangle itself doesn't, so ranking by it favors tilted parts.)
#
# Coordinates in the keys are rounded to TIE_DECIMALS places, so that two
# positions differing only by NFP rounding (a few 1e-9 with precise contact)
# count as tied, and the orientation order decides, not the rounding noise.
#
# They produce noticeably different layouts from the same input, which is
# why `search.py` tries several.
PRIORITIES = ("left", "bottom", "envelope", "origin")
DEFAULT_PRIORITY = "left"
TIE_DECIMALS = 7

Orientation = tuple[float, bool]  # (rotation_degrees, mirrored)
PositionKey = Callable[[tuple[float, float]], tuple[float, ...]]


def _extreme_vertex(oriented_polygon: list, axis: int) -> tuple[float, float]:
    """The vertex of `oriented_polygon` with the smallest coordinate along
    `axis` (0 for x, 1 for y), the smallest along the other axis breaking
    ties (to within TIE_DECIMALS places): its leftmost-then-lowest vertex
    for axis 0, its lowest-then-leftmost for axis 1."""
    other = 1 - axis
    low = min(float(v[axis]) for v in oriented_polygon)
    tolerance = 0.5 * 10.0**-TIE_DECIMALS
    vertex = min(
        (v for v in oriented_polygon if float(v[axis]) <= low + tolerance),
        key=lambda v: float(v[other]),
    )
    return float(vertex[0]), float(vertex[1])


def _position_key(priority: str, oriented_polygon: list, state: _SheetState) -> PositionKey:
    """The sort key that ranks candidate positions (dx, dy) for one
    orientation (the untranslated `oriented_polygon`) on the sheet `state`
    describes, for `priority` (see `PRIORITIES`). Smaller keys are better,
    and keys from different orientations are comparable."""
    d = TIE_DECIMALS
    lx, ly = _extreme_vertex(oriented_polygon, 0)

    def left_key(c: tuple[float, float]) -> tuple[float, ...]:
        return (round(c[0] + lx, d), round(c[1] + ly, d))

    if priority == "left":
        return left_key
    if priority == "bottom":
        bx, by = _extreme_vertex(oriented_polygon, 1)
        return lambda c: (round(c[1] + by, d), round(c[0] + bx, d))
    if priority == "envelope":
        _, _, omaxx, omaxy = bounding_box(oriented_polygon)
        used_x, used_y = state.extent

        def envelope_key(c: tuple[float, float]) -> tuple[float, ...]:
            width = max(used_x, c[0] + omaxx)
            height = max(used_y, c[1] + omaxy)
            return (round(width * height, 9), *left_key(c))

        return envelope_key
    if priority == "origin":
        return lambda c: (c[0], c[1])
    raise ValueError(f"Unknown placement priority {priority!r}; expected one of {PRIORITIES}.")


@dataclass
class _SheetState:
    """Everything the packer keeps per opened sheet: each placed part's
    final polygon, its shapely polygon and bounding box (built once at
    placement time, not rebuilt for every overlap check), and the running
    placed area for the cheap "can't possibly fit" filter in
    `_pack_sequence`."""

    polygons: list[list] = field(default_factory=list)
    shapes: list[ShapelyPolygon] = field(default_factory=list)
    bboxes: list[tuple[float, float, float, float]] = field(default_factory=list)
    placed_area: float = 0.0
    extent: tuple[float, float] = (0.0, 0.0)  # furthest x and y reached so far

    def add(self, polygon: list, area: float) -> None:
        """Record a newly placed part's final polygon."""
        bbox = bounding_box(polygon)
        self.polygons.append(polygon)
        self.shapes.append(ShapelyPolygon(polygon))
        self.bboxes.append(bbox)
        self.placed_area += area
        self.extent = (max(self.extent[0], bbox[2]), max(self.extent[1], bbox[3]))


def _overlaps_any(
    polygon: list,
    bbox: tuple[float, float, float, float],
    state: _SheetState,
    area_tolerance: float = OVERLAP_AREA_TOLERANCE,
) -> bool:
    """Whether `polygon` (with bounding box `bbox`) overlaps, by more than
    `area_tolerance` of area, any part already placed on the sheet `state`
    describes.

    A placed part whose bounding box doesn't overlap `bbox` can't overlap
    `polygon` by any area at all, so it's skipped without building or
    intersecting any shapely geometry -- this check runs for nearly every
    candidate position, and was most of pyFit's run time before this
    prefilter."""
    minx, miny, maxx, maxy = bbox
    shp = None
    for placed_shape, (pminx, pminy, pmaxx, pmaxy) in zip(state.shapes, state.bboxes):
        if maxx <= pminx or pmaxx <= minx or maxy <= pminy or pmaxy <= miny:
            continue
        if shp is None:
            shp = ShapelyPolygon(polygon)
        if shp.intersection(placed_shape).area > area_tolerance:
            return True
    return False


def _perimeter(polygon: list) -> float:
    """The length of `polygon`'s outline."""
    return sum(math.dist(polygon[i], polygon[(i + 1) % len(polygon)]) for i in range(len(polygon)))


def _candidate_points(
    bounds: tuple[float, float, float, float],
    oriented_polygon: list,
    placed_polygons: list[list],
    nfp_scale: int = SCALE,
) -> list[tuple[float, float]]:
    """Bottom-left-fill candidate positions for `oriented_polygon`, not yet
    checked for overlap or sheet containment: the sheet's own 4 corners,
    every vertex of the NFP of `oriented_polygon` against each
    already-placed part, every point where an NFP boundary crosses the
    sheet's own boundary, and every point where two different placed
    parts' NFP boundaries cross each other.

    The last of these matters more than it might look: e.g. packing plain
    unit squares in a grid, the position that lets a 3rd square slot in
    between two already-placed squares is exactly such an NFP-NFP crossing,
    not a vertex of either NFP alone -- without it, this heuristic silently
    starts unnecessary extra sheets even for a trivially-tileable case
    (verified: a 3x2 sheet with six unit squares needed this to actually fit
    all six on one sheet instead of two).

    This still isn't full NFP-boundary tracing (the true valid region's
    boundary can in principle need higher-order crossing points too), but
    every candidate is explicitly re-validated in `_best_position`, so it
    can only produce a non-optimal placement, never an invalid one.

    Costs O(P) no-fit-polygon computations plus O(P^2) pairwise NFP-ring
    intersection checks, where P is the number of parts already placed on
    this sheet -- see `pack`'s docstring for how that compounds across a
    full run.
    """
    dx_lo, dy_lo, dx_hi, dy_hi = bounds
    candidates = [(dx_lo, dy_lo), (dx_hi, dy_lo), (dx_lo, dy_hi), (dx_hi, dy_hi)]
    sheet_ring = box(dx_lo, dy_lo, dx_hi, dy_hi).exterior

    nfp_rings = []
    for placed in placed_polygons:
        for nfp_polygon in no_fit_polygon(placed, oriented_polygon, nfp_scale):
            candidates.extend(nfp_polygon)
            ring = LinearRing(nfp_polygon)
            candidates.extend(_extract_points(ring.intersection(sheet_ring)))
            nfp_rings.append(ring)

    for ring_a, ring_b in combinations(nfp_rings, 2):
        candidates.extend(_extract_points(ring_a.intersection(ring_b)))
    return candidates


def _best_position(
    bounds: tuple[float, float, float, float],
    oriented_polygon: list,
    state: _SheetState,
    priority: str,
    to_beat: tuple[float, ...] | None,
    precise_contact: bool = False,
) -> tuple[tuple[float, float], tuple[float, ...]] | None:
    """The best valid position (dx, dy) for `oriented_polygon` on the sheet
    `state` describes -- inside the sheet, overlapping nothing already
    placed -- ranked by `priority` (see `PRIORITIES`), together with its
    rank key, or None if there is none, or none whose key is strictly
    smaller than `to_beat`.

    Candidates are checked for overlap in rank order and the search stops
    at the first valid one, instead of validating every candidate and then
    taking the minimum: the answer is the same (the minimum valid
    candidate), but most candidates never need the expensive overlap check.
    `to_beat` (the best key found so far in other orientations) stops the
    search early too, since a candidate that can't beat it is no use even
    if valid.

    With `precise_contact`, NFPs use the finer `PRECISE_SCALE` grid,
    overlaps up to `CONTACT_DEPTH_TOLERANCE` deep are allowed, and
    candidates just outside the sheet are snapped onto its edge (see
    `CONTACT_DEPTH_TOLERANCE`)."""
    dx_lo, dy_lo, dx_hi, dy_hi = bounds
    if precise_contact:
        nfp_scale, bounds_tolerance = PRECISE_SCALE, CONTACT_DEPTH_TOLERANCE
        area_tolerance = max(
            OVERLAP_AREA_TOLERANCE, CONTACT_DEPTH_TOLERANCE * _perimeter(oriented_polygon)
        )
    else:
        nfp_scale, bounds_tolerance = SCALE, BOUNDS_TOLERANCE
        area_tolerance = OVERLAP_AREA_TOLERANCE
    in_bounds = [
        (dx, dy)
        for dx, dy in _candidate_points(bounds, oriented_polygon, state.polygons, nfp_scale)
        if dx_lo - bounds_tolerance <= dx <= dx_hi + bounds_tolerance
        and dy_lo - bounds_tolerance <= dy <= dy_hi + bounds_tolerance
    ]
    if precise_contact:
        # snap onto the sheet's edge, so containment stays exact
        in_bounds = [
            (min(max(dx, dx_lo), dx_hi), min(max(dy, dy_lo), dy_hi)) for dx, dy in in_bounds
        ]
    oriented_bbox = bounding_box(oriented_polygon)
    ominx, ominy, omaxx, omaxy = oriented_bbox
    key = _position_key(priority, oriented_polygon, state)
    ranked = sorted(((key(c), c) for c in in_bounds), key=lambda kc: kc[0])
    for rank, (dx, dy) in ranked:
        if to_beat is not None and not rank < to_beat:
            return None
        translated = [(x + dx, y + dy) for x, y in oriented_polygon]
        translated_bbox = (ominx + dx, ominy + dy, omaxx + dx, omaxy + dy)
        if not _overlaps_any(translated, translated_bbox, state, area_tolerance):
            return (dx, dy), rank
    return None


def _pack_sequence(
    instances: list[Part],
    orientations: list[list[Orientation]],
    sheet: Sheet,
    priority: str = "origin",
    on_progress: Callable[[int, int, int], None] | None = None,
    precise_contact: bool = False,
) -> NestResult:
    """Bottom-left-fill placement of `instances` in exactly the order given,
    each trying only its own list of `orientations` (parallel to
    `instances`), ranked by `priority` (see `PRIORITIES`). The shared core
    behind `pack` (largest first, every orientation, "origin") and
    `search.py`'s multi-start and annealing searches (other orders, fixed
    orientations, either priority).

    Every part instance tries each already-opened sheet in order, earliest
    first, before a new one is opened, so leftover space on an earlier
    sheet gets a chance to be filled by a later, smaller part. Raises
    ValueError if a part fits on an empty sheet in none of its
    orientations. See `pack` for complexity and `on_progress`, and
    `_best_position` for `precise_contact`."""
    if priority not in PRIORITIES:
        raise ValueError(f"Unknown placement priority {priority!r}; expected one of {PRIORITIES}.")
    total_instances = len(instances)
    placements: list[Placement] = []
    sheets: list[_SheetState] = [_SheetState()]
    sheet_area = sheet.width * sheet.height

    for part, part_orientations in zip(instances, orientations):
        placed_this_part = False
        sheet_index = 0
        part_area = polygon_area(part.polygon)

        while not placed_this_part:
            if on_progress is not None:
                on_progress(len(placements), total_instances, sheet_index)

            if sheet_index >= len(sheets):
                sheets.append(_SheetState())
            state = sheets[sheet_index]

            best = None  # (dx, dy, rotation, mirrored, oriented_polygon)
            best_rank: tuple[float, ...] | None = None

            # running (area already placed) per sheet, checked before doing
            # any NFP work -- reusing scrap means every part instance can
            # end up trying many already-full sheets before reaching one
            # with room, and the full candidate-point search (NFP against
            # every placed part) is the expensive part of this algorithm. A
            # part can never fit where its own area doesn't, so this is a
            # cheap, exact (never wrongly skips a sheet that could actually
            # fit) filter that turns an already-full sheet into an O(1)
            # skip instead of a full NFP sweep.
            if part_area <= sheet_area - state.placed_area + OVERLAP_AREA_TOLERANCE:
                for rotation, mirrored in part_orientations:
                    oriented = transform_polygon(part.polygon, rotation, mirrored, 0.0, 0.0)
                    bounds = inner_fit_bounds(sheet, oriented)
                    if bounds is None:
                        continue
                    found = _best_position(
                        bounds, oriented, state, priority, best_rank, precise_contact
                    )
                    if found is not None:
                        (dx, dy), best_rank = found
                        best = (dx, dy, rotation, mirrored, oriented)

            if best is not None:
                dx, dy, rotation, mirrored, oriented = best
                dx, dy = dx + 0.0, dy + 0.0  # report 0.0, never -0.0
                final_polygon = [(x + dx, y + dy) for x, y in oriented]
                placements.append(
                    Placement(
                        part_name=part.name,
                        sheet_index=sheet_index,
                        position=(dx, dy),
                        rotation_degrees=rotation,
                        mirrored=mirrored,
                        polygon=final_polygon,
                    )
                )
                state.add(final_polygon, part_area)
                placed_this_part = True
            elif len(state.polygons) == 0:
                raise ValueError(
                    f"Part {part.name!r} does not fit on an empty {sheet.width}x{sheet.height} sheet in any orientation."
                )
            else:
                # this sheet is full for this part, but earlier/later sheets may
                # still have room -- try the next one (opened fresh above if it
                # doesn't exist yet) before giving up, so leftover scrap on an
                # earlier sheet gets reused instead of every miss opening a new
                # sheet
                sheet_index += 1

    utilization = [
        sheet_utilization(sheet, [p for p in placements if p.sheet_index == i])
        for i in range(len(sheets))
    ]

    return NestResult(
        sheets_used=len(sheets), placements=placements, utilization_by_sheet=utilization
    )


def pack(
    parts: list[Part],
    sheet: Sheet,
    rotation_step_degrees: float = 15.0,
    on_progress: Callable[[int, int, int], None] | None = None,
) -> NestResult:
    """Bottom-left-fill packing of `parts` onto (possibly several) `sheet`-sized
    sheets, with NFP-based collision avoidance: largest part first, each
    trying every rotation step (and its mirror image, where allowed) and
    taking the valid position whose outline's leftmost vertex lies furthest
    left, then lowest (see `PRIORITIES`).

    A heuristic, not a globally optimal solver (irregular 2D bin-packing is
    NP-hard): one deterministic, greedy pass with no lookahead. See
    `search.py` for the optional multi-start, triangle-pairing, and
    annealing search built on top of it, and this package's README for the
    algorithm and its known limitations.

    Complexity: for one part instance trying one sheet, the candidate-point
    search (`_candidate_points`) costs O(P) NFP computations plus O(P^2)
    pairwise NFP-ring intersection checks, where P is the number of parts
    already placed on that sheet. That's repeated once per candidate
    orientation (O(360 / rotation_step_degrees) of them, doubled if
    mirroring is allowed), and, when scrap reuse forces trying more than one
    already-opened sheet before finding room, once per sheet tried. So a
    full run of N part instances costs on the order of N * orientations *
    P^2 geometry operations in the worst case -- which is why a finer
    `rotation_step_degrees` and heavier scrap reuse (more, fuller sheets to
    search) directly trade off against wall-clock time on a large job, as
    measured in the README's "Known limitations" section. Overlap checks
    run in rank order and stop at the first valid candidate (see
    `_best_position`), so in practice only a few candidates per
    orientation pay for one.

    `on_progress`, if given, is called as `on_progress(placed_so_far,
    total_instances, sheet_index)` once per sheet tried for the current part
    instance -- i.e. more than once per part on a scrap-reuse-heavy job that
    has to check several already-opened sheets before finding room, which is
    exactly the case where a single part instance's own placement can take a
    while. It's a heartbeat, not a percentage: an instance count alone can
    go quiet for a long stretch if one instance is expensive to place, which
    is the scenario a caller displaying "still working" progress most needs
    to hear about.
    """
    instances: list[Part] = []
    for part in parts:
        instances.extend([part] * part.quantity)
    instances.sort(key=lambda p: polygon_area(p.polygon), reverse=True)
    orientations = [list(_candidate_orientations(p, rotation_step_degrees)) for p in instances]
    return _pack_sequence(
        instances, orientations, sheet, DEFAULT_PRIORITY, on_progress, precise_contact=True
    )
