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

#
# Triangle pairing: two copies of a triangle, the second turned 180 degrees
# about the midpoint of one shared edge, make a parallelogram. Parallelograms
# tile in rows with no gaps, and a row of them is exactly the strip of
# alternating up- and down-pointing triangles a person would lay out by
# hand. Bottom-left-fill rarely finds that strip on its own, because each
# triangle's best individual position isn't the notch a strip needs (see
# README "How it works"), so pyFit can nest the parallelograms instead and
# split each placed one back into its two triangles afterwards.
#
# Pairs can go one step further: k pairs side by side along one of their
# sides make a longer parallelogram, a strip of 2k triangles. Fewer, larger
# pieces leave the greedy packer fewer ways to go wrong, and a sheet laid
# out by hand is usually just such strips, side by side.
#
# Every triangle in a pair or strip is a rotated copy of the first, never a
# mirrored one, so pairing is safe for parts with allow_mirror=False.
#
# Other shapes pair the same way, a copy turned 180 degrees set against the
# original (see `pair_shape`), but where the copy goes is a search: it tries
# every edge-to-edge match and every position where the two touch, and keeps
# the pair whose outline fits the smallest rectangle. Two L shapes make a
# rectangle; two right-angled trapezoids make a rectangle, and two isosceles
# trapezoids a parallelogram. A shape is only paired when the pair packs
# more densely than the shape alone (two squares gain nothing), and only a
# pair that is itself a parallelogram goes on to make strips.
#
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import cast

from shapely.geometry import MultiPoint, Polygon
from shapely.ops import unary_union

from .geometry import (
    Part,
    Placement,
    Point,
    Sheet,
    bounding_box,
    orient_ccw,
    rotate_polygon,
    transform_polygon,
)
from .nfp import PRECISE_SCALE, no_fit_polygon

# Which triangle edge two copies share, i.e. which edge becomes the
# parallelogram's diagonal. Different rules suit different triangles: a right
# triangle paired across its longest edge (the hypotenuse) makes a
# rectangle, while the isosceles panels of a frequency-2 geodesic dome make
# the hand-laid strips described above when paired across a shorter edge.
# search.py tries each rule in turn; "shortest" is the default for a single
# run.
PAIR_EDGE_RULES = ("shortest", "longest", "middle")
DEFAULT_PAIR_EDGE_RULE = "shortest"

# How many pairs go into each strip, decided per triangle part:
# - "pairs": none are joined; every pair is packed on its own.
# - "longest": the longest strip that still fits on the sheet (see
#   `longest_strip`), or all of a part's pairs, if fewer.
# - "half": half that (rounded up), which leaves shorter strips that can
#   fill the space a longest strip can't reach.
# search.py tries each in turn; "longest" is the default for a single run.
STRIP_RULES = ("longest", "pairs", "half")
DEFAULT_STRIP_RULE = "longest"

# Two edges count as equally long (so either may be chosen) within this
# relative tolerance, so an isosceles or equilateral triangle's choice of
# edge doesn't depend on floating-point noise in its DXF coordinates.
EDGE_LENGTH_RELATIVE_TOLERANCE = 1e-9


@dataclass
class Compound:
    """How a compound part (a pair or strip, packed in place of several
    copies of one triangle) maps back onto its triangles.

    `part` is the original triangle part. `members` holds one
    (rotation_degrees, offset) entry per triangle: in the compound's own
    local frame, that triangle is `part.polygon` rotated by
    `rotation_degrees` about the origin, then shifted by `offset`."""

    part: Part
    members: list[tuple[float, Point]]


def _edge_index(triangle: list[Point], rule: str) -> int:
    """The index i of the edge (triangle[i], triangle[i + 1]) that `rule`
    (see `PAIR_EDGE_RULES`) picks, the first one in vertex order among
    edges whose lengths tie."""
    lengths = [math.dist(triangle[i], triangle[(i + 1) % 3]) for i in range(3)]
    order = sorted(range(3), key=lambda i: lengths[i])
    if rule == "shortest":
        target = lengths[order[0]]
    elif rule == "longest":
        target = lengths[order[2]]
    elif rule == "middle":
        target = lengths[order[1]]
    else:
        raise ValueError(f"Unknown pairing edge rule {rule!r}; expected one of {PAIR_EDGE_RULES}.")
    tolerance = EDGE_LENGTH_RELATIVE_TOLERANCE * max(lengths)
    return next(i for i in range(3) if abs(lengths[i] - target) <= tolerance)


