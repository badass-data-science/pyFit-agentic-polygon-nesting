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


from typing import cast

import pyclipper
from shapely.geometry import MultiPolygon, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.validation import make_valid

from .geometry import Point, orient_ccw

# pyclipper works in scaled 64-bit integer coordinates, not floats; this
# scale factor was chosen to give ~6 decimal digits of sub-unit precision
# without risking integer overflow for sheets/parts sized in the tens of
# thousands of units (pyclipper's internal range comfortably covers
# coordinates up to roughly +-4.6e18 at this scale).
SCALE = 10**6

# A finer scale, used by the optional search (see packer.py's
# `precise_contact`): rounding to SCALE leaves the NFP's vertices up to
# half a millionth of a unit off, so a part placed flush against another
# at an NFP vertex can overlap it by a sliver of area -- enough for the
# packer's overlap check to reject the very positions that tile irrational
# shapes such as triangles. At 10**9, coordinates up to a few million
# units still sit far inside pyclipper's integer range.
PRECISE_SCALE = 10**9


def _to_int(polygon: list[Point], scale: int = SCALE) -> list[tuple[int, int]]:
    """`polygon`'s coordinates scaled and rounded to pyclipper's integer space."""
    return [(round(x * scale), round(y * scale)) for x, y in polygon]


def _from_int(polygon: list[tuple[int, int]], scale: int = SCALE) -> list[Point]:
    """The inverse of `_to_int`: pyclipper's integer coordinates back to floats."""
    return [(x / scale, y / scale) for x, y in polygon]


def _solid_pieces(contour: Polygon) -> list[Polygon]:
    """`contour` as one or more valid solid polygons.

    pyclipper's raw Minkowski contours aren't always valid polygons: two
    convex inputs can produce a contour that touches or crosses itself
    (seen for a parallelogram and a triangle from a frequency-2 geodesic
    dome, whose raw sum includes a 10-vertex contour pinched at one
    point). shapely's union refuses invalid input with a GEOS
    `TopologyException`, so such a contour is first split into valid
    pieces with `make_valid`, keeping every filled piece -- consistent with
    treating every contour as solid (see `no_fit_polygon`). Valid contours
    are returned unchanged, so this only affects inputs that used to
    raise."""
    if contour.is_valid:
        return [contour]
    pieces: list[Polygon] = []

    def collect(geom: BaseGeometry) -> None:
        if isinstance(geom, Polygon):
            if not geom.is_empty:
                pieces.append(geom)
        elif hasattr(geom, "geoms"):
            for sub_geom in geom.geoms:
                collect(sub_geom)

    collect(make_valid(contour))
    return pieces


def no_fit_polygon(
    stationary: list[Point], moving: list[Point], scale: int = SCALE
) -> list[list[Point]]:
    """The outer no-fit-polygon (NFP) of `moving` around a fixed `stationary`.

    The NFP is the set of reference-point positions where `moving`
    (translated so its local origin lands on that position, with no
    rotation/mirroring applied -- callers are responsible for
    rotating/mirroring `moving` themselves before calling this) touches or
    overlaps `stationary`. A moving-part reference point strictly inside the
    returned polygon overlaps the stationary shape; on the boundary, the two
    touch; outside, they don't overlap at all.

    Computed as the Minkowski sum of `stationary` and the point-reflection of
    `moving` through its own local origin (NFP(A, B) = A (+) (-B)), the
    standard technique -- verified against the hand-computable case of two
    unit squares (reference corner at origin), which must give the exact 2x2
    square from (-1,-1) to (1,1).

    Usually a single polygon for the convex shapes this package is built
    around, but the return type is always a list since a genuinely
    non-convex NFP could in principle be disjoint.

    A real gotcha: `pyclipper.MinkowskiSum(pattern, path, True)` sweeps
    `pattern` along each edge of the closed `path` and returns the *raw*
    swept contours rather than a single resolved polygon -- for a pattern
    that's small relative to the path, this includes an inner contour with
    opposite winding that looks like it's marking a hole, but isn't one: the
    true Minkowski sum of two convex filled shapes is always itself convex
    (hence simply connected, no holes possible -- verified against an
    independent ground truth, the convex hull of all pairwise vertex-sums,
    on a small-pattern/large-path case where the raw Clipper output was
    misleading). The fix is to treat every returned contour as an
    independent *solid* region and take their union (via shapely, ignoring
    winding direction) rather than trusting Clipper's own winding-implied
    fill rule -- confirmed to recover the correct hole-free result on that
    same case.

    This union-of-solids treatment assumes the true result has no legitimate
    holes, which holds for the convex shapes this package targets (pyLair's
    triangular panels, and irregular-but-simple shapes generally) but would
    be wrong for a genuinely non-convex NFP with a real unreachable pocket --
    out of scope for this package.

    Raw contours that aren't valid polygons (self-touching or
    self-crossing) are repaired first; see `_solid_pieces`.

    `scale` is the integer grid pyclipper works on: `SCALE` by default,
    `PRECISE_SCALE` for the optional search's precise contact.
    """
    reflected_moving = [(-x, -y) for x, y in moving]
    stationary_int = _to_int(orient_ccw(stationary), scale)
    reflected_int = _to_int(orient_ccw(reflected_moving), scale)

    raw_contours = pyclipper.MinkowskiSum(reflected_int, stationary_int, True)
    solids = [
        piece for poly in raw_contours for piece in _solid_pieces(Polygon(_from_int(poly, scale)))
    ]
    resolved = unary_union(solids)

    polygons = (
        list(resolved.geoms) if isinstance(resolved, MultiPolygon) else [cast(Polygon, resolved)]
    )
    return [orient_ccw(cast(list[Point], list(poly.exterior.coords)[:-1])) for poly in polygons]
