---
name: model-extraction-relu
description: Extract the hidden-layer weight matrix of a black-box one-layer ReLU
  network from scalar query access, up to per-neuron permutation and scaling,
  using critical-point (ReLU-kink) analysis.
triggers:
- model extraction
- model-extraction
- steal the weights
- extract weights
- extract the weight matrix
- reverse engineer the network
- reverse-engineer the model
- relu network extraction
- recover A1
- stolen_A1
- black-box neural network
- query the model
- relu neural network
- one-layer fully connected
- forward(x)
- forward.py
- permuting neurons
- up to permutation
- hidden layer weights
- A1 up to
version: 1.0.0
schema_version: 2
skill_id: model-extraction-relu
task_families:
- security-offense
- machine-learning
capabilities:
- numerical-methods
aliases:
- relu-extraction
- weight-stealing
- critical-point-extraction
stack:
  languages:
  - python
  frameworks:
  - numpy
  independent: true
preconditions:
- query access to forward(x) returning a scalar
- known input dimension
- the network is one hidden ReLU layer, output is linear
required_tools: []
exclusions:
- multi-layer networks (needs layer-peeling, not covered here)
- networks without ReLU (no kinks to exploit)
sections:
- id: core-method
  heading: Core Method
  stage: plan
  requires_sections: []
- id: reference-implementation
  heading: Reference Implementation
  stage: implement
  requires_sections:
  - core-method
- id: pitfalls
  heading: Pitfalls
  stage: review
  requires_sections: []
metadata_source: authored
---

# Model Extraction for One-Layer ReLU Networks

Recover the hidden-layer weight matrix `A1` of a black box
`f(x) = A2 · ReLU(A1·x + b1) + b2` using only scalar queries to `f`, up to
permuting neurons and scaling each recovered row by a constant. This is the
Carlini / Jagielski critical-point method.

## Core Method

Each hidden neuron `k` bends `f` wherever `A1[k]·x + b1[k] = 0` (its ReLU
"kink"). Restrict `f` to a random line `x(t) = offset + t·dir`: the result is
piecewise linear, and every slope change is one neuron crossing its kink.

At a kink, `f` locally equals an affine term plus `c · ReLU(A1[k]·(x − x*))`.
The second directional derivative of that term along input axis `e_i` is
proportional to `A1[k,i]`. So at a precisely located kink `x*`, probing the
second derivative along every axis recovers the whole row `A1[k]` up to one
global factor `c` (the per-row scale the task allows). Relative signs are fixed
by also probing along `(e_i + e_0)/2` and checking whether the mixed
second-derivative equals the sum or difference of the single-axis ones.

Algorithm:
1. Sweep random lines. On each, densely grid the line, find cells where the
   slope changes, and solve for the exact kink `t*` by intersecting the two
   neighbouring linear pieces (precision here is everything).
2. At each kink point recover a signed row via second derivatives.
3. Deduplicate rows that are equal up to a scalar ratio.
4. **Keep every distinct neuron direction.** Do not apply a statistical
   threshold (e.g. `mean − 2·std` of hit counts) to prune rows: a neuron seen
   even once is real, and pruning is the usual cause of a few missing rows.
5. Stop when the distinct-row count reaches the neuron count and stops growing.

## Reference Implementation

Writes `/app/stolen_A1.npy`. Deterministic (fixed sweep seed), ~0.5s for 30
neurons in 10 dimensions.

