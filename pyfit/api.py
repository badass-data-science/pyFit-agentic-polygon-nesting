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
# Shared programmatic entry point used by both the `pyfit` CLI and the
# MCP server, so job-spec parsing and packing logic lives in exactly one
# place. Domain errors (a malformed part spec, a bad job spec) raise
# ValueError rather than printing and exiting, so callers -- including
# FastMCP's tool dispatcher, which turns an uncaught ValueError into an
# isError=True tool result -- can handle them however's appropriate.
#
from __future__ import annotations

from typing import Callable

from .clearance import check_clearance, restore, with_clearance
from .geometry import NestResult, Part, Sheet
from .io_dxf import import_polygons_from_dxf, write_sheet_dxf
from .packer import pack
from .preview import save_sheet_preview
from .search import SearchProgress, search


def load_part(spec: dict) -> Part:
    """Build a Part from one job-spec part dict: {"name", "quantity",
    "dxf" or "polygon", "allow_mirror" (optional, default True)}. Raises
    ValueError if the spec is missing a required field, gives neither "dxf"
    nor "polygon", or points at a DXF file that isn't exactly one closed
    loop."""
    name = spec.get("name")
    if name is None:
        raise ValueError('Part spec is missing required field "name".')
    if "quantity" not in spec:
        raise ValueError(f'Part {name!r} is missing required field "quantity".')

    if "dxf" in spec:
        loops = import_polygons_from_dxf(spec["dxf"])
        if len(loops) != 1:
            raise ValueError(
                f"Part {name!r}: DXF file {spec['dxf']!r} must contain exactly one closed loop, "
                f"found {len(loops)}."
            )
        polygon = loops[0]
    elif "polygon" in spec:
        polygon = [(float(x), float(y)) for x, y in spec["polygon"]]
    else:
        raise ValueError(f'Part {name!r} must specify either "dxf" or "polygon".')

    return Part(
        name=name,
        polygon=polygon,
        quantity=int(spec["quantity"]),
        allow_mirror=bool(spec.get("allow_mirror", True)),
    )


def search_requested(pair: bool = False, restarts: int = 0, anneal_iterations: int = 0) -> bool:
    """Whether these options ask for the optional search (see `run_nest`)
    rather than a plain bottom-left-fill run."""
    return bool(pair) or restarts > 0 or anneal_iterations > 0


def run_nest(
    job: dict,
    rotation_step_degrees: float = 15.0,
    on_progress: Callable[[int, int, int], None] | None = None,
    *,
    pair: bool = False,
    pair_triangles: bool = False,
    restarts: int = 0,
    anneal_iterations: int = 0,
    seed: int = 0,
    time_limit_seconds: float | None = None,
    on_search_progress: SearchProgress | None = None,
    spacing: float = 0.0,
    sheet_margin: float = 0.0,
) -> tuple[Sheet, NestResult]:
    """Parse a job spec dict ({"sheet": {"width", "height"}, "parts": [...]})
    and pack it. Returns the parsed Sheet alongside the NestResult so
    callers that go on to write files (see write_nest_files) don't have to
    re-parse the job spec. Raises ValueError on a malformed job/part spec
    or an out-of-range option.

    With the defaults, this is one plain bottom-left-fill run
    (`packer.pack`), and on_progress, if given, is forwarded to it (see
    there for its signature and how often it fires) -- a heartbeat for a
    caller that wants to show a large job is still working, not frozen.

    pair (pairing triangles, and other shapes where pairs pack more
    densely; pair_triangles is an older name for the same option),
    restarts (extra multi-start runs), and
    anneal_iterations (simulated-annealing steps) turn on the optional
    search instead (`search.search`; see there, and `search_requested`),
    with seed and time_limit_seconds; its heartbeat goes to
    on_search_progress instead of on_progress. The result's `search` field
    then summarizes the search.

    spacing (the smallest gap between parts) and sheet_margin (the smallest
    gap between a part and the sheet's edge) leave room for the cutter's
    kerf (see `clearance.py`). Both default to 0, which packs outlines
    flush, exactly as before. The result always holds the parts' true
    outlines."""
    if not (0 < rotation_step_degrees < 360):
        raise ValueError(
            "rotation_step_degrees (CLI: -R/--rotation-step) must be greater than zero and less than 360."
        )
    if restarts < 0:
        raise ValueError("restarts (CLI: --restarts) must be zero or more.")
    if anneal_iterations < 0:
        raise ValueError("anneal_iterations (CLI: --anneal) must be zero or more.")
    if time_limit_seconds is not None and time_limit_seconds <= 0:
        raise ValueError("time_limit_seconds (CLI: --time-limit) must be greater than zero.")
    check_clearance(spacing, sheet_margin)

    real_sheet = Sheet(width=float(job["sheet"]["width"]), height=float(job["sheet"]["height"]))
    true_parts = [load_part(spec) for spec in job["parts"]]
    clearance = spacing > 0 or sheet_margin > 0
    if clearance:
        parts, sheet, shift = with_clearance(true_parts, real_sheet, spacing, sheet_margin)
    else:
        parts, sheet = true_parts, real_sheet
    pair = pair or pair_triangles
    if search_requested(pair, restarts, anneal_iterations):
        result = search(
            parts,
            sheet,
            rotation_step_degrees=rotation_step_degrees,
            pair=pair,
            restarts=restarts,
            anneal_iterations=anneal_iterations,
            seed=seed,
            time_limit_seconds=time_limit_seconds,
            on_progress=on_search_progress,
        )
    else:
        result = pack(
            parts, sheet, rotation_step_degrees=rotation_step_degrees, on_progress=on_progress
        )
    if clearance:
        result = restore(result, true_parts, real_sheet, shift)
    return real_sheet, result


def nest_result_report(result: NestResult) -> dict:
    """The structured, file-free part of a nesting report: sheet count,
    per-sheet utilization, and every part's final placement, plus a
    "search" summary when the optional search produced the result (see
    `search.search`). Callers that write files (the CLI, export_nest) add
    their own "files_written" key on top of this."""
    report = {
        "sheets_used": result.sheets_used,
        "utilization_by_sheet": result.utilization_by_sheet,
        "placements": [
            {
                "part_name": p.part_name,
                "sheet_index": p.sheet_index,
                "position": list(p.position),
                "rotation_degrees": p.rotation_degrees,
                "mirrored": p.mirrored,
            }
            for p in result.placements
        ],
    }
    if result.search is not None:
        report["search"] = result.search
    return report


def write_nest_files(
    sheet: Sheet, result: NestResult, output_path: str, preview: bool = False
) -> list[str]:
    """Write one DXF (and, if preview=True, one PNG) per sheet actually
    used to "<output_path>_sheet<N>.<ext>". Returns the list of paths
    written, in the same order the CLI reports them."""
    files_written = []
    for sheet_index in range(result.sheets_used):
        placements_on_sheet = [p for p in result.placements if p.sheet_index == sheet_index]
        sheet_path = f"{output_path}_sheet{sheet_index + 1}.dxf"
        write_sheet_dxf(placements_on_sheet, sheet, sheet_path)
        files_written.append(sheet_path)

        if preview:
            preview_path = f"{output_path}_sheet{sheet_index + 1}.png"
            save_sheet_preview(
                sheet,
                placements_on_sheet,
                preview_path,
                sheet_number=sheet_index + 1,
                utilization=result.utilization_by_sheet[sheet_index],
            )
            files_written.append(preview_path)
    return files_written
