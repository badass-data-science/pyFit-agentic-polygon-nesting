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

import argparse
import json
import math
import sys
import time
from typing import Callable

from .api import nest_result_report, run_nest, search_requested, write_nest_files

# Minimum time between progress heartbeats printed to stderr -- packer.pack
# can call on_progress far more often than this on a large or scrap-reuse-
# heavy job (see packer.py), so this throttles wall-clock output rate, not
# how often the packer itself reports in.
PROGRESS_MIN_INTERVAL_SECONDS = 2.0

_JOB_SPEC_EXAMPLE = """\
Job spec example:

  {
    "sheet": {"width": 96, "height": 48},
    "parts": [
      {"name": "shapeA", "dxf": "facetype1.dxf", "quantity": 120, "allow_mirror": true},
      {"name": "shapeB", "polygon": [[0,0],[1,0],[0,1]], "quantity": 10, "allow_mirror": false}
    ]
  }

Each part gives its outline either as "dxf" (a path to a DXF file containing
exactly one closed loop, e.g. one of pyLair's own "-T/--face-templates" panel
cutting templates) or "polygon" (an inline list of [x, y] points), plus
"quantity" (how many of that shape are needed) and optionally "allow_mirror"
(default true; set false for chirality-sensitive material, where a
mirror-image placement isn't interchangeable with the original).
"""


def _make_progress_printer() -> Callable[[int, int, int], None]:
    """A packer.pack on_progress callback that prints a throttled heartbeat
    to stderr (see PROGRESS_MIN_INTERVAL_SECONDS)."""
    state = {"last_printed": 0.0}

    def _on_progress(placed: int, total: int, sheet_index: int) -> None:
        now = time.monotonic()
        if now - state["last_printed"] < PROGRESS_MIN_INTERVAL_SECONDS:
            return
        state["last_printed"] = now
        print(
            f"pyfit: placed {placed}/{total} parts (checking sheet {sheet_index + 1})...",
            file=sys.stderr,
            flush=True,
        )

    return _on_progress


def _make_search_progress_printer() -> Callable[[int, int, int, int, float | None], None]:
    """A search.search on_progress callback that prints a throttled
    heartbeat to stderr (see PROGRESS_MIN_INTERVAL_SECONDS): which run the
    search is on, how far that run has got, and the best score so far."""
    state = {"last_printed": 0.0}

    def _on_progress(
        run: int, runs_planned: int, placed: int, total: int, best: float | None
    ) -> None:
        now = time.monotonic()
        if now - state["last_printed"] < PROGRESS_MIN_INTERVAL_SECONDS:
            return
        state["last_printed"] = now
        best_text = "" if best is None else f", best score so far {best:.4f}"
        print(
            f"pyfit: search run {run + 1}/{runs_planned} (placed {placed}/{total} parts){best_text}...",
            file=sys.stderr,
            flush=True,
        )

    return _on_progress


