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
# Optional search on top of the bottom-left-fill packer (packer.py), which on
# its own makes one greedy pass: each part takes the best position for itself
# alone and never revisits it. Three tools, each optional:
#
# 1. Pairing (pairing.py): nest pairs of parts, the second copy turned 180
#    degrees (parallelograms made of two triangles, and pairs of other shapes
#    where a pair packs more densely), or strips of several such pairs,
#    instead of the parts themselves.
# 2. Multi-start: run the packer several times with different strategies
#    (pairing and strip rules, placement priority, part order, the first
#    part's starting orientation) and keep the best layout.
#
# Every run uses the packer's precise contact (see packer.py), as plain
# pyFit does, so parts can sit flush against each other even when their
# coordinates are irrational, as triangles' usually are.
# 3. Simulated annealing: starting from the best multi-start layout, make
#    small random changes to the part order and each part's orientation,
#    re-pack, and keep changes that help -- and, early on, some that don't,
#    so the search can climb out of a local optimum.
#
# All three compare layouts with one score (see `layout_score`): fewer sheets
# always wins; then a last sheet that holds less; then a last sheet whose
# parts sit in a smaller rectangle, leaving a bigger offcut.
#
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from typing import Callable

from .geometry import (
    NestResult,
    Part,
    Placement,
    Sheet,
    bounding_box,
    polygon_area,
    transform_polygon,
)
from .packer import Orientation, _candidate_orientations, _pack_sequence
from .pairing import (
    DEFAULT_PAIR_EDGE_RULE,
    DEFAULT_STRIP_RULE,
    PAIR_EDGE_RULES,
    STRIP_RULES,
    Compound,
    pair_parts,
    unpair_placements,
)
from .sheet import inner_fit_bounds, sheet_utilization

# Part orders the multi-start tries, before falling back to seeded random
# shuffles. "area", "longest-side", and "perimeter" put the biggest parts
# first by that measure, breaking ties by the job spec's own part order.
# "mixed" deals the different parts out in proportion to how many of each
# are needed (largest first among parts due at the same point), so every
# sheet gets a mix instead of the first sheets taking only the largest
# parts -- a mix often packs tighter, since small parts fill the gaps big
# ones leave.
ORDERS = ("area", "mixed", "longest-side", "perimeter")

# Simulated-annealing temperatures, in score units (see `layout_score`):
# at the start, a change that worsens the score by 0.05 (say, a twentieth of
# a sheet's area more on the last sheet) is accepted about 37% of the time;
# by the end, almost only improvements are. The temperature falls
# geometrically between the two over the requested iterations.
ANNEAL_START_TEMPERATURE = 0.05
ANNEAL_END_TEMPERATURE = 0.0005

SearchProgress = Callable[[int, int, int, int, "float | None"], None]


@dataclass(frozen=True)
class Strategy:
    """One way of running the packer: which triangle-pairing rule and strip
    rule (both None for no pairing; see `pairing.PAIR_EDGE_RULES` and
    `pairing.STRIP_RULES`), which placement priority (see
    `packer.PRIORITIES`), which part order (see `ORDERS`, or "shuffle-<n>"
    for the n-th seeded shuffle), the starting orientation forced on the
    first part placed (None to let it choose freely, like every other
    part), whether to use the packer's precise contact (see
    `packer.CONTACT_DEPTH_TOLERANCE`), and whether shapes other than
    triangles are paired too (see `pairing.pair_shape`)."""

    pair_rule: str | None
    strip: str | None
    priority: str
    order: str
    start_orientation: Orientation | None = None
    precise_contact: bool = True
    pair_shapes: bool = False

    def describe(self) -> dict:
        """This strategy as a JSON-friendly dict, for the search report."""
        return {
            "pair_triangles": self.pair_rule,
            "pair_other_shapes": self.pair_shapes,
            "strips": self.strip,
            "priority": self.priority,
            "order": self.order,
            "start_orientation": (
                None
                if self.start_orientation is None
                else {
                    "rotation_degrees": self.start_orientation[0],
                    "mirrored": self.start_orientation[1],
                }
            ),
            "precise_contact": self.precise_contact,
        }


