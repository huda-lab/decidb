-- S4 (bottleneck knapsack: exactly k rows under a budget, the best of them as large as possible), one count and one
-- budget per group.
-- Each supplier picks 2 of its 80 part offers with supply costs totalling at most 700. The offer with a supplier's
-- largest available quantity does not fit beside its cheapest offer for about a third of the suppliers, so the budget
-- decides their pick. The 2 cheapest of 80 offers cost 700 or more with odds below 1e-13 per supplier, so every
-- supplier is feasible at the sizes checked.
-- decision: p
-- objective: MAX(ps_availqty * p)
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, p
DECIDE p(BOOL)
FROM partsupp
SUCH THAT SUM(p) by (ps_suppkey) = 2 AND SUM(ps_supplycost * p) by (ps_suppkey) <= 700
MAXIMIZE MAX(ps_availqty * p)
