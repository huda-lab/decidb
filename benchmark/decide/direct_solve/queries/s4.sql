-- S4 (bottleneck knapsack: exactly k rows under a budget, the best of them as large as possible), one count and one
-- budget over every row.
-- Pick 5 part offers whose supply costs total at most 1,000, so that the largest available quantity among them is as
-- large as possible. The 4 cheapest offers cost about 4 in total, so nearly every offer can be the fifth.
-- decision: p
-- objective: MAX(ps_availqty * p)
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, p
DECIDE p(BOOL)
FROM partsupp
SUCH THAT SUM(p) = 5 AND SUM(ps_supplycost * p) <= 1000
MAXIMIZE MAX(ps_availqty * p)