# What default pyFit does (`packer.pack`), always the first strategy tried,
# so a search can never return a worse layout than plain pyFit would.
BASELINE = Strategy(None, None, "left", "area")

# What a paired search with no restarts runs: the longest strips that fit,
# placed by the "envelope" priority, once for each pairing rule and each of
# the "area" and "mixed" part orders. Which edge suits a triangle depends on
# its shape (a 3-4-5 right triangle needs "longest", to make rectangles;
# pyLair's frequency-2 dome panels need "shortest", to make the strips a
# person lays out by hand), and which order suits a job depends on its size
# (a whole dome's worth of panels packs onto fewer sheets "mixed"; a sheet's
# worth, largest first). Paired runs are quick, because a strip counts as
# one part.
#
# Each of those runs twice, pairing triangles only and then other shapes
# too (see `pairing.pair_shape`), so pairing other shapes can never make the
# quick search worse; on a job with no other shape worth pairing, the second
# set packs exactly like the first and is dropped (see `_unique`).
DEFAULT_PAIRED = tuple(
    Strategy(rule, DEFAULT_STRIP_RULE, "envelope", order, pair_shapes=shapes)
    for shapes in (False, True)
    for order in ORDERS[:2]
    for rule in PAIR_EDGE_RULES
)


def sheet_envelopes(result: NestResult) -> list[tuple[float, float]]:
    """Each sheet's envelope: the width and height of the rectangle from the
    sheet's origin corner (0, 0) to the furthest x and y any part on it
    reaches. Everything outside the envelope is one unbroken offcut."""
    envelopes = []
    for sheet_index in range(result.sheets_used):
        width = height = 0.0
        for placement in result.placements:
            if placement.sheet_index == sheet_index:
                _, _, maxx, maxy = bounding_box(placement.polygon)
                width, height = max(width, maxx), max(height, maxy)
        envelopes.append((float(width), float(height)))
    return envelopes


def layout_score(result: NestResult, sheet: Sheet) -> float:
    """A layout's score, lower is better: the number of sheets used, plus
    the average of two fractions of the last sheet's area, its utilization
    and its envelope (see `sheet_envelopes`).

    Both fractions lie between 0 and 1, so the number of sheets always
    dominates. Among layouts with the same sheet count, one that leaves
    less on its last sheet scores better (the rest went onto earlier
    sheets, and a later change might empty the last sheet entirely), and
    so does one whose last sheet packs its parts into a smaller rectangle,
    leaving one large usable offcut rather than scattered slivers. For a
    one-sheet job, utilization is fixed, so only compactness counts."""
    last = result.sheets_used - 1
    width, height = sheet_envelopes(result)[last]
    envelope_fraction = (width * height) / (sheet.width * sheet.height)
    return float(result.sheets_used + (result.utilization_by_sheet[last] + envelope_fraction) / 2.0)


def _longest_side(part: Part) -> float:
    """The length of `part`'s longest edge."""
    polygon = part.polygon
    return max(math.dist(polygon[i], polygon[(i + 1) % len(polygon)]) for i in range(len(polygon)))


def _perimeter(part: Part) -> float:
    """`part`'s perimeter."""
    polygon = part.polygon
    return sum(math.dist(polygon[i], polygon[(i + 1) % len(polygon)]) for i in range(len(polygon)))


def _mixed(parts: list[Part]) -> list[Part]:
    """One `Part` per copy needed, dealt out in proportion to quantity: the
    i-th copy of a part needed q times is due at (i + 0.5) / q of the way
    through, and copies go in order of when they're due, larger parts first
    on ties."""
    due = [
        ((i + 0.5) / part.quantity, -polygon_area(part.polygon), index, part)
        for index, part in enumerate(parts)
        for i in range(part.quantity)
    ]
    due.sort(key=lambda item: item[:3])
    return [part for *_, part in due]


