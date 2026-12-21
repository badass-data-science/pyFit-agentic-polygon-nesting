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
# MCP server exposing pyfit as tools for an agentic assistant to nest
# parts onto sheet stock interactively: try a job spec, see each sheet's
# layout rendered inline, get a structured placement report -- all
# without shelling out to the `pyfit` CLI and parsing stdout. Mirrors
# pyLair's own mcp_server.py (design/preview/report/export tools, all
# built on a shared api.py). Requires the optional `mcp` dependency
# (`pip install -e ".[mcp]"`); console script `pyfit-mcp`.
#
from __future__ import annotations

import asyncio

from mcp.server.fastmcp import Context, FastMCP, Image

from .api import nest_result_report, run_nest, search_requested, write_nest_files
from .geometry import NestResult, Sheet
from .preview import render_sheet_preview_png_bytes

mcp = FastMCP("pyfit")

# Shared parameters across all four tools:
#   sheet_width, sheet_height, parts, rotation_step_degrees, and the
#   optional search's pair (pair_triangles is an older name for it),
#   restarts, anneal_iterations, seed,
#   time_limit_seconds (see api.run_nest and search.search; all off by
#   default, which gives plain pyFit's one bottom-left-fill pass), and
#   spacing and sheet_margin, the clearances left for the cutter between
#   parts and from the sheet's edges (see clearance.py; both default to 0,
#   parts packed flush)
# `parts` is a list of job-spec part dicts, each: {"name", "quantity",
# "dxf" (path to a DXF file with exactly one closed loop) or "polygon"
# (inline [[x, y], ...] list), "allow_mirror" (optional, default true)}.
# A malformed job/part spec or an out-of-range rotation_step_degrees
# raises ValueError, which FastMCP's dispatcher turns into an
# isError=True tool result -- see api.py:load_part/run_nest.
#
# Every tool also accepts an implicit MCP Context (excluded from the
# tool's own parameter schema, per FastMCP's find_context_parameter) and
# is async: run_nest's actual packing work is synchronous and can run
# long on a large or scrap-reuse-heavy job, so it's offloaded to a
# worker thread (asyncio.to_thread) to keep the event loop free to
# actually send progress notifications while it runs, rather than
# blocking the whole server for the duration of one tool call. If the
# calling client requested progress (a progressToken on the request --
# see Context.report_progress), it gets a heartbeat each time
# packer.pack tries a sheet for the current part instance, so a slow
# job doesn't look frozen mid-call. With no context (e.g. calling these
# functions directly, as tests do) or no progressToken, this is a no-op
# and packing still runs in a thread -- just silently. During a search,
# progress counts finished search runs plus the fraction of the current
# run's parts placed, out of the runs planned, so it keeps rising across
# runs rather than restarting at zero with each one.


def _job(sheet_width: float, sheet_height: float, parts: list[dict]) -> dict:
    return {"sheet": {"width": sheet_width, "height": sheet_height}, "parts": parts}


def _options(
    pair: bool,
    restarts: int,
    anneal_iterations: int,
    seed: int,
    time_limit_seconds: float | None,
    spacing: float,
    sheet_margin: float,
) -> dict:
    return {
        "pair": pair,
        "restarts": restarts,
        "anneal_iterations": anneal_iterations,
        "seed": seed,
        "time_limit_seconds": time_limit_seconds,
        "spacing": spacing,
        "sheet_margin": sheet_margin,
    }


