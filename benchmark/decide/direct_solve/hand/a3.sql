-- Hand-written comparator for a3: each row takes the corner of its box [0, 1] x [0, 0.3] with the best objective, the
-- first in the order (s, m) = (0, 0), (1, 0), (0, 0.3), (1, 0.3) on a tie, as the rule numbers them. The corner values
-- are written as the minimization the rule compares. The verdict comes first (a corner value that is not finite raises
-- "too large for a DOUBLE"), and no row is released before every row has passed it, so the table is read twice: once
-- to check, once to stream. On this data every coefficient is of an exact type and every box is constant and
-- nonempty, so the rule's checks on raw values and its infeasible check have nothing to raise.
WITH v AS (
    SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, v0, v1, v2, v3, least(v0, v1, v2, v3) AS lo
    FROM (
        SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, 0.0 AS v0, b AS v1, 15.0 AS v2,
               -k * 0.3 + b + 15.0 AS v3
        FROM (
            SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost,
                   (ps_supplycost * ps_availqty)::DOUBLE AS k, (0.02 * ps_availqty * ps_supplycost)::DOUBLE AS b
            FROM partsupp
        )
    )
), verdict AS MATERIALIZED (
    SELECT bool_and(CASE WHEN isfinite(v1) AND isfinite(v3) THEN true
                         ELSE error('computes a number too large for a DOUBLE')::BOOLEAN END) AS ok
    FROM v
)
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost,
       (CASE WHEN v0 = lo THEN 0.0 WHEN v1 = lo THEN 1.0 WHEN v2 = lo THEN 0.0 ELSE 1.0 END)::DOUBLE AS s,
       (CASE WHEN v0 = lo THEN 0.0 WHEN v1 = lo THEN 0.0 ELSE 0.3 END)::DOUBLE AS m
FROM v, verdict
WHERE verdict.ok
