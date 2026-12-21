# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
This project has not yet adopted semantic version releases; entries are grouped
by date instead.

## 2026-12-20

### Added

- An optional search for tighter layouts (`pyfit/search.py`,
  `pyfit/pairing.py`), off by default: triangle pairing and strips
  (`--pair-triangles`), multi-start (`--restarts N`), simulated annealing
  (`--anneal N`), `--seed`, and `--time-limit`. The same options are on
  `api.run_nest` and all four MCP tools (`pair_triangles`, `restarts`,
  `anneal_iterations`, `seed`, `time_limit_seconds`). Layouts are compared
  by a score (sheets used, then how full and how compact the last sheet
  is), and a search adds a `"search"` summary to the report. A reader's
  hand layout of 21 frequency-2 dome panels on one 2x2 sheet, which plain
  pyFit spreads over two, is now found in about a second; a whole
  frequency-2 dome's panels drop from 5 sheets to 4.
- Placement priorities `bottom` and `envelope` for the search.
- Pairing for shapes other than triangles (`pairing.pair_shape`): a copy
  turned 180 degrees is set against the original wherever their pair packs
  most densely, preferring parallelograms, which also make strips (two
  trapezoids, two L shapes with equal arms). Shapes that gain nothing,
  such as squares, stay unpaired. The option is now `--pair` (`pair` on
  `api.run_nest` and the MCP tools); `--pair-triangles` and
  `pair_triangles` remain as older names. Eight equal-armed L shapes on a
  6x4 sheet now take one sheet instead of two; triangle-only jobs are
  unchanged.
- Clearance for the cutter's kerf (`pyfit/clearance.py`): `--spacing GAP`
  keeps at least that gap between parts, and `--sheet-margin GAP` at least
  that gap from the sheet's edges (`spacing` and `sheet_margin` on
  `api.run_nest` and all four MCP tools). Outlines are packed enlarged by
  half the spacing, with mitred corners; reports and DXF files show the
  true outlines. Both default to 0, which changes nothing.

### Changed

