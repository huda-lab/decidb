-- R3 (continuous quadratic knapsack: one budget over REAL decisions, each with its own square).
-- Ship as close to each offer's available quantity as its cap of 5,000 allows, under one budget on what is spent.
-- decision: ship
-- objective: SUM(POWER(ship - ps_availqty, 2))
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, ship
DECIDE ship(REAL)
FROM partsupp
SUCH THAT ship <= 5000 AND SUM(ps_supplycost * ship) <= 100000000000
MINIMIZE SUM(POWER(ship - ps_availqty, 2))
