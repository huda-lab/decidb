-- R3 (continuous quadratic knapsack: one budget per group over REAL decisions, each with its own square).
-- The same problem with a budget for each supplier, over its 80 offers.
-- decision: ship
-- objective: SUM(POWER(ship - ps_availqty, 2))
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, ship
DECIDE ship(REAL)
FROM partsupp
SUCH THAT ship <= 5000 AND SUM(ps_supplycost * ship) by (ps_suppkey) <= 100000000
MINIMIZE SUM(POWER(ship - ps_availqty, 2))
