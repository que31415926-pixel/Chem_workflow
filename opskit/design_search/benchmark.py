"""Does the tree search beat random picking at a budget of 8-32 evaluations? Synthetic landscapes only.
Landscape: additive effect per level (large at the top level, small at the bottom) + a pair term; the trap depth is coupled to the barrier."""
import random, numpy as np
from ligtree import *
def world(seed, sd=(5, 3, 1.5, 1), rho=0.8):
    g = np.random.default_rng(seed)
    e1 = [{o: g.normal(0, s) for o in SPACE[l]} for l, s in zip(LEVELS, sd)]
    e2 = [{o: g.normal(0, s * 0.6) for o in SPACE[l]} for l, s in zip(LEVELS, sd)]
    pair = {(a, b): g.normal(0, 2) for a in SPACE[LEVELS[0]] for b in SPACE[LEVELS[1]]}; f = {}
    for L in all_leaves(SPACE, LEVELS):
        x = sum(e[o] for e, o in zip(e1, L)) + pair[L[:2]]; y = sum(e[o] for e, o in zip(e2, L))
        f[L] = span([26 + x + y], [4 + rho * x + g.normal(0, 1)])
    return f
def flat(seed):
    g = np.random.default_rng(seed); return {l: 26 + g.normal(0, 5) for l in all_leaves(SPACE, LEVELS)}
def run(f, method, budget, batch, c, seed):
    r = random.Random(seed); L = all_leaves(SPACE, LEVELS)
    if method == 'random': return min(f[l] for l in r.sample(L, budget))
    if method == 'one branch':
        ce = r.choice(SPACE[LEVELS[0]]); return min(f[l] for l in r.sample([l for l in L if l[0] == ce], budget))
    t = Tree(SPACE, LEVELS, c=c, rng=r)
    while len(t.done) < budget:
        for l in t.ask(min(batch, budget - len(t.done))): t.tell(l, f[l])
    return min(t.done.values())
if __name__ == '__main__':
    M = 400; tune = [world(s) for s in range(M)]; test = [world(10000 + s) for s in range(M)]
    reg = {c: float(np.mean([run(f, 'tree', 24, 8, c, i) - min(f.values()) for i, f in enumerate(tune)])) for c in (.05, .1, .2, .3, .5, 1)}
    c = min(reg, key=reg.get); print('exploration constant chosen on the tuning set:', c)
    for B in (8, 16, 24, 32):
        for m in ('one branch', 'random', 'tree'):
            d = np.array([run(f, m, B, 8, c, i) - min(f.values()) for i, f in enumerate(test)])
            print(B, m, 'mean regret %.2f +- %.2f' % (d.mean(), d.std() / M ** .5), 'within 1: %.0f%%' % (100 * np.mean(d < 1)))
    F = [flat(s) for s in range(M)]
    print('no-structure control, 24:', {m: round(float(np.mean([run(f, m, 24, 8, c, i) - min(f.values()) for i, f in enumerate(F)])), 2) for m in ('random', 'tree')})
