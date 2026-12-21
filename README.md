# pyFit - Agentic Irregular 2D Polygon Nesting (Bin-Packing) Tool

[![CI](https://github.com/badass-data-science/pyFit-agentic-polygon-nesting/actions/workflows/ci.yml/badge.svg)](https://github.com/badass-data-science/pyFit-agentic-polygon-nesting/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%20%7C%203.10%20%7C%203.11%20%7C%203.12-blue.svg)](pyproject.toml)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/badass-data-science/pyFit-agentic-polygon-nesting/actions/workflows/ruff.yml)
[![Mypy](https://img.shields.io/badge/types-mypy-blue.svg)](https://github.com/badass-data-science/pyFit-agentic-polygon-nesting/actions/workflows/mypy.yml)
[![CodeQL](https://github.com/badass-data-science/pyFit-agentic-polygon-nesting/actions/workflows/codeql.yml/badge.svg)](https://github.com/badass-data-science/pyFit-agentic-polygon-nesting/actions/workflows/codeql.yml)
[![Development Status: Alpha](https://img.shields.io/badge/status-alpha-red.svg)](CHANGELOG.md)

<img src="blog-posts/images/nest_sheet1_pylair_triangles.png" alt="nesting-example" width="416" height="312">

A general-purpose 2D irregular-polygon nesting (bin-packing) tool: given a set of 2D shapes and how many of each you need, arranges them onto rectangular sheet stock (plywood, acrylic, sheet metal, ...) with minimal wasted material, and writes out a ready-to-cut **DXF file per sheet** (plus a JSON placement report) for your laser cutter or CNC router.

This started as a follow-on to [pyLair](https://github.com/badass-data-science/pyLair-agentic-geodesics) — pyLair's Bill of Materials tells you exactly which triangular panel shapes a geodesic dome needs and how many of each, but has nothing to say about how to lay them out on actual material. `pyfit` is deliberately **not** a pyLair module, though — it's a standalone tool that happens to read the DXF files pyLair (or any other CAD tool) can produce, so it's equally usable for unrelated 2D cutting/fabrication problems.

For the fuller story behind this project — why it exists, the algorithm design decisions, a real bug caught and fixed along the way, and how it was built — see the [introductory blog post](blog-posts/introducing-pyfit.md).

## Installation

```
pip install pyfit-agentic-polygon-nesting
```

The distribution name is `pyfit-agentic-polygon-nesting` (`pyfit` was already
taken on PyPI by an unrelated project), but the importable package, CLI
command, and MCP console script are all still `pyfit`/`pyfit-mcp` — see
"Naming note" in [AGENTS.md](AGENTS.md) for the full history.

For local development, install from a checkout instead:

```
pip install -e .
```

For running the test suite:

```
pip install -e ".[test]"
pytest
```

With coverage:

```
pytest --cov=pyfit --cov-report=term-missing
```

For linting and type checking (what CI runs):

```
pip install -e ".[lint]"
ruff check pyfit tests
mypy
```

## Usage

```
pyfit -j job.json -o output/nest
```

writes `output/nest_sheet1.dxf`, `output/nest_sheet2.dxf`, ... (one file per sheet actually used) plus `output/nest_report.json`, and prints the same report to stdout. Add `-P/--preview` to also write `output/nest_sheet1.png`, ... — a quick 2D render of each sheet's layout (boundary plus every placed part's outline) for a fast sanity check without opening a DXF viewer.

While a large job packs, `pyfit` prints a `placed N/M parts (checking sheet K)...` heartbeat to stderr every couple of seconds, so a slow run doesn't look frozen (stdout stays clean JSON either way). Pass `-q/--quiet` to suppress it.

A job spec is JSON describing the sheet size and the parts to nest:

```json
{
  "sheet": {"width": 96, "height": 48},
  "parts": [
    {"name": "shapeA", "dxf": "facetype1.dxf", "quantity": 120, "allow_mirror": true},
    {"name": "shapeB", "polygon": [[0, 0], [1, 0], [0, 1]], "quantity": 10, "allow_mirror": false}
  ]
}
```

Each part gives its outline either as `"dxf"` (a path to a DXF file containing exactly one closed loop) or `"polygon"` (an inline list of `[x, y]` points), a `"quantity"`, and optionally `"allow_mirror"` (default `true`; set `false` for chirality-sensitive material, where flipping a shape over isn't the same as another copy of it — e.g. wood grain, a printed pattern, or a one-sided finish).

### Leaving room for the cutter

A laser beam, router bit, or saw blade removes a strip of material as it cuts, its **kerf**: a few tenths of a millimeter for a laser, the bit's whole diameter for a router. By default `pyfit` lets parts touch each other and the sheet's edges, so a cutter following each outline eats into the neighboring part, or runs off a rough sheet edge. Two options leave room, both in the job's units:

| Option | What it keeps |
|---|---|
| `--spacing GAP` | At least `GAP` between any two parts' outlines. Use the kerf, plus any extra clearance you want. |
| `--sheet-margin GAP` | At least `GAP` between any part and the sheet's edges, for rough or out-of-square stock edges, or clamps. |

`pyfit` packs each outline enlarged by half the spacing, with sharp (mitred) corners, so two enlarged outlines that touch leave their true outlines the full spacing apart; corner gaps can come out wider, never narrower. Reports, previews, and DXF files always show the **true** outlines, at the positions to cut, and utilization is measured with the true parts on the real sheet. Both default to 0, which packs exactly as before. They combine with every search option: an enlarged triangle is still a triangle, so `--pair` still pairs it.

Clearance costs material. On 13 isosceles and 8 equilateral frequency-2 dome panels (edges about 0.55 and 0.62), `--pair` fits all 21 on one 2×2 sheet; with `--spacing 0.01`, it needs two.

### Using pyLair's panel templates as input

pyLair's `-T/--face-templates` flag writes one DXF cutting template per unique panel shape (`<output>_facetype1.dxf`, ...) and reports a `panel_count` for each in its Bill of Materials. Point a `pyfit` job spec's `"dxf"` fields at those files and their `"quantity"` at the reported counts, and `pyfit` will figure out how to arrange them on your actual stock. There's no code coupling between the two projects — pyLair writes plain DXF files, and `pyfit`'s DXF importer doesn't know or care where a shape came from, the same way any CAD tool could read pyLair's output.

### Searching for a tighter layout

By default `pyfit` makes one greedy pass: each part takes the best position for itself alone and never revisits it. That's fast and predictable, but it can leave a lot on the table. Triangles suffer most: a person laying pyLair's frequency-2 dome panels out by hand puts them in strips of alternating up- and down-pointing triangles, which a part-by-part greedy pass almost never finds. Five options search for a better layout instead:

| Option | What it does | Cost |
|---|---|---|
| `--pair` | Nests parts two at a time, the second copy turned 180° against the first, then splits each pair back into its parts in the output. Two copies of a triangle, turned about a shared edge, always make a parallelogram. Other shapes pair where the pair packs more densely than the shape alone (by the smallest rectangle around it): two right-angled or isosceles trapezoids, or two L shapes with equal arms, make a parallelogram; a T shape or an uneven L makes a denser, irregular outline; squares and regular polygons stay unpaired. Parallelogram pairs also join into strips of several pairs side by side. Tries each choice of shared triangle edge and part order, with and without other shapes paired, and keeps the best (up to twelve quick runs). Never mirrors a part, so it's safe with `allow_mirror: false`. `--pair-triangles` is an older name for this option. | Quick: a strip counts as one part. |
| `--restarts N` | Packs N more times, varying the pairing and strip rules (if pairing), the placement rule, the part order, and the first part's starting rotation, and keeps the best. The first run is always plain `pyfit`, so the result is never worse than the default; with `--pair`, the next runs are the quick paired ones, so 12 or more restarts (6 when only triangles pair) are never worse than `--pair` alone either. | About one plain run each. |
| `--anneal N` | Then refines the best layout with N steps of simulated annealing: swap two parts in the packing order, move one, or turn one, re-pack, and keep the change if it helps (and, early on, sometimes even if it doesn't, to escape a dead end). | Much cheaper per step than a restart: each part's rotation is fixed. |
| `--seed N` | Seeds the random choices, so the same job and options give the same layout. Default 0. | — |
| `--time-limit SECONDS` | Stops starting new runs after this long; the best layout so far is used. | — |

Layouts are compared by one **score** (lower is better): the number of sheets, plus the average of two fractions of the last sheet, how full it is and how much of it its **envelope** covers (the rectangle from the sheet's corner to the furthest point any part reaches). Fewer sheets always win; then a last sheet holding less (the rest went onto earlier sheets); then a more compact one, leaving one large usable offcut instead of scattered slivers. A search adds a `"search"` object to the report with the score, the winning strategy, each sheet's envelope, and how many runs it made.

Search runs vary the placement rule among `left` (the default, described in "How it works"), `bottom` (lowest first), `envelope` (keep the used region compact), and `origin` (pyFit's rule before `left` became the default; see "Earlier results" below).

Some measured results, each checked independently with `shapely` for overlaps and containment:

- **8 equilateral + 13 isosceles frequency-2 dome panels on a 2×2 sheet:** plain `pyfit` needs two sheets; `--pair` fits all 21 on one (78.4% used) in about a second, matching a hand layout.
- **The whole frequency-2 dome** (60 isosceles + 20 equilateral panels, 2×2 sheets): plain `pyfit`, 5 sheets in 189 s; `--pair`, 4 sheets in 14 s.
- **Ten 3-4-5 right triangles on a 6×8 sheet:** paired into 3×4 rectangles, two sheets, the first 100% used.
- **8 L shapes with equal arms (2×2, arms 1 wide) on a 6×4 sheet:** plain `pyfit`, two sheets; `--pair`, one, 100% used (each pair is a 3×2 rectangle).
- **5 squares, 9 right triangles, and 4 L-shapes on a 4×3 sheet:** still two sheets, but sheet 1 goes from 80.3% used (plain) to 86.7% (`--pair`, alone or with `--restarts 8`) to 92.7% (`--pair --restarts 8 --anneal 200`, default seed), leaving the second sheet emptier.

## MCP interface

For agentic use (an LLM assistant interactively nesting parts), install the `mcp` extra:

```
pip install "pyfit-agentic-polygon-nesting[mcp]"
```

This provides a `pyfit-mcp` console command: an [MCP](https://modelcontextprotocol.io) server (stdio transport) exposing four tools, all sharing one parameter schema (`sheet_width`, `sheet_height`, `parts` — a list of job-spec part dicts, see above — and `rotation_step_degrees`, plus the optional search's `pair` (or its older name `pair_triangles`), `restarts`, `anneal_iterations`, `seed`, and `time_limit_seconds`, and the clearances `spacing` and `sheet_margin`; see "Searching for a tighter layout" and "Leaving room for the cutter" above):

| Tool | Purpose |
|---|---|
| `design_nest` | Packs the parts (no files written) and returns sheets-used and per-sheet utilization (plus the `"search"` summary, if a search ran) — a cheap way to try job specs. |
| `preview_nest` | Renders each sheet's 2D layout and returns them as inline images, so a result can be seen in-conversation before any file is written. |
| `get_nest_report` | Returns the full placement report (sheet index, position, rotation, mirror flag per part instance) as structured data, no files. |
| `export_nest` | Writes one DXF per sheet actually used to disk (optionally a preview PNG too, via `preview=True`). Returns the paths written plus the full placement report. |

Configure it in an MCP client (e.g. Claude Code/Desktop) by pointing at the `pyfit-mcp` command. All four tools share the same validation as the CLI (`pyfit/api.py:run_nest`/`load_part`) — a malformed job spec or an out-of-range rotation step raises a clear error rather than producing a bad or silent result.

All four tools also report [MCP progress notifications](https://modelcontextprotocol.io) on a large job, if the calling client requested them (i.e. sent a progress token): a heartbeat each time the packer tries a sheet for the current part instance, so a slow call doesn't look frozen mid-request. During a search, progress counts finished search runs plus the fraction of the current run's parts placed, so it keeps rising across runs instead of starting over with each one. This works because packing itself runs in a worker thread while the tool `await`s it, keeping the server's event loop free to actually send those notifications out. With no progress token (or when calling the tool functions directly, e.g. in tests), this is simply a no-op.

## OpenClaw skill

For [OpenClaw](https://docs.openclaw.ai) users, this repo ships a skill at [`skills/pyfit/SKILL.md`](skills/pyfit/SKILL.md) that teaches an OpenClaw agent when and how to invoke the `pyfit` CLI (job spec format, flags, output files) without any MCP setup. To use it:

1. Install `pyfit` itself (see "Installation" above) — the skill gates on the `pyfit` command being on `PATH`.
2. Merge [`openclaw.config.snippet.jsonc`](openclaw.config.snippet.jsonc) into your `~/.openclaw/openclaw.json`, pointing `skills.load.extraDirs` at this repo's `skills/` directory.

OpenClaw will then discover and enable the skill on its next run. This is a separate integration path from the MCP server above — the skill is for an OpenClaw agent shelling out to the `pyfit` CLI directly; `pyfit-mcp` is for any MCP-capable client (including OpenClaw, if it supports MCP servers) making structured tool calls instead.

## Knowledge graph

This repo also carries a [graphify](https://github.com/safishamsi/graphify)-generated knowledge graph of its own codebase and docs, tracked at `graphify-out/graph.html` (interactive, open in any browser — no server needed), `graphify-out/GRAPH_REPORT.md` (audit report: god nodes, cross-community bridges, surprising cross-doc connections), and `graphify-out/graph.json` (raw graph data). It's a snapshot, not auto-regenerated — re-run `/graphify` (see [AGENTS.md](AGENTS.md)) if the codebase has since changed significantly and you want it current again.

## How it works

A closed 2D shape's set of legal (non-overlapping) placements relative to another fixed shape is described by their **no-fit-polygon (NFP)**: the region a moving shape's reference point must stay outside of to avoid overlapping the stationary one. `pyfit` computes NFPs via [`pyclipper`](https://github.com/fonttools/pyclipper) (Python bindings to the mature Clipper library) using the standard Minkowski-sum technique, verified against a hand-computable case (the NFP of two unit squares is exactly the 2×2 square from (-1,-1) to (1,1)) before anything was built on top of it.

On top of that primitive, `pyfit` runs a **bottom-left-fill heuristic**: place the largest parts first, and for each part instance, try a range of rotation angles (and mirrored orientations, unless `allow_mirror` is `false`) at a configurable step size (`-R/--rotation-step`, default 15°), computing the combined set of valid positions against every already-placed part plus the sheet boundary, and picking the leftmost-then-bottommost one. "Leftmost" means where the part's own leftmost vertex lands (the lowest of them, if several are equally far left), so every rotation is judged by a point on its outline; a tilted part's bounding box can reach further left or lower than the part itself, so ranking by it would favor tilted parts. Each part instance tries every already-opened sheet in order, earliest first, before a new one gets opened — so leftover scrap on an earlier sheet gets reused instead of every miss immediately starting a fresh sheet.

This is a **heuristic, not a globally optimal solver** — irregular 2D bin-packing is NP-hard, and this is the same family of approach used by tools like SVGnest/DeepNest. The optional search (`pyfit/search.py`, see "Searching for a tighter layout" above) builds on this same placement step rather than replacing it: triangle pairing changes what gets placed, multi-start changes the order and rules it's placed by, and simulated annealing refines the order and rotations of the best result. It finds better layouts, but still not provably optimal ones.

**Complexity.** For one part instance trying one sheet, the candidate-point search costs O(P) no-fit-polygon computations plus O(P²) pairwise NFP-ring intersection checks, where P is the number of parts already placed on that sheet. That repeats once per candidate orientation (O(360 / rotation_step_degrees) of them) and, when scrap reuse forces trying more than one already-opened sheet, once per sheet tried — so a full run of N part instances costs on the order of N × orientations × P² geometry operations in the worst case. This is exactly why a finer `-R/--rotation-step` and heavier scrap reuse (more, fuller sheets to search) directly trade off against wall-clock time, as measured below. In practice, overlap checks run on candidates in rank order and stop at the first valid one, and a placed part whose bounding box can't touch a candidate's is skipped without any polygon intersection, so most candidates never pay for a check (2.4 to 3 times faster than checking them all, with identical results).

### A real gotcha worth knowing about

`pyclipper.MinkowskiSum` on a closed path doesn't return a single resolved polygon — it returns the *raw* sweep contours, which for a small pattern swept around a larger path includes an inner contour that looks like a hole but isn't one (the Minkowski sum of two convex filled shapes is always itself convex, hence never has a hole — verified against an independent ground truth, the convex hull of all pairwise vertex sums, on a case where the raw Clipper output was misleading). The fix, in `pyfit/nfp.py`, is to treat every returned contour as an independent solid region and take their union via `shapely` rather than trusting Clipper's own winding-direction-implied fill rule. This assumes the true NFP has no legitimate holes, which holds for the convex/simple shapes this package targets, but would be wrong for a genuinely non-convex shape with a real unreachable pocket — out of scope here.

### A second gotcha: flush contact and rounding

pyclipper works in integers, so `pyfit` scales coordinates by 10⁶ and rounds. For shapes with whole-number coordinates (the unit squares of the first tests) that's exact. For irrational coordinates (every pyLair triangle) it isn't: the NFP vertex that should put a part exactly flush against another lands up to half a millionth of a unit inside it, an overlap of about 3×10⁻⁸ of area for two frequency-2 panel pairs sharing an edge. The default overlap tolerance is 10⁻⁹, so the flush position is rejected and the part goes somewhere worse. This is a large part of why plain `pyfit` leaves triangle layouts scattered.

So `pyfit` uses **precise contact** (`packer.py`, `CONTACT_DEPTH_TOLERANCE`): it computes NFPs on a 10⁹ grid instead and accepts overlaps no deeper, on average along the moving part's outline, than four of those grid steps (4×10⁻⁹ units), far below any cutting tolerance. Positions differing by less than 10⁻⁷ count as tied when ranked, so leftover rounding can't decide between rotations.

### A third gotcha: self-touching contours

The raw Minkowski contours aren't always valid polygons either: a parallelogram and a triangle, both convex, gave a contour pinched at one point, which `shapely`'s union refuses (`TopologyException: side location conflict`). `nfp.py` now splits any invalid contour into valid pieces (`make_valid`) before the union, keeping every filled piece; valid contours are untouched. The regression test checks the result against the convex hull of every pairwise vertex difference.

### Earlier results

Until 2026-12-20, `pyfit` ranked positions by where each part's *local origin* landed (the point (0, 0) of its outline as given), on the coarser 10⁶ grid. Within one rotation that ranks positions the same way, but across rotations it compares wherever the origin happens to sit inside each rotated outline, so it could prefer a rotation that sits further right. Layouts made before then won't match today's output exactly. The search still tries that rule as `origin`, and `tests/test_packer.py` keeps golden values showing that `origin` on the coarse grid reproduces the old output.

### Known limitations

- **Candidate placement points aren't fully exhaustive.** The bottom-left-fill search considers the sheet's own corners, every NFP vertex, every NFP-vs-sheet-boundary crossing, and every NFP-vs-NFP crossing between different already-placed parts — this is what lets, for example, six unit squares tile a 3×2 sheet perfectly rather than needlessly spilling onto a second sheet. It still isn't full NFP-boundary tracing, so it can occasionally miss an even tighter placement. Every candidate is explicitly re-validated for overlap and sheet containment before being accepted, though, so this can only produce a *non-optimal* placement, never an *invalid* one.
- **Better placement isn't always fewer sheets.** Fair ranking and precise contact use fewer sheets on most jobs tried (100 sheets against 103 across eight jobs, mostly pyLair dome panels), but a greedy pass with no lookahead can still lose a sheet on a given job.
- **The search costs time in proportion to what you ask for.** A restart costs about as much as a plain run (with `--pair`, the first, plain run of a multi-start is usually the slowest by far, since pairing makes the rest quicker), so `--restarts` on a large job can take minutes; use `--time-limit` to cap it. Annealing steps are cheap per step but add up.
- **Pairs are two copies of one part, the second turned 180°.** Two different parts never pair, a part never pairs with its mirror image, and only pairs that are parallelograms make strips.
- **One clearance for every part, and no shared cuts.** `--spacing` applies the same gap everywhere; parts that could share a single cut line (common-line cutting) are still written as separate closed outlines.
- **Rectangular sheets only.** No support (yet) for irregular stock outlines or offcuts with existing cutouts.
- **Reusing scrap across sheets costs real search time on large, many-sheet jobs.** Every part instance now tries each already-opened sheet in turn, and each try means a full NFP-based candidate search against everything already placed there. A cheap area check skips sheets with too little *aggregate* remaining area to possibly fit (an exact, safe filter — it never wrongly skips a sheet that could actually fit), but a sheet can still have plenty of leftover area in a shape nothing fits, and that case still costs a full search per miss. Measured on a real 40-panel, 3-sheet job of small pyLair triangles: about 3x slower than the previous (no-reuse) behavior at the default rotation step, but back to roughly the same speed at a coarser one. `-R/--rotation-step` is the direct lever for this trade-off (fewer tried orientations means fewer NFP computations per sheet-miss) — widen it for a large job if packing feels slow, at the cost of a somewhat coarser search.

## Project structure

| File | Responsibility |
|---|---|
| `pyfit/geometry.py` | `Part`/`Sheet`/`Placement`/`NestResult` data model, plus polygon transforms (rotate/mirror/translate about a local origin) and area/bounding-box helpers. |
| `pyfit/nfp.py` | No-fit-polygon computation via `pyclipper`, with the Minkowski-sum union fix described above. |
| `pyfit/packer.py` | The bottom-left-fill placement heuristic, including trying every already-opened sheet in order before starting a new one, plus an optional `on_progress` callback (a heartbeat, fired per sheet tried per part instance) for the CLI/MCP progress reporting described above. `pack()` is the default; `_pack_sequence()` is the shared core, taking a part order, per-part orientations, a placement priority, and precise contact. |
| `pyfit/pairing.py` | Pairing: pairs of a part with a copy turned 180° (always a parallelogram for a triangle; for other shapes, the densest pair found), strips of parallelogram pairs, as "compound" parts, and splitting placed compounds back into their parts. |
| `pyfit/search.py` | The optional search: the layout score, multi-start strategies, and simulated annealing, all built on `packer._pack_sequence()`. |
| `pyfit/clearance.py` | `--spacing` and `--sheet-margin`: enlarging outlines and adjusting the sheet before packing, and restoring the true outlines afterward. |
| `pyfit/sheet.py` | Sheet-boundary containment (`inner_fit_bounds`, exact for a rectangular sheet via bounding-box math, no NFP needed) and utilization reporting. |
| `pyfit/io_dxf.py` | A minimal hand-written raw DXF reader (reconstructs closed loops from independent `LINE` entities, e.g. pyLair's face templates) and writer (one file per sheet), with no DXF library dependency — matching pyLair's own writers. |
| `pyfit/preview.py` | Renders a quick 2D preview PNG (`-P/--preview`) of a sheet's layout (boundary plus every placed part's outline), the same role as pyLair's own preview module. |
| `pyfit/api.py` | Programmatic entry point shared by the CLI and the MCP server: `run_nest(...)`/`load_part(...)` (job-spec parsing and packing, plain or with the optional search) and `nest_result_report(...)`/`write_nest_files(...)` (structured report and file output), all `ValueError`-raising on bad input rather than printing and exiting. |
| `pyfit/mcp_server.py` | MCP server (`pyfit-mcp` console command, optional `mcp` extra): `design_nest`/`preview_nest`/`get_nest_report`/`export_nest` tools built on `pyfit/api.py`. |
| `pyfit/cli.py` | `argparse`-based command-line entry point, built on `pyfit/api.py`. |
| `tests/` | pytest suite: unit tests per module, plus subprocess-level CLI integration tests. |
| `skills/pyfit/SKILL.md` | OpenClaw skill teaching an agent when/how to invoke the `pyfit` CLI. See "OpenClaw skill" above. |
| `openclaw.config.snippet.jsonc` | A snippet to merge into `~/.openclaw/openclaw.json` to register the above skill. |
| `graphify-out/` | Tracked: `graph.html`/`GRAPH_REPORT.md`/`graph.json`, a knowledge-graph snapshot of this repo. See "Knowledge graph" above. Everything else in this directory (extraction cache, cost log, community labels) is gitignored local/derived state. |

## License

MIT.
