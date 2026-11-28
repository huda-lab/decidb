-- Hand-written comparator for r3_groups: r3 with one budget for each supplier, one running sum per supplier, and the
-- price joined back to the rows by the key. Every obligation of r3 holds per group.
WITH r AS (
    SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, ps_availqty::DOUBLE AS q, ps_supplycost::DOUBLE AS a
    FROM partsupp
), b AS (
    SELECT ps_suppkey, sum(5000.0 * a) AS b0, sum(a * least(q, 5000.0)) AS s0,
           bool_and(CASE WHEN isfinite(q) AND isfinite(a / 2.0) THEN true
                         ELSE error('computes a number too large for a DOUBLE')::BOOLEAN END) AS ok,
           bool_or(abs(a / 2.0) < 2.2250738585072014e-308 AND a <> 0.0) AS below
    FROM r
    GROUP BY ps_suppkey
), e AS (
    SELECT ps_suppkey, price, sum(dslope) OVER w AS slope, sum(doff) OVER w AS off
    FROM (SELECT ps_suppkey, (q - 5000.0) * 2.0 / a AS price, -a * a / 2.0 AS dslope, a * (q - 5000.0) AS doff FROM r
          UNION ALL
          SELECT ps_suppkey, q * 2.0 / a, a * a / 2.0, -a * q FROM r)
    WINDOW w AS (PARTITION BY ps_suppkey ORDER BY price RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
), p AS (
    SELECT ps_suppkey, any_value(ok) AS ok, any_value(below) AS below,
           CASE WHEN any_value(s0) <= 100000000.0 THEN 0.0
                ELSE (100000000.0 - any_value(b0) - arg_max(off, price) FILTER (WHERE meets))
                     / arg_max(slope, price) FILTER (WHERE meets) END AS price
    FROM (SELECT ps_suppkey, b.ok, b.below, b.s0, b.b0, e.off, e.slope, e.price,
                 b.b0 + e.off + e.slope * e.price >= 100000000.0 AS meets
          FROM e JOIN b USING (ps_suppkey))
    GROUP BY ps_suppkey
)
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost,
       least(greatest(q - p.price * a / 2.0, 0.0), 5000.0) + 0.0 AS ship
FROM r JOIN p USING (ps_suppkey)
WHERE p.ok AND CASE WHEN p.below THEN __internal_decide_warn_numbers() ELSE true END
