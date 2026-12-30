"""Self-test on made-up numbers (no chemistry in here)."""
import random
from ligtree import *
assert span([10., 25.], [-5.]) == 30. and span([10., 25.], [3.]) == 25. and span_lb(12., -4.) == 16.
assert cycle_span([(0, 0.), (2, -5.)], [(1, 22.)], 2.) == 29.
assert verdict([20, 23]) == 'pass' and verdict([25, 33]) == 'undecided' and verdict([30, 38]) == 'reject'
t = Tree(SPACE, LEVELS, rng=random.Random(0)); L0 = ('c1', 'a1', 'l1', 's1')
t.tell(L0, 33.); assert t.shortlist(35) == [L0] and t.shortlist(30) == []
n0 = dict(t.n); t.tell(L0, 36., tier=2); assert t.n == n0 and t.shortlist(40) == []
b = t.ask(8); assert len(set(b)) == 8 and L0 not in b
print(b); print("SELFTEST_OK")