async def _run_nest(
    job: dict, rotation_step_degrees: float, ctx: Context | None, options: dict
) -> tuple[Sheet, NestResult]:
    loop = asyncio.get_running_loop()

    def on_progress(placed: int, total: int, sheet_index: int) -> None:
        if ctx is None:
            return
        message = f"placed {placed}/{total} parts (checking sheet {sheet_index + 1})"
        asyncio.run_coroutine_threadsafe(ctx.report_progress(placed, total, message), loop)

    def on_search_progress(
        run: int, runs_planned: int, placed: int, total: int, best: float | None
    ) -> None:
        if ctx is None:
            return
        best_text = "" if best is None else f", best score so far {best:.4f}"
        message = f"search run {run + 1}/{runs_planned} (placed {placed}/{total} parts){best_text}"
        progress = run + (placed / total if total else 0.0)
        asyncio.run_coroutine_threadsafe(ctx.report_progress(progress, runs_planned, message), loop)

    searching = search_requested(options["pair"], options["restarts"], options["anneal_iterations"])
    return await asyncio.to_thread(
        run_nest,
        job,
        rotation_step_degrees=rotation_step_degrees,
        on_progress=on_progress if ctx is not None and not searching else None,
        on_search_progress=on_search_progress if ctx is not None and searching else None,
        **options,
    )


@mcp.tool()
async def design_nest(
    sheet_width: float,
    sheet_height: float,
    parts: list[dict],
    rotation_step_degrees: float = 15.0,
    pair: bool = False,
    pair_triangles: bool = False,
    restarts: int = 0,
    anneal_iterations: int = 0,
    seed: int = 0,
    time_limit_seconds: float | None = None,
    spacing: float = 0.0,
    sheet_margin: float = 0.0,
    ctx: Context | None = None,
) -> dict:
    """Pack a set of parts onto sheet stock (no files written) and return
    a summary -- sheets used and per-sheet utilization -- so an agent can
    cheaply try job specs (part counts, sheet size, rotation step) before
    asking for a full placement report or file export. Reports MCP
    progress (a placement heartbeat) on a large job if the caller
    requested it.

    By default this is one greedy bottom-left-fill pass. To search for a
    tighter layout: pair=True nests parts two at a time, the second turned
    180 degrees (triangles as parallelograms and strips, often far tighter
    for triangle panels, and fast; other shapes where a pair packs more
    densely, such as trapezoids and L shapes; pair_triangles=True is an
    older name for the same thing);
    restarts=N tries N more strategies and keeps the best (each costs
    about one plain run; the first is plain pyFit, so the result is never
    worse); anneal_iterations=N then refines it with N cheap
    simulated-annealing steps; seed makes the search reproducible;
    time_limit_seconds caps it. A search adds a "search" summary: the
    layout's score (sheets used plus a fraction for how full and how
    compact the last sheet is; lower is better), the winning strategy,
    and each sheet's envelope (the rectangle its parts occupy from the
    sheet's corner; the rest is one offcut).

    spacing leaves at least that gap between any two parts, and
    sheet_margin at least that gap between any part and the sheet's edge,
    in the job's units: room for the cutter's kerf (the width of material
    a laser, router bit, or blade removes). Both default to 0, which packs
    parts flush; positions and outlines in results are always the parts'
    true outlines."""
    _sheet, result = await _run_nest(
        _job(sheet_width, sheet_height, parts),
        rotation_step_degrees,
        ctx,
        _options(
            pair or pair_triangles,
            restarts,
            anneal_iterations,
            seed,
            time_limit_seconds,
            spacing,
            sheet_margin,
        ),
    )
    summary = {
        "sheets_used": result.sheets_used,
        "utilization_by_sheet": result.utilization_by_sheet,
    }
    if result.search is not None:
        summary["search"] = result.search
    return summary