def _bounding_box_area(polygon: list[Point]) -> float:
    """The area of `polygon`'s axis-aligned bounding box."""
    minx, miny, maxx, maxy = bounding_box(polygon)
    return (maxx - minx) * (maxy - miny)


def pair_polygon(triangle: list[Point], rule: str) -> tuple[list[Point], Compound, float]:
    """The parallelogram two copies of `triangle` make when they share the
    edge `rule` picks, as (parallelogram, members, side_length): the
    parallelogram's outline, its two triangles as `Compound.members`
    (with a placeholder part; see `pair_parts`), and the length of the
    parallelogram's side that lies along the x axis.

    The parallelogram is turned so that one of its sides lies along the
    positive x axis from its first vertex, choosing whichever side gives the
    smaller bounding box. That matters because pyFit only tries rotations
    that are multiples of its rotation step: a side along the x axis means
    every step that divides 90 degrees can lay the parallelogram square to
    the sheet's edges, which a row of them needs. It's also the side strips
    are built along (see `strip_polygon`)."""
    if len(triangle) != 3:
        raise ValueError(f"Only triangles can be paired, not a {len(triangle)}-sided polygon.")
    i = _edge_index(triangle, rule)
    a, b, c = triangle[i], triangle[(i + 1) % 3], triangle[(i + 2) % 3]
    # the second triangle is the first turned 180 degrees about the shared
    # edge's midpoint m: p -> 2m - p, which sends a and b to each other and
    # c to the parallelogram's fourth corner
    twice_m = (a[0] + b[0], a[1] + b[1])
    c_opposite = (twice_m[0] - c[0], twice_m[1] - c[1])
    parallelogram = [c, a, c_opposite, b]

    best: tuple[float, float, float] | None = None  # (bbox area, rotation, side length)
    for end in (a, b):
        side_angle = math.degrees(math.atan2(end[1] - c[1], end[0] - c[0]))
        rotation = (-side_angle) % 360.0
        area = _bounding_box_area(rotate_polygon(parallelogram, rotation))
        if best is None or area < best[0] - 1e-12:
            best = (area, rotation, math.dist(c, end))
    assert best is not None
    _, frame_rotation, side_length = best
    second_offset = rotate_polygon([twice_m], frame_rotation)[0]
    members = [(frame_rotation, (0.0, 0.0)), ((frame_rotation + 180.0) % 360.0, second_offset)]
    placeholder = Part(name="", polygon=triangle, quantity=0)
    return (
        rotate_polygon(parallelogram, frame_rotation),
        Compound(placeholder, members),
        side_length,
    )


# A pair of another shape counts only if its density (area over the area of
# the smallest rectangle around it, at any angle) beats the shape's own by
# more than this factor, so that two squares, say, stay unpaired.
PAIR_DENSITY_GAIN = 1.0 + 1e-6

# Two copies overlap if their intersection exceeds this fraction of a copy's
# area (a sliver of rounding where they touch is allowed).
PAIR_OVERLAP_FRACTION = 1e-9


def _drop_collinear(points: list[Point]) -> list[Point]:
    """`points` without vertices lying on the line through their neighbors."""
    kept: list[Point] = []
    n = len(points)
    for i in range(n):
        (ax, ay), (bx, by), (cx, cy) = points[i - 1], points[i], points[(i + 1) % n]
        cross = (bx - ax) * (cy - by) - (by - ay) * (cx - bx)
        scale = math.hypot(bx - ax, by - ay) * math.hypot(cx - bx, cy - by)
        if abs(cross) > 1e-9 * max(scale, 1e-300):
            kept.append((bx, by))
    return kept


def _min_rectangle(shape: Polygon) -> tuple[float, float]:
    """(area, angle in degrees of one of its sides) of the smallest
    rectangle around `shape`, at any angle."""
    rectangle = cast(Polygon, shape.minimum_rotated_rectangle)
    (x0, y0), (x1, y1) = list(rectangle.exterior.coords)[:2]
    return float(rectangle.area), math.degrees(math.atan2(y1 - y0, x1 - x0))