def _ordered_instances(parts: list[Part], order: str, seed: int) -> list[Part]:
    """One `Part` per copy needed, in `order` (see `ORDERS`; largest first
    for each, ties kept in job-spec order), or shuffled for
    "shuffle-<n>"."""
    instances: list[Part] = []
    for part in parts:
        instances.extend([part] * part.quantity)
    if order == "area":
        instances.sort(key=lambda p: polygon_area(p.polygon), reverse=True)
    elif order == "mixed":
        instances = _mixed(parts)
    elif order == "longest-side":
        instances.sort(key=_longest_side, reverse=True)
    elif order == "perimeter":
        instances.sort(key=_perimeter, reverse=True)
    elif order.startswith("shuffle-"):
        random.Random(f"{seed}:{order}").shuffle(instances)
    else:
        raise ValueError(f"Unknown part order {order!r}.")
    return instances


def _fitting_orientations(part: Part, sheet: Sheet, rotation_step: float) -> list[Orientation]:
    """`part`'s candidate orientations (every rotation step, and mirror
    images where allowed) in which it fits on an empty sheet at all."""
    return [
        (rotation, mirrored)
        for rotation, mirrored in _candidate_orientations(part, rotation_step)
        if inner_fit_bounds(sheet, transform_polygon(part.polygon, rotation, mirrored, 0.0, 0.0))
        is not None
    ]


def _start_orientations(part: Part, sheet: Sheet, rotation_step: float) -> list[Orientation]:
    """Distinct starting orientations worth forcing on the first part
    placed, squarest-bounding-box first: one per distinct bounding box
    (width, height), since orientations with the same box start the layout
    the same way as far as the sheet's edges are concerned."""
    seen: set[tuple[float, float]] = set()
    ranked = []
    for orientation in _fitting_orientations(part, sheet, rotation_step):
        minx, miny, maxx, maxy = bounding_box(
            transform_polygon(part.polygon, orientation[0], orientation[1], 0.0, 0.0)
        )
        dims = (round(maxx - minx, 6), round(maxy - miny, 6))
        if dims in seen:
            continue
        seen.add(dims)
        ranked.append((dims[0] * dims[1], orientation))
    ranked.sort(key=lambda item: item[0])
    return [orientation for _, orientation in ranked]


def _packing_parts(
    strategy: Strategy, parts: list[Part], sheet: Sheet
) -> tuple[list[Part], dict[str, Compound]]:
    """The parts `strategy` actually packs (pairs and strips in place of
    triangles, if it pairs), and the compounds that map them back."""
    if strategy.pair_rule is None or strategy.strip is None:
        return parts, {}
    return pair_parts(parts, strategy.pair_rule, strategy.strip, sheet, strategy.pair_shapes)


def _signature(strategy: Strategy, parts: list[Part], sheet: Sheet) -> tuple:
    """What `strategy` would actually do, for spotting strategies that
    differ in name only (two strip rules that give the same strips, say)."""
    packing_parts, _ = _packing_parts(strategy, parts, sheet)
    shapes = tuple(
        (p.name, p.quantity, tuple((round(x, 9), round(y, 9)) for x, y in p.polygon))
        for p in packing_parts
    )
    return (
        shapes,
        strategy.priority,
        strategy.order,
        strategy.start_orientation,
        strategy.precise_contact,
    )


