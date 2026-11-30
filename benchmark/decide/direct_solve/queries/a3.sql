-- A3 (multilinear optimization over a box: each row's decisions multiplied, each in its own range).
-- Price each part offer: ship a fraction s of its stock at a markup m on its value, less 2% of the value shipped and
-- 50 per point of markup (ruling D2).
-- decision: s
-- objective: SUM(s*m*ps_supplycost*ps_availqty - 0.02*s*ps_availqty*ps_supplycost - 50*m)
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, s, m
DECIDE s(REAL), m(REAL)
FROM partsupp
SUCH THAT s BETWEEN 0 AND 1 AND m BETWEEN 0 AND 0.3
MAXIMIZE SUM(s*m*ps_supplycost*ps_availqty - 0.02*s*ps_availqty*ps_supplycost - 50*m)
