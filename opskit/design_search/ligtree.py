"""Tree search over a small catalyst-design tree when each evaluation is an expensive calculation
(tens of candidates in total). Generic version: bring your own design space and numbers."""
import math, itertools, random

def cycle_span(rest, high, dG_rxn):
    """Energetic span with the order of states kept.
    rest: [(position, G)] resting states / traps;  high: [(position, G)] transition states or, for a lower bound,
    intermediates;  dG_rxn: free energy of one turnover.  A high point that comes BEFORE the resting state is met
    again one turn later, so dG_rxn is added.  Checked against an unrolled cycle (5000 random cases)."""
    return max(gt - gi + (dG_rxn if pt < pi else 0.0) for pt, gt in high for pi, gi in rest)

def turnovers(span_kcal, hours=24., T=323.15):
    return 1.380649e-23 * T / 6.62607015e-34 * math.exp(-span_kcal / 1.987204e-3 / T) * 3600 * hours

def verdict(spans, passline=24., rejectline=28.):
    """spans: one value per trusted functional. Reject only if even the best one is above rejectline."""
    if min(spans) > rejectline: return 'reject'
    if max(spans) <= passline: return 'pass'
    return 'undecided'

def span(heights, wells=()):
    """Energy span estimate = highest on-cycle point - lowest resting point (0 = bare catalyst).
    heights: every on-cycle intermediate / transition state computed so far.
    wells:   off-cycle or resting adducts (negative = trap).
    With intermediates only this is a LOWER bound (tier 1: may reject, never accept);
    once the transition states are in, it is the tier-2 estimate used for ranking."""
    return max(heights) - min(0.0, min(wells, default=0.0))

def span_lb(P, W):            # v1 name, kept for old scripts
    return span([P], [W])

def reward(s, good=20., bad=45.):
    return max(0., min(1., (bad - s) / (bad - good)))

def all_leaves(space, levels):
    return list(itertools.product(*[space[l] for l in levels]))

class Tree:
    """UCT over a small design tree, batch selection with virtual visits.
    Scores come only from computed numbers. Feasibility (synthesis, cost, precedent)
    is applied BEFORE the search through `allowed`; it is never mixed into the score."""
    def __init__(s, space, levels, c=0.2, allowed=None, rng=None):
        s.c, s.space, s.levels, s.rng = c, space, levels, rng or random.Random(0)
        s.n, s.w, s.done, s.tier = {}, {}, {}, {}
        s.open = set(allowed if allowed is not None else all_leaves(space, levels))
    def _add(s, leaf, r, k=1):
        for d in range(len(leaf) + 1):
            p = leaf[:d]; s.n[p] = s.n.get(p, 0) + k; s.w[p] = s.w.get(p, 0.) + r * k
    def tell(s, leaf, value, tier=1):
        """Report a span. A tier-2 value replaces the tier-1 bound of the same leaf."""
        if leaf in s.done: s._add(leaf, reward(s.done[leaf]), -1)
        s.done[leaf] = value; s.tier[leaf] = tier; s.open.discard(leaf); s._add(leaf, reward(value))
    def shortlist(s, cut):
        """Leaves whose tier-1 lower bound passes `cut` and still need the expensive tier-2 run."""
        return sorted((l for l in s.done if s.tier[l] == 1 and s.done[l] <= cut), key=s.done.get)
    def _pick(s, taken):
        avail = s.open - taken
        if not avail: return None
        p = ()
        while len(p) < len(s.levels):
            kids = sorted({l[:len(p) + 1] for l in avail if l[:len(p)] == p})
            N = s.n.get(p, 0); q0 = s.w[p] / N if N else .5
            def u(k):
                m = s.n.get(k, 0); q = s.w[k] / m if m else q0
                return q + s.c * math.sqrt(math.log(N + 2) / (m + 1)) + 1e-6 * s.rng.random()
            p = max(kids, key=u)
        return p
    def ask(s, k):
        out, sv = [], (dict(s.n), dict(s.w))
        for _ in range(k):
            l = s._pick(set(out))
            if l is None: break
            out.append(l); N = s.n.get(l[:1], 0)
            s._add(l, s.w[l[:1]] / N if N else .5)   # virtual visit spreads a batch over branches
        s.n, s.w = sv
        return out

# Example design space: replace with your own levels and options.
LEVELS = ['center', 'arm', 'linker', 'substituent']
SPACE = {'center': ['c1', 'c2', 'c3', 'c4', 'c5'],
         'arm': ['a1', 'a2', 'a3', 'a4'],
         'linker': ['l1', 'l2'],
         'substituent': ['s1', 's2', 's3', 's4']}
