-- Hand-written comparator for r2_groups: r2 with one budget for each supplier, one running sum and one rank per
-- supplier, and the price and target joined back to the rows by the key. Every obligation of r2 holds per group.
WITH r AS (
    SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, ps_availqty / 10.0 AS t
    FROM partsupp
), b AS (
    SELECT ps_suppkey, sum(500.0) AS b0, sum(least(greatest(ceil(t - 0.5), 0.0), 500.0)) AS s0,
           bool_and(CASE WHEN isfinite(t) THEN true
                         ELSE error('computes a number too large for a DOUBLE')::BOOLEAN END) AS ok
    FROM r
    GROUP BY ps_suppkey
), e AS (
    SELECT ps_suppkey, price, sum(dslope) OVER w AS slope, sum(doff) OVER w AS off
    FROM (SELECT ps_suppkey, t - 500.0 AS price, -1.0 AS dslope, t - 500.0 AS doff FROM r
          UNION ALL
          SELECT ps_suppkey, t, 1.0, -t FROM r)
    WINDOW w AS (PARTITION BY ps_suppkey ORDER BY price RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
), p AS (
    SELECT ps_suppkey, any_value(ok) AS ok, least(any_value(s0), 15000.0) AS target,
           CASE WHEN any_value(s0) <= 15000.0 THEN 0.0
                ELSE (15000.0 - any_value(b0) - arg_max(off, price) FILTER (WHERE meets))
                     / arg_max(slope, price) FILTER (WHERE meets) END AS price
    FROM (SELECT ps_suppkey, b.ok, b.s0, b.b0, e.off, e.slope, e.price,
                 b.b0 + e.off + e.slope * e.price >= 15000.0 AS meets
          FROM e JOIN b USING (ps_suppkey))
    GROUP BY ps_suppkey
), f AS (
    SELECT r.*, p.ok, p.target, floor(least(greatest(t - p.price, 0.0), 500.0)) AS fl
    FROM r JOIN p USING (ps_suppkey)
), o AS (
    SELECT *, row_number() OVER (PARTITION BY ps_suppkey ORDER BY CASE WHEN fl < 500.0 THEN fl - t END NULLS LAST) AS rank,
           sum(fl) OVER (PARTITION BY ps_suppkey) AS floors
    FROM f
)
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost,
       CASE WHEN abs(round(fl)) <= 9007199254740992 THEN (fl + CASE WHEN rank <= target - floors THEN 1 ELSE 0 END)::BIGINT
            ELSE error('a whole-number answer past 2^53')::BIGINT END AS crates
FROM o
WHERE ok