def _build_parser() -> argparse.ArgumentParser:
    """The `pyfit` command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="pyfit",
        description="A general-purpose 2D nesting (bin-packing) tool. "
        "Copyright 2026 by Emily Williams.",
        epilog=_JOB_SPEC_EXAMPLE,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-j",
        "--job",
        metavar="PATH",
        required=True,
        help="Path to a job spec JSON file describing the sheet size and the "
        "parts to nest (see the job spec example below).",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="PATH",
        required=True,
        help='Path prefix for output file(s). Writes "<output>_sheet1.dxf", '
        '"<output>_sheet2.dxf", ... (one file per sheet actually used) and '
        '"<output>_report.json".',
    )
    parser.add_argument(
        "-R",
        "--rotation-step",
        metavar="DEGREES",
        type=float,
        default=15.0,
        help="Degrees between candidate rotation angles tried during "
        "placement search. A smaller step considers more orientations "
        "(denser search, better packing, slower); a larger step is faster "
        "but coarser. Must be greater than zero and less than 360. "
        "Default 15.",
    )
    parser.add_argument(
        "-P",
        "--preview",
        action="store_true",
        help='Also save a quick 2D preview image ("<output>_sheet1.png", '
        '"<output>_sheet2.png", ...) of each sheet\'s layout -- the sheet '
        "boundary plus every placed part's outline -- so a result can be "
        "sanity-checked without opening a DXF viewer.",
    )
    clearance = parser.add_argument_group(
        "clearance for the cutter",
        "By default parts may touch each other and the sheet's edges. A laser, "
        "router bit, or blade removes a strip of material as it cuts (its "
        "kerf), so leave room for it. Both values are in the job's units.",
    )
    clearance.add_argument(
        "--spacing",
        metavar="GAP",
        type=float,
        default=0.0,
        help="Keep at least this gap between any two parts' outlines, e.g. the "
        "cutter's kerf, plus any extra clearance you want. Default 0.",
    )
    clearance.add_argument(
        "--sheet-margin",
        metavar="GAP",
        type=float,
        default=0.0,
        help="Keep at least this gap between any part and the sheet's edges, "
        "for rough or out-of-square stock edges, or clamps. Default 0.",
    )
    search = parser.add_argument_group(
        "optional search",
        "By default pyFit makes one greedy bottom-left-fill pass. These options "
        "search for a better layout instead, keeping the best by its score: "
        "sheets used, then how little is left on the last sheet, then how "
        'compactly the last sheet is filled (reported under "search" in the '
        "JSON output). The first run of a search with --restarts is always "
        "plain pyFit, so the result is never worse than the default.",
    )
    search.add_argument(
        "--pair",
        "--pair-triangles",
        dest="pair",
        action="store_true",
        help="Nest parts two at a time, the second copy turned 180 degrees "
        "against the first, each pair split back into its parts in the "
        "output. Triangles pair into parallelograms, and pairs that are "
        "parallelograms (two triangles, two trapezoids, two of some L "
        "shapes) also join into strips, which pack far more tightly than "
        "parts placed one by one. Other shapes pair only where the pair "
        "packs more densely than the shape alone. Mirror images are never "
        "introduced, so this is safe with allow_mirror false. "
        "(--pair-triangles is an older name for this option.)",
    )
    search.add_argument(
        "--restarts",
        metavar="N",
        type=int,
        default=0,
        help="Pack N more times beyond the first, varying pairing, placement "
        "rule, part order, and the first part's starting rotation, and keep "
        "the best. Each restart costs about as much as a plain run. Default 0.",
    )
    search.add_argument(
        "--anneal",
        metavar="N",
        type=int,
        default=0,
        help="After the restarts, refine the best layout with N steps of "
        "simulated annealing (small random changes to part order and "
        "rotations, kept when they help). Each step is a re-pack with every "
        "part's rotation fixed, much cheaper than a restart. Default 0.",
    )
    search.add_argument(
        "--seed",
        metavar="N",
        type=int,
        default=0,
        help="Seed for the search's random choices: the same job, options, and "
        "seed give the same layout (unless --time-limit cuts the search "
        "short). Default 0.",
    )
    search.add_argument(
        "--time-limit",
        metavar="SECONDS",
        type=float,
        default=None,
        help="Stop starting new search runs after this many seconds; the run "
        "under way finishes, and the best layout so far is used.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help='Suppress the "placed N/M parts..." progress heartbeat this '
        "command otherwise prints to stderr every couple of seconds while "
        "packing a large job, so a slow run doesn't look frozen.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    if argv is None:
        argv = sys.argv[1:]

    # Running with no arguments at all prints full usage help (to stdout,
    # like -h/--help) rather than argparse's terser "required arguments
    # missing" error -- friendlier for someone who just typed `pyfit`.
    if not argv:
        parser.print_help()
        sys.exit(1)

    args = parser.parse_args(argv)

    if not (0 < args.rotation_step < 360):
        parser.error("-R/--rotation-step must be greater than zero and less than 360.")
    if args.restarts < 0:
        parser.error("--restarts must be zero or more.")
    if args.anneal < 0:
        parser.error("--anneal must be zero or more.")
    if args.time_limit is not None and args.time_limit <= 0:
        parser.error("--time-limit must be greater than zero.")
    if not (math.isfinite(args.spacing) and args.spacing >= 0):
        parser.error("--spacing must be zero or more.")
    if not (math.isfinite(args.sheet_margin) and args.sheet_margin >= 0):
        parser.error("--sheet-margin must be zero or more.")

    with open(args.job) as f:
        job = json.load(f)

    searching = search_requested(args.pair, args.restarts, args.anneal)
    on_progress = None if args.quiet or searching else _make_progress_printer()
    on_search_progress = None if args.quiet or not searching else _make_search_progress_printer()

    try:
        sheet, result = run_nest(
            job,
            rotation_step_degrees=args.rotation_step,
            on_progress=on_progress,
            pair=args.pair,
            restarts=args.restarts,
            anneal_iterations=args.anneal,
            seed=args.seed,
            time_limit_seconds=args.time_limit,
            on_search_progress=on_search_progress,
            spacing=args.spacing,
            sheet_margin=args.sheet_margin,
        )
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    files_written = write_nest_files(sheet, result, args.output, preview=args.preview)

    report = nest_result_report(result)
    report["files_written"] = files_written
    report_path = f"{args.output}_report.json"
    with open(report_path, "w") as f:
        json.dump(report, f, indent=2)

    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