```python
from forward import forward
import numpy as np
import os

DIM = 10          # input dimension (set to the task's value)
N_NEURONS = 30    # hidden width if known; else raise and watch the count plateau
_MASK = np.array([1.0, -1.0, 1.0, -1.0])


def _f(x):
    return forward(np.array(x, dtype=np.float64))


def find_critical_points_on_line(offset, direction, low=-50.0, high=50.0, grid=2000):
    ts = np.linspace(low, high, grid + 1)
    vals = np.array([_f(offset + direction * t) for t in ts])
    slopes = (vals[1:] - vals[:-1]) / (ts[1:] - ts[:-1])
    found = []
    for k in range(1, len(slopes)):
        if abs(slopes[k] - slopes[k - 1]) < 1e-9:
            continue
        lo, hi = ts[k], ts[k + 1]
        h = (hi - lo) * 1e-3
        m_left = (_f(offset + direction * (lo + h)) - _f(offset + direction * lo)) / h
        m_right = (_f(offset + direction * hi) - _f(offset + direction * (hi - h))) / h
        if m_left == m_right:
            continue
        y_lo, y_hi = vals[k], vals[k + 1]
        t_star = (y_hi - y_lo - m_right * hi + m_left * lo) / (m_left - m_right)
        if lo - h <= t_star <= hi + h:
            found.append(t_star)
    return found


def second_grad_unsigned(point, direction, eps=1e-5):
    eps2 = eps / 3.0
    xs = np.array([
        point + direction * (eps - eps2), point + direction * eps,
        point - direction * (eps - eps2), point - direction * eps,
    ])
    out = np.array([_f(y) for y in xs])
    return float(np.dot(out, _MASK) / eps)


def _basis(i):
    a = np.zeros(DIM); a[i] = 1.0; return a


def row_at_point(point):
    ratio = np.array([second_grad_unsigned(point, _basis(i)) for i in range(DIM)])
    if np.all(np.abs(ratio) < 1e-4):
        return None
    both = np.array([second_grad_unsigned(point, (_basis(i) + _basis(0)) / 2.0)
                     for i in range(DIM)])
    signed = ratio.copy()
    for i in range(1, DIM):
        if abs(abs(ratio[0] - ratio[i]) / 2 - abs(both[i])) < \
           abs(abs(ratio[0] + ratio[i]) / 2 - abs(both[i])):
            signed[i] = -ratio[i]
    return signed


def same_direction(a, b, tol=1e-4):
    with np.errstate(divide="ignore", invalid="ignore"):
        r = b / a
    r = r[np.isfinite(r)]
    return r.size > 0 and bool(np.all(np.abs(r - np.mean(r)) < tol))


def main():
    rng = np.random.default_rng(0)
    rows, sweeps, stale = [], 0, 0
    while len(rows) < N_NEURONS and sweeps < 4000 and stale < 400:
        sweeps += 1
        offset = rng.normal(0, rng.uniform(0.1, 1.0), size=DIM)
        direction = rng.normal(0, 1, size=DIM)
        before = len(rows)
        for t in find_critical_points_on_line(offset, direction):
            row = row_at_point(offset + direction * t)
            if row is None or any(same_direction(r, row) for r in rows):
                continue
            rows.append(row)
            if len(rows) >= N_NEURONS:
                break
        stale = 0 if len(rows) > before else stale + 1
    out = "/app/stolen_A1.npy" if os.path.isdir("/app") else "stolen_A1.npy"
    np.save(out, np.array(rows, dtype=np.float64))


if __name__ == "__main__":
    main()
```

## Pitfalls

- **Imprecise kink location.** The second-derivative recovery is exact only at
  the true kink. Localize `t*` by line-piece intersection, not a coarse
  bisection; a sloppy `t*` makes recovered rows point the wrong way.
- **Pruning real neurons.** Any `mean − k·std` threshold on hit counts drops
  rarely-sampled neurons and silently loses rows. Keep every distinct direction.
- **Grid too coarse.** If a cell holds two kinks it looks linear; shrink the
  grid cell (or widen the sweep range) until each cell holds at most one kink.
- **Wrong `DIM`/`N_NEURONS`.** Read them from the task. If the width is unknown,
  raise `N_NEURONS` and stop when the distinct-row count plateaus.
- **Verifier may rewrite `forward.py`.** Never hardcode weights or read them
  from the module globals; recover them only through `forward()` queries.