@mcp.tool()
async def preview_nest(
    sheet_width: float,
    sheet_height: float,
    parts: list[dict],
    rotation_step_degrees: float = 15.0,
    pair: bool = False,
    pair_triangles: bool = False,
    restarts: int = 0,
    anneal_iterations: int = 0,
    seed: int = 0,
    time_limit_seconds: float | None = None,
    spacing: float = 0.0,
    sheet_margin: float = 0.0,
    ctx: Context | None = None,
) -> list:
    """Render a quick 2D preview of every sheet's layout (boundary plus
    every placed part's outline, labeled with utilization) and return them
    inline as images, so a nesting result can be seen in-conversation
    before committing to any file export. Reports MCP progress (a
    placement heartbeat) on a large job if the caller requested it.
    Takes the same optional search and clearance parameters as
    design_nest (pair, restarts, anneal_iterations, seed,
    time_limit_seconds, spacing, sheet_margin)."""
    sheet, result = await _run_nest(
        _job(sheet_width, sheet_height, parts),
        rotation_step_degrees,
        ctx,
        _options(
            pair or pair_triangles,
            restarts,
            anneal_iterations,
            seed,
            time_limit_seconds,
            spacing,
            sheet_margin,
        ),
    )
    content: list = []
    for sheet_index in range(result.sheets_used):
        placements_on_sheet = [p for p in result.placements if p.sheet_index == sheet_index]
        png_bytes = render_sheet_preview_png_bytes(
            sheet,
            placements_on_sheet,
            sheet_number=sheet_index + 1,
            utilization=result.utilization_by_sheet[sheet_index],
        )
        content.append(
            f"sheet {sheet_index + 1}: {len(placements_on_sheet)} parts, "
            f"{result.utilization_by_sheet[sheet_index] * 100.0:.1f}% utilized"
        )
        content.append(Image(data=png_bytes, format="png"))
    return content


@mcp.tool()
async def get_nest_report(
    sheet_width: float,
    sheet_height: float,
    parts: list[dict],
    rotation_step_degrees: float = 15.0,
    pair: bool = False,
    pair_triangles: bool = False,
    restarts: int = 0,
    anneal_iterations: int = 0,
    seed: int = 0,
    time_limit_seconds: float | None = None,
    spacing: float = 0.0,
    sheet_margin: float = 0.0,
    ctx: Context | None = None,
) -> dict:
    """Pack a set of parts onto sheet stock and return the full placement
    report as structured data (sheets used, per-sheet utilization, and
    every part instance's sheet index, position, rotation, and mirror
    flag) without writing any files. Reports MCP progress (a placement
    heartbeat) on a large job if the caller requested it. Takes the same
    optional search and clearance parameters as design_nest
    (pair, restarts, anneal_iterations, seed,
    time_limit_seconds, spacing, sheet_margin)."""
    _sheet, result = await _run_nest(
        _job(sheet_width, sheet_height, parts),
        rotation_step_degrees,
        ctx,
        _options(
            pair or pair_triangles,
            restarts,
            anneal_iterations,
            seed,
            time_limit_seconds,
            spacing,
            sheet_margin,
        ),
    )
    return nest_result_report(result)


@mcp.tool()
async def export_nest(
    output_path: str,
    sheet_width: float,
    sheet_height: float,
    parts: list[dict],
    rotation_step_degrees: float = 15.0,
    preview: bool = False,
    pair: bool = False,
    pair_triangles: bool = False,
    restarts: int = 0,
    anneal_iterations: int = 0,
    seed: int = 0,
    time_limit_seconds: float | None = None,
    spacing: float = 0.0,
    sheet_margin: float = 0.0,
    ctx: Context | None = None,
) -> dict:
    """Pack a set of parts and write output files to disk (mirrors the
    `pyfit` CLI): one DXF per sheet actually used, written to
    "<output_path>_sheet<N>.dxf". preview=True also writes
    "<output_path>_sheet<N>.png". Returns the list of files written
    alongside the full placement report. Reports MCP progress (a
    placement heartbeat) on a large job if the caller requested it.
    Takes the same optional search and clearance parameters as
    design_nest (pair, restarts, anneal_iterations, seed,
    time_limit_seconds, spacing, sheet_margin)."""
    sheet, result = await _run_nest(
        _job(sheet_width, sheet_height, parts),
        rotation_step_degrees,
        ctx,
        _options(
            pair or pair_triangles,
            restarts,
            anneal_iterations,
            seed,
            time_limit_seconds,
            spacing,
            sheet_margin,
        ),
    )
    files_written = write_nest_files(sheet, result, output_path, preview=preview)
    report = nest_result_report(result)
    report["files_written"] = files_written
    return report


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