def strategies(
    parts: list[Part], sheet: Sheet, rotation_step: float, pair: bool, seed: int
) -> list[Strategy]:
    """The deterministic list of strategies the multi-start draws from, in
    the order it tries them: `BASELINE` first; then, if `pair`, the
    `DEFAULT_PAIRED` runs, followed by every strip rule and pairing rule
    with the "area" and "mixed" part orders and every placement priority;
    then the other part orders; then forced starting orientations. Strategies that would
    pack exactly the same way as an earlier one are dropped. The
    multi-start takes as many as it's asked for from the front of this
    list, then continues with seeded shuffles (see `_shuffle_strategy`)."""
    if pair:
        combos: list[tuple[str | None, str | None]] = [
            (rule, strip)
            for strip in STRIP_RULES
            for rule in (DEFAULT_PAIR_EDGE_RULE,)
            + tuple(r for r in PAIR_EDGE_RULES if r != DEFAULT_PAIR_EDGE_RULE)
        ]
    else:
        combos = [(None, None)]
    priorities = ["envelope", "left", "bottom", "origin"]
    result = [BASELINE]
    if pair:
        # the quick paired search's runs come next, so a multi-start with
        # enough restarts covers everything the quick search would try
        result.extend(DEFAULT_PAIRED)
    for rule, strip in combos:
        for order in ORDERS[:2]:
            for priority in priorities:
                result.append(Strategy(rule, strip, priority, order, pair_shapes=pair))
    for order in ORDERS[2:]:
        for rule, strip in combos:
            for priority in priorities[:3]:
                result.append(Strategy(rule, strip, priority, order, pair_shapes=pair))
    for rule, strip in combos:
        packing_parts, _ = _packing_parts(
            Strategy(rule, strip, "left", "area", pair_shapes=pair), parts, sheet
        )
        first = _ordered_instances(packing_parts, "area", seed)[0]
        for orientation in _start_orientations(first, sheet, rotation_step)[:4]:
            for priority in priorities[:3]:
                result.append(
                    Strategy(rule, strip, priority, "area", orientation, pair_shapes=pair)
                )

    return _unique(result, parts, sheet)


def _unique(plan: list[Strategy], parts: list[Part], sheet: Sheet) -> list[Strategy]:
    """`plan` without strategies that would pack exactly as an earlier one
    does (see `_signature`)."""
    unique: list[Strategy] = []
    seen: set[tuple] = set()
    for strategy in plan:
        signature = _signature(strategy, parts, sheet)
        if signature not in seen:
            seen.add(signature)
            unique.append(strategy)
    return unique


