-- R2 (discrete separable convex resource allocation: one budget per group over INT decisions, each with its own
-- square). The same problem with a budget for each supplier, over its 80 offers.
-- decision: crates
-- objective: SUM(POWER(10 * crates - ps_availqty, 2))
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, crates
DECIDE crates(INT)
FROM partsupp
SUCH THAT crates <= 500 AND SUM(crates) by (ps_suppkey) <= 15000
MINIMIZE SUM(POWER(10 * crates - ps_availqty, 2))