def _x_side(outline: list[Point]) -> float | None:
    """The length of the side of the parallelogram `outline` that runs
    along the positive x axis from its first vertex, or None if no side
    does."""
    a, b = outline[0], outline[1]
    if b[0] > a[0] and abs(b[1] - a[1]) <= 1e-9 * (b[0] - a[0]):
        return math.dist(a, b)
    return None


def _is_parallelogram(outline: list[Point]) -> bool:
    """Whether `outline` has four vertices and its opposite sides are
    parallel."""
    if len(outline) != 4:
        return False
    a, b, c, d = outline
    for (ux, uy), (vx, vy) in (
        ((b[0] - a[0], b[1] - a[1]), (c[0] - d[0], c[1] - d[1])),
        ((c[0] - b[0], c[1] - b[1]), (d[0] - a[0], d[1] - a[1])),
    ):
        if abs(ux * vy - uy * vx) > 1e-9 * math.hypot(ux, uy) * math.hypot(vx, vy):
            return False
    return True


def _frame_rotation(outline: list[Point], parallelogram: bool, rect_angle: float) -> float:
    """The rotation that lays a pair square to the axes: for a
    parallelogram, the one putting a side along the x axis (the side giving
    the smaller bounding box, the longer side if they tie), so strips can
    run along it; otherwise the one squaring up its smallest rectangle."""
    if not parallelogram:
        return (-rect_angle) % 360.0
    best: tuple[float, float, float] | None = None  # (bbox area, -side length, rotation)
    for i in range(2):
        (x0, y0), (x1, y1) = outline[i], outline[i + 1]
        rotation = (-math.degrees(math.atan2(y1 - y0, x1 - x0))) % 360.0
        key = (
            round(_bounding_box_area(rotate_polygon(outline, rotation)), 12),
            -math.dist((x0, y0), (x1, y1)),
        )
        if best is None or key < best[:2]:
            best = (key[0], key[1], rotation)
    assert best is not None
    return best[2]


def pair_shape(polygon: list[Point]) -> tuple[list[Point], Compound, float | None] | None:
    """The best pair of `polygon` and a copy of it turned 180 degrees, as
    (outline, members, side_length), or None if no pair packs more densely
    than the shape alone. `members` is a `Compound` with a placeholder part
    (see `pair_parts`); `side_length` is the length of the outline's side
    along the x axis if the outline is a parallelogram, so it can make
    strips (see `strip_polygon`), or None if it can't.

    Where the copy goes: turning a shape 180 degrees about the midpoint of
    one of its edges lands that edge exactly on itself, reversed, so the two
    copies share it whole (the triangle pairing above is the special case of
    a three-sided shape). Those positions are tried for every edge, along
    with every vertex of the two copies' no-fit polygon (every position
    where they touch at a corner). A position counts if the copies don't
    overlap, join along an edge into one outline without holes, and pack
    more densely than the shape alone: area over the area of the smallest
    rectangle around the outline, at any angle. Among those, a
    parallelogram wins (parallelograms side by side make gap-free strips),
    then the smallest rectangle."""
    original = Polygon(polygon)
    area = float(original.area)
    alone, _ = _min_rectangle(original)
    turned = [(-x, -y) for x, y in polygon]
    n = len(polygon)
    candidates = [
        (polygon[i][0] + polygon[(i + 1) % n][0], polygon[i][1] + polygon[(i + 1) % n][1])
        for i in range(n)
    ]
    for ring in no_fit_polygon(polygon, turned, PRECISE_SCALE):
        candidates.extend(ring)

    best: tuple[tuple, Point, list[Point], bool, float] | None = None
    for tx, ty in candidates:
        copy = Polygon([(x + tx, y + ty) for x, y in turned])
        if original.intersection(copy).area > PAIR_OVERLAP_FRACTION * area:
            continue
        union = unary_union([original, copy])
        if not isinstance(union, Polygon) or union.interiors:
            continue
        rect, rect_angle = _min_rectangle(union)
        if 2 * area / rect <= PAIR_DENSITY_GAIN * area / alone:
            continue
        outline = _drop_collinear([(float(x), float(y)) for x, y in union.exterior.coords[:-1]])
        parallelogram = _is_parallelogram(outline)
        key = (not parallelogram, round(rect, 12), round(float(union.convex_hull.area), 12))
        if best is None or key < best[0]:
            best = (key, (tx, ty), outline, parallelogram, rect_angle)
    if best is None:
        return None

    _, (tx, ty), outline, parallelogram, rect_angle = best
    frame_rotation = _frame_rotation(outline, parallelogram, rect_angle)
    outline = orient_ccw(rotate_polygon(outline, frame_rotation))
    # put the outline's lowest (then leftmost) vertex first, as `_x_side`
    # expects
    start = min(range(len(outline)), key=lambda i: (round(outline[i][1], 9), outline[i][0]))
    outline = outline[start:] + outline[:start]
    second_offset = rotate_polygon([(tx, ty)], frame_rotation)[0]
    members = [(frame_rotation, (0.0, 0.0)), ((frame_rotation + 180.0) % 360.0, second_offset)]
    placeholder = Part(name="", polygon=polygon, quantity=0)
    side = _x_side(outline) if parallelogram else None
    return outline, Compound(placeholder, members), side