- **Default output changes.** Positions are ranked by where each part's
  leftmost vertex lands (the lowest such vertex), instead of its local
  origin, so every rotation is compared fairly; and no-fit polygons are
  computed on a 10^9 grid with overlaps up to 4e-9 deep allowed ("precise
  contact"), so parts with irrational coordinates, such as pyLair's
  triangles, can sit flush. Across eight test jobs (mostly pyLair dome
  panels), sheets used fell from 103 to 100; one job used one more.
  Results made before this change won't match exactly; the old rule
  remains available to the search as `origin`.
- Reported positions are `0.0`, never `-0.0`.

- Bottom-left-fill is 2.4 to 3 times faster: candidate positions are
  checked for overlap in rank order, stopping at the first valid one, and
  placed parts that can't touch a candidate are skipped by a
  bounding-box test. This change alone left output byte-identical.

### Fixed

- `no_fit_polygon` no longer raises `TopologyException` when pyclipper
  returns a self-touching contour (seen for a parallelogram and a
  triangle); invalid contours are split into valid pieces before the
  union.

## 2026-12-03

### Added

- Dedicated `ruff.yml`, `mypy.yml`, and `codeql.yml` GitHub Actions
  workflows (ruff/mypy moved out of `ci.yml`, which now runs only the
  test suite; CodeQL is new), each with its own README badge.

### Changed

- Development status lowered from Beta to Alpha (`pyproject.toml`
  classifier and README badge).
- `ci.yml` and `mypy.yml` pinned to `ubuntu-24.04` instead of
  `ubuntu-latest`: the latter now resolves to Ubuntu 26.04, for which
  `actions/setup-python` has no Python 3.9 build.

## 2026-07-29

### Added

- Knowledge graph snapshot via [graphify](https://github.com/safishamsi/graphify):
  `graphify-out/graph.html` (interactive), `graphify-out/GRAPH_REPORT.md`
  (audit report), and `graphify-out/graph.json` (raw graph data) are now
  tracked; everything else under `graphify-out/` (extraction cache, cost
  log, community labels, interpreter/root pointers) is gitignored as
  local/derived state. Added `references` edges (manually, INFERRED,
  0.95 confidence) linking the CI workflow's Ruff/Mypy/Coverage steps to
  the `pyproject.toml` config sections they actually enforce, closing a
  gap the graph itself surfaced — those steps previously only linked to
  the parent CI-pipeline node. README/AGENTS.md updated to document both
  the graph and that manual edge (which a future full `/graphify` rebuild
  will silently drop unless re-added).

## 2026-07-28

### Changed

- Renamed the project from **Sheet-Nesting** to
  **agentic-irregular-polygon-nesting** (directory and `pyproject.toml`
  distribution name). The importable Python package, console-script command,
  and internal module paths were left unchanged at the time (`sheetnest`) —
  see the second rename below, same day.
- Switched license from GPL-3.0-or-later to MIT; added `LICENSE`.
- Updated the blog post's stale references to the geodesic dome project's
  earlier name over to pyLair, and fixed its links to point to pyLair's own
  repo and this project's renamed directory.
- Renamed the project again, same day, from **agentic-irregular-polygon-nesting**
  to **pyFit** (directory now `pyFit-agentic-polygon-nesting`). This time it's a
  full rename: the distribution name, the importable package (`sheetnest/` →
  `pyfit/`), the CLI command (`sheetnest` → `pyfit`), and the MCP console script
  (`sheetnest-mcp` → `pyfit-mcp`) are all `pyfit`, matching pyLair's own
  convention. All source file license headers were also brought in line with
  the MIT switch above (they'd still said GPL).
- Made the project PyPI-ready. The PyPI distribution name is now
  **pyfit-agentic-polygon-nesting** (`pyproject.toml`'s `[project] name`) —
  `pyfit` is already taken on PyPI by an unrelated neural-net library, so the
  "distribution name = package name = CLI command" convention from the rename
  above no longer holds for the distribution name specifically; the
  importable package and CLI/MCP console scripts are still `pyfit`/`pyfit-mcp`.
  Bumped the version from `0.0.1` to `0.1.0` for this first publish-ready
  release. See "Naming note" in `AGENTS.md` for the full history.

### Added

- `AGENTS.md`: agent-facing guide to setup, testing, module layout, and the
  Minkowski-sum NFP gotcha.
- MCP interface (`pyfit-mcp`, optional `mcp` extra): a `FastMCP` server
  exposing `design_nest`/`preview_nest`/`get_nest_report`/`export_nest` tools,
  mirroring pyLair's own MCP server pattern. `pyfit/api.py` factors the
  job-spec parsing and packing logic (previously private to `cli.py`) into a
  shared entry point (`load_part`, `run_nest`, `nest_result_report`,
  `write_nest_files`) used by both the CLI and the MCP server.
- Progress reporting for long-running jobs, so a slow nest doesn't look
  frozen: `packer.pack` gained an `on_progress(placed, total, sheet_index)`
  callback, fired once per sheet tried per part instance. The CLI prints a
  throttled `placed N/M parts (checking sheet K)...` heartbeat to stderr every
  ~2s (`-q/--quiet` to disable); the MCP tools became `async` and report MCP
  progress notifications via `Context.report_progress` when the calling
  client requests them, running the actual packing in a worker thread
  (`asyncio.to_thread`) so the server's event loop stays free to send them
  mid-call.
- CI (`.github/workflows/ci.yml`, GitHub Actions): runs `ruff check`, `mypy`,
  and `pytest` on Python 3.9 and 3.12 for every push/PR to `main`. Added a
  `lint` optional-dependency group (`ruff`, `mypy`, `types-shapely`) and
  `[tool.ruff]`/`[tool.mypy]` config to `pyproject.toml`; modernized
  `typing.List`/`Tuple`/`Optional` usage to PEP 585/604 builtin generics
  throughout to satisfy the new lint/type checks.
- PyPI packaging metadata: `classifiers`, `keywords`, and `[project.urls]`
  (Homepage/Repository/Issues/Changelog) in `pyproject.toml`, plus a
  `pyfit/py.typed` marker (PEP 561) so downstream type checkers pick up this
  package's type hints. Verified with `python -m build` + `twine check
  dist/*`. Not yet published to PyPI.
- README badges (CI, License, supported Python versions, dev status) and a
  `Typing :: Typed` classifier.
- A professionalization pass across code and docs, aimed at making the
  project a stronger portfolio/skills-demonstration piece:
  - Reformatted all of `pyfit/` from a 2-space to the standard 4-space PEP8
    convention (via `ruff format`), matching `tests/`, which had already
    used 4-space. CI now enforces this (`ruff format --check`).
  - Converted every public function/class's documentation from `#` comments
    to real triple-quoted docstrings (introspectable via `help()`/IDEs/doc
    generators, unlike comments), across `geometry.py`, `nfp.py`,
    `packer.py`, `sheet.py`, `io_dxf.py`, and `preview.py` (`api.py` and
    `mcp_server.py` already used real docstrings).
  - Added the previously-missing type hints to `pyfit/preview.py` (the only
    untyped module) and to several private helpers elsewhere that had
    partial signatures; turned on mypy's `disallow_untyped_defs` so this
    can't silently regress. Renamed `save_sheet_preview`'s `the_filename`
    parameter to `path`, matching every other module's naming.
  - Rewrote `pyfit/cli.py` from hand-rolled `getopt` parsing (including a
    ~35-line hand-written help string) to `argparse`: auto-generated
    usage/help text, built-in `-R/--rotation-step` float parsing, and
    `required=True` for `-j/--job`/`-o/--output` in place of manual
    post-parse checks. Error/usage output now goes to stderr (previously
    mixed into stdout), keeping stdout exclusively the JSON report on
    success. `tests/test_cli.py` updated for the resulting output/exit-code
    changes.
  - Fleshed out `pyfit/__init__.py`: a module docstring, `__version__`
    (read from installed package metadata via `importlib.metadata`, not
    hardcoded — can't drift from `pyproject.toml`), and re-exports of the
    small public surface (`Part`, `Sheet`, `Placement`, `NestResult`,
    `pack`, `run_nest`, `load_part`, `nest_result_report`,
    `write_nest_files`) so `import pyfit` is immediately useful.
  - Added coverage measurement: `pytest-cov` in the `test` extra,
    `[tool.coverage]` config in `pyproject.toml`, and a coverage report in
    CI (`pytest --cov=pyfit --cov-report=term-missing`). No badge (would go
    stale without a live source); `cli.py`'s subprocess-invoked tests are a
    known, documented measurement gap (real coverage, invisible to
    `coverage.py`).
  - Documented `packer.pack`'s worst-case time complexity explicitly, in
    its docstring and in README's "How it works" — ties directly to the
    scrap-reuse performance tradeoff already described in "Known
    limitations".
  - `README.md`: links to the blog post, documents the coverage command,
    and states the algorithm's complexity. `AGENTS.md`: corrects the
    now-stale 2-space-indentation note, documents the docstring convention,
    `disallow_untyped_defs`, `cli.py`'s new `argparse` basis, and
    `__init__.py`'s re-exports.
  - `blog-posts/introducing-pyfit.md`: fixed its heading structure (every
    section was a flat `#`/H1; now a proper `#`/`##` hierarchy). Narrative
    content unchanged.
- [OpenClaw](https://docs.openclaw.ai) skill support: `skills/pyfit/SKILL.md`
  (frontmatter `name`/`description`/`metadata.openclaw.requires.bins:
  ["pyfit"]`, plus a markdown body covering the job-spec format and CLI
  flags) teaches an OpenClaw agent to invoke the `pyfit` CLI directly, no
  MCP setup required — a separate, additive path alongside the existing
  `pyfit-mcp` server. `openclaw.config.snippet.jsonc` is a fragment to
  merge into `~/.openclaw/openclaw.json` (`skills.load.extraDirs` plus a
  `skills.entries.pyfit` enable) so OpenClaw actually discovers it.
  README/AGENTS.md updated to document both files.

## 2026-07-14

### Added

- Cross-sheet scrap reuse: each part instance now tries every already-opened
  sheet, earliest first, before a new one is opened, so leftover space on an
  earlier sheet gets reused instead of every miss opening a fresh sheet.
- An exact, safe area pre-check that skips a sheet outright when there isn't
  enough aggregate remaining area to fit a part, to offset the added search
  cost of scrap reuse.
- `-P`/`--preview`: renders a quick 2D preview PNG of each sheet's layout
  (boundary plus every placed part's outline) alongside the DXF/JSON output.
- Blog post updated to describe scrap reuse and the preview image feature.

## 2026-07-12

### Added

- Initial MVP: a general-purpose 2D irregular-polygon nesting (bin-packing)
  tool. No-fit-polygon (NFP) computation via `pyclipper`'s Minkowski-sum
  technique (with a union-based fix for spurious inner contours), and a
  bottom-left-fill placement heuristic trying a range of rotation angles and
  mirrored orientations per part.
- DXF and inline-polygon part input; DXF and JSON report output per sheet.
- `sheetnest` CLI (`sheetnest -j job.json -o output/nest`) — see the
  2026-07-28 entries above for this project's two subsequent renames; the
  CLI command is `pyfit` as of the second one.
- Test suite covering geometry, NFP, packing, DXF I/O, and CLI integration.
- Blog post introducing the project and its relationship to pyLair (called
  by an earlier name at the time).
