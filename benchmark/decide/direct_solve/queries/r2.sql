-- R2 (discrete separable convex resource allocation: one budget over INT decisions, each with its own square).
-- Ship whole crates of 10 units, as close to each offer's available quantity as its cap of 500 crates allows, under
-- one budget on the crates shipped.
-- decision: crates
-- objective: SUM(POWER(10 * crates - ps_availqty, 2))
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, crates
DECIDE crates(INT)
FROM partsupp
SUCH THAT crates <= 500 AND SUM(crates) <= 15000000
MINIMIZE SUM(POWER(10 * crates - ps_availqty, 2))