def strip_polygon(
    parallelogram: list[Point], pair: Compound, side_length: float, pairs_per_strip: int
) -> tuple[list[Point], list[tuple[float, Point]]]:
    """A strip of `pairs_per_strip` copies of the pair `parallelogram` (with
    triangles `pair.members` and x-axis side `side_length`, as
    `pair_polygon` returns them), each shifted `side_length` further along
    the x axis, as (outline, members). Copies of a parallelogram shifted
    along one of its own sides meet edge to edge, so the strip is itself a
    parallelogram: the convex hull of all their corners."""
    members = [
        (rotation, (ox + j * side_length, oy))
        for j in range(pairs_per_strip)
        for rotation, (ox, oy) in pair.members
    ]
    corners = [(x + j * side_length, y) for j in range(pairs_per_strip) for x, y in parallelogram]
    hull = cast(Polygon, MultiPoint(corners).convex_hull)
    outline = orient_ccw([(float(x), float(y)) for x, y in list(hull.exterior.coords)[:-1]])
    return outline, members


def longest_strip(parallelogram: list[Point], side_length: float, sheet: Sheet) -> int:
    """The most pairs a strip of `parallelogram` can hold and still fit on an
    empty `sheet`, lying along either of the sheet's sides (at least 1)."""
    minx, miny, maxx, maxy = bounding_box(parallelogram)
    width, height = maxx - minx, maxy - miny
    best = 1
    for along, across in ((sheet.width, sheet.height), (sheet.height, sheet.width)):
        if height <= across:
            best = max(best, int((along - width) // side_length) + 1)
    return best


def _pairs_per_strip(
    strip: str, parallelogram: list[Point], side_length: float, pair_count: int, sheet: Sheet
) -> int:
    """How many pairs each strip holds for one triangle part, by `strip`
    (see `STRIP_RULES`)."""
    if strip == "pairs":
        return 1
    longest = min(longest_strip(parallelogram, side_length, sheet), pair_count)
    if strip == "longest":
        return max(1, longest)
    if strip == "half":
        return max(1, math.ceil(longest / 2))
    raise ValueError(f"Unknown strip rule {strip!r}; expected one of {STRIP_RULES}.")


def pair_parts(
    parts: list[Part], rule: str, strip: str, sheet: Sheet, shapes: bool = False
) -> tuple[list[Part], dict[str, Compound]]:
    """`parts` with each triangle part's copies paired up across the edge
    `rule` picks (see `PAIR_EDGE_RULES`), and the pairs joined into strips
    as `strip` decides for `sheet` (see `STRIP_RULES`), as (packing_parts,
    compounds). With `shapes`, other parts are paired too, where pairing
    helps (see `pair_shape`; `rule` doesn't apply to them, and only pairs
    that are parallelograms make strips longer than one pair).

    A triangle part with quantity q makes q // 2 pairs. With k pairs per
    strip, those become (q // 2) // k strips of 2k triangles, named
    "<name>*<2k>", plus one shorter strip of the pairs left over (a lone
    pair is named "<name>*2"), plus, when q is odd, one copy of the triangle
    itself. Parts needed only once, parts that aren't triangles (unless
    `shapes`), and shapes that don't gain from pairing pass through
    unchanged. `compounds` maps each compound part's name to
    the `Compound` that `unpair_placements` needs to split it back up."""
    packing_parts: list[Part] = []
    compounds: dict[str, Compound] = {}
    names = {part.name for part in parts}

    def add(part: Part, outline: list[Point], members: list, quantity: int) -> None:
        name = f"{part.name}*{len(members)}"
        if name in names or name in compounds:
            raise ValueError(
                f"Can't pair part {part.name!r}: the name {name!r} is already a part name."
            )
        compounds[name] = Compound(part, members)
        packing_parts.append(
            Part(name=name, polygon=outline, quantity=quantity, allow_mirror=part.allow_mirror)
        )

    for part in parts:
        if part.quantity < 2 or (len(part.polygon) != 3 and not shapes):
            packing_parts.append(part)
            continue
        side: float | None
        if len(part.polygon) == 3:
            parallelogram, pair, side = pair_polygon(part.polygon, rule)
        else:
            paired = _pair_shape_cached(part.polygon)
            if paired is None:
                packing_parts.append(part)
                continue
            parallelogram, pair, side = paired
        pair_count = part.quantity // 2
        if side is None:
            pairs_per_strip = 1
            side_length = 0.0
        else:
            side_length = side
            pairs_per_strip = _pairs_per_strip(strip, parallelogram, side_length, pair_count, sheet)
        full_strips, leftover_pairs = divmod(pair_count, pairs_per_strip)
        for size, quantity in ((pairs_per_strip, full_strips), (leftover_pairs, 1)):
            if size and quantity:
                if side is None:
                    # a pair that isn't a parallelogram keeps its own outline
                    outline, members = parallelogram, list(pair.members)
                else:
                    outline, members = strip_polygon(parallelogram, pair, side_length, size)
                add(part, outline, members, quantity)
        if part.quantity % 2:
            packing_parts.append(
                Part(
                    name=part.name,
                    polygon=part.polygon,
                    quantity=1,
                    allow_mirror=part.allow_mirror,
                )
            )
    return packing_parts, compounds


# The original name, kept for callers that pair triangles only.
def pair_triangles(
    parts: list[Part], rule: str, strip: str, sheet: Sheet
) -> tuple[list[Part], dict[str, Compound]]:
    """`pair_parts` with triangles only."""
    return pair_parts(parts, rule, strip, sheet)


_PAIR_SHAPE_CACHE: dict[tuple, tuple[list[Point], Compound, float | None] | None] = {}


def _pair_shape_cached(polygon: list[Point]) -> tuple[list[Point], Compound, float | None] | None:
    """`pair_shape`, remembered per outline: a search pairs the same parts
    once per strategy, and finding a shape's best pair is the slow part."""
    key = tuple((float(x), float(y)) for x, y in polygon)
    if key not in _PAIR_SHAPE_CACHE:
        _PAIR_SHAPE_CACHE[key] = pair_shape(list(key))
    return _PAIR_SHAPE_CACHE[key]


def unpair_placements(
    placements: list[Placement], compounds: dict[str, Compound]
) -> list[Placement]:
    """`placements` with each placed compound part replaced by its
    triangles' own placements, in the original part's terms (its name, and a
    rotation, mirror flag, and position that `transform_polygon` turns
    `part.polygon` into the triangle's final outline). Other placements pass
    through unchanged.

    Mirroring the compound reverses the direction of each member's own
    rotation: a mirror followed by a rotation by r equals a rotation by -r
    followed by the mirror. Each triangle's final polygon is recomputed from
    the returned transform rather than copied from the compound's, so a
    report's transform fields and its outlines can't disagree."""
    result: list[Placement] = []
    for placement in placements:
        compound = compounds.get(placement.part_name)
        if compound is None:
            result.append(placement)
            continue
        sign = -1.0 if placement.mirrored else 1.0
        dx, dy = placement.position
        for member_rotation, member_offset in compound.members:
            ox, oy = transform_polygon(
                [member_offset], placement.rotation_degrees, placement.mirrored, 0.0, 0.0
            )[0]
            rotation = (placement.rotation_degrees + sign * member_rotation) % 360.0
            position = (float(dx + ox), float(dy + oy))
            result.append(
                Placement(
                    part_name=compound.part.name,
                    sheet_index=placement.sheet_index,
                    position=position,
                    rotation_degrees=float(rotation),
                    mirrored=placement.mirrored,
                    polygon=transform_polygon(
                        compound.part.polygon,
                        rotation,
                        placement.mirrored,
                        position[0],
                        position[1],
                    ),
                )
            )
    return result