def _shuffle_strategy(index: int, pair: bool) -> Strategy:
    """The `index`-th strategy after the deterministic list runs out: a
    seeded random part order, cycling through strip and pairing rules and
    the bounding-box priorities."""
    combos: list[tuple[str | None, str | None]] = (
        [(rule, strip) for strip in STRIP_RULES for rule in PAIR_EDGE_RULES]
        if pair
        else [(None, None)]
    )
    priorities = ["envelope", "left", "bottom"]
    rule, strip = combos[index % len(combos)]
    return Strategy(
        rule,
        strip,
        priorities[(index // len(combos)) % len(priorities)],
        f"shuffle-{index}",
        pair_shapes=pair,
    )


@dataclass
class _Run:
    """One packer run in the search: the strategy behind it, the parts it
    packed (pair parts included), the instance order and per-instance
    orientations it used, its raw packer result, and its score."""

    strategy: Strategy
    instances: list[Part]
    orientations: list[Orientation]
    result: NestResult
    pairs: dict[str, Compound]
    score: float


class _Budget:
    """Counts evaluations against the plan, watches the time limit, and
    reports progress."""

    def __init__(
        self,
        planned: int,
        time_limit_seconds: float | None,
        on_progress: SearchProgress | None,
    ) -> None:
        self.planned = planned
        self.done = 0
        self.best: float | None = None
        self.deadline = (
            None if time_limit_seconds is None else time.monotonic() + time_limit_seconds
        )
        self.on_progress = on_progress
        self.stopped_early = False

    def exhausted(self) -> bool:
        """Whether the time limit has passed (checked before each run, so
        a run already under way always finishes)."""
        if self.deadline is not None and time.monotonic() >= self.deadline:
            self.stopped_early = True
            return True
        return False

    def heartbeat(self) -> Callable[[int, int, int], None] | None:
        """A `packer` on_progress callback for the current run, forwarding
        (run index, runs planned, parts placed, parts in this run, best
        score so far) to the search's own callback."""
        if self.on_progress is None:
            return None
        callback = self.on_progress

        def beat(placed: int, total: int, _sheet_index: int) -> None:
            callback(self.done, self.planned, placed, total, self.best)

        return beat

    def record(self, score: float) -> None:
        """Count a finished run and its score."""
        self.done += 1
        if self.best is None or score < self.best:
            self.best = score


def _run(
    strategy: Strategy,
    parts: list[Part],
    sheet: Sheet,
    rotation_step: float,
    seed: int,
    budget: _Budget,
) -> _Run:
    """Pack `parts` with `strategy`, every part free to try every
    orientation (except a forced starting orientation, if any)."""
    packing_parts, pairs = _packing_parts(strategy, parts, sheet)
    instances = _ordered_instances(packing_parts, strategy.order, seed)
    orientations = [list(_candidate_orientations(p, rotation_step)) for p in instances]
    if strategy.start_orientation is not None and instances:
        orientations[0] = [strategy.start_orientation]
    result = _pack_sequence(
        instances,
        orientations,
        sheet,
        strategy.priority,
        budget.heartbeat(),
        precise_contact=strategy.precise_contact,
    )
    chosen = [(p.rotation_degrees, p.mirrored) for p in result.placements]
    score = layout_score(result, sheet)
    budget.record(score)
    return _Run(strategy, instances, chosen, result, pairs, score)


def _anneal(
    start: _Run,
    sheet: Sheet,
    rotation_step: float,
    iterations: int,
    seed: int,
    budget: _Budget,
) -> tuple[_Run, int]:
    """Simulated annealing from `start`, as (best run found, changes
    accepted). Each step re-packs every part with one fixed orientation
    each (so a re-pack is much cheaper than a multi-start run, which tries
    every orientation for every part) after one random change: swap two
    parts in the order, move one part to another place in the order, or
    give one part a different orientation. Re-packing `start`'s own order
    and orientations reproduces `start`'s layout exactly, so the search
    begins where the multi-start left off."""
    rng = random.Random(f"{seed}:anneal")
    n = len(start.instances)
    allowed = {}
    for part in start.instances:
        if id(part) not in allowed:
            allowed[id(part)] = _fitting_orientations(part, sheet, rotation_step)

    order = list(range(n))
    orientation = list(start.orientations)
    current_score = start.score
    best = start
    accepted = 0
    cooling = (ANNEAL_END_TEMPERATURE / ANNEAL_START_TEMPERATURE) ** (1.0 / max(1, iterations - 1))
    temperature = ANNEAL_START_TEMPERATURE

    for _ in range(iterations):
        if budget.exhausted():
            break
        new_order, new_orientation = list(order), list(orientation)
        move = rng.random()
        if n >= 2 and move < 0.4:
            i, j = rng.sample(range(n), 2)
            new_order[i], new_order[j] = new_order[j], new_order[i]
        elif n >= 2 and move < 0.6:
            i, j = rng.sample(range(n), 2)
            new_order.insert(j, new_order.pop(i))
        else:
            k = rng.randrange(n)
            choices = allowed[id(start.instances[k])]
            if len(choices) > 1:
                new_orientation[k] = rng.choice([o for o in choices if o != orientation[k]])

        instances = [start.instances[k] for k in new_order]
        result = _pack_sequence(
            instances,
            [[new_orientation[k]] for k in new_order],
            sheet,
            start.strategy.priority,
            budget.heartbeat(),
            precise_contact=start.strategy.precise_contact,
        )
        score = layout_score(result, sheet)
        budget.record(score)

        delta = score - current_score
        if delta <= 0 or rng.random() < math.exp(-delta / temperature):
            order, orientation, current_score = new_order, new_orientation, score
            accepted += 1
            if score < best.score - 1e-12:
                best = _Run(
                    start.strategy,
                    instances,
                    [new_orientation[k] for k in new_order],
                    result,
                    start.pairs,
                    score,
                )
        temperature *= cooling
    return best, accepted


def _final_result(run: _Run, sheet: Sheet) -> NestResult:
    """`run`'s layout with pair parts split back into their triangles, and
    utilization recomputed from the triangles themselves."""
    placements: list[Placement] = unpair_placements(run.result.placements, run.pairs)
    utilization = [
        sheet_utilization(sheet, [p for p in placements if p.sheet_index == i])
        for i in range(run.result.sheets_used)
    ]
    return NestResult(
        sheets_used=run.result.sheets_used,
        placements=placements,
        utilization_by_sheet=utilization,
    )


def search(
    parts: list[Part],
    sheet: Sheet,
    rotation_step_degrees: float = 15.0,
    pair: bool = False,
    restarts: int = 0,
    anneal_iterations: int = 0,
    seed: int = 0,
    time_limit_seconds: float | None = None,
    on_progress: SearchProgress | None = None,
) -> NestResult:
    """Pack `parts` onto `sheet`-sized sheets with the optional search
    described in this module's header, returning the best layout found
    (by `layout_score`), with its `search` field filled in.

    - `pair`: try pairing and strips (see `pairing.py`): triangles, and
      other shapes where a pair packs more densely. With `restarts` 0,
      the runs made are `DEFAULT_PAIRED`, two per pairing rule that gives
      different pairs, with and without other shapes paired (so up to
      twelve, all quick, and no plain run); with more, pairing and strip
      rules vary along with everything else.
    - `restarts`: extra multi-start runs beyond the first, which is plain
      pyFit (`BASELINE`), so the result is never worse than plain pyFit.
    - `anneal_iterations`: simulated-annealing steps after the
      multi-start, each one re-pack.
    - `seed`: makes shuffles and annealing reproducible: the same inputs
      and seed give the same layout, unless `time_limit_seconds` cuts
      the search short at a different point.
    - `time_limit_seconds`: stop starting new runs after this long (the
      run under way finishes). At least one run is always made.
    - `on_progress(run, runs_planned, placed, parts_in_run, best_score)`:
      a heartbeat, forwarded from the packer during every run.

    Costs one full packer run per restart (every part, every orientation)
    plus one cheaper fixed-orientation run per annealing step."""
    if restarts < 0 or anneal_iterations < 0:
        raise ValueError("restarts and anneal_iterations must be zero or more.")
    if time_limit_seconds is not None and time_limit_seconds <= 0:
        raise ValueError("time_limit_seconds must be greater than zero.")

    if pair and restarts == 0:
        plan = _unique(list(DEFAULT_PAIRED), parts, sheet)
        first_runs = len(plan)
    else:
        plan = strategies(parts, sheet, rotation_step_degrees, pair, seed)
        first_runs = 1 + restarts
    runs_planned = first_runs + anneal_iterations
    budget = _Budget(runs_planned, time_limit_seconds, on_progress)

    best: _Run | None = None
    baseline_score: float | None = None
    for index in range(first_runs):
        if best is not None and budget.exhausted():
            break
        strategy = plan[index] if index < len(plan) else _shuffle_strategy(index - len(plan), pair)
        run = _run(strategy, parts, sheet, rotation_step_degrees, seed, budget)
        if baseline_score is None:
            baseline_score = run.score
        if best is None or run.score < best.score - 1e-12:
            best = run
    assert best is not None and baseline_score is not None
    multi_start_score = best.score

    accepted = 0
    if anneal_iterations:
        annealed, accepted = _anneal(
            best, sheet, rotation_step_degrees, anneal_iterations, seed, budget
        )
        improved = bool(annealed.score < best.score - 1e-12)
        best = annealed
    else:
        improved = False

    result = _final_result(best, sheet)
    result.search = {
        "score": best.score,
        "first_run_score": baseline_score,
        "multi_start_score": multi_start_score,
        "runs": budget.done,
        "annealing_steps_accepted": accepted,
        "annealing_improved": improved,
        "stopped_early": budget.stopped_early,
        "strategy": best.strategy.describe(),
        "envelope_by_sheet": [list(e) for e in sheet_envelopes(result)],
    }
    return result
