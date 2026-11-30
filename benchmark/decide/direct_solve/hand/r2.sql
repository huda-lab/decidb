-- Hand-written comparator for r2: each offer's continuous answer is clamp(t - p, 0, 500) at the budget's price p, in
-- crates, with t = ps_availqty / 10 its own best amount. The spend S(p) = b0 + off + slope*p is affine between two
-- events per offer: the price at which it leaves its cap and the price at which it reaches 0. One running sum over the
-- events in order of price (RANGE, so offers at one price see each other's changes) gives S at each event; the last
-- event whose spend meets the target T holds the piece the price is on. T is the budget when the offers' whole minima
-- (round half up, clamped) spend more, and their spend otherwise, at price 0. Each offer then takes the floor of its
-- answer, and the T less the floors' sum offers whose next crate costs least take one more. Each row's value check
-- and the whole-number range check run as the rule's do, and gate the result. Every end is finite, so every event is a
-- number. Every box starts at 0 and the limit is positive, so the infeasible check is folded; one curvature of 100 on
-- every row keeps each quotient in the normal range, so the number-range warning is folded too.
WITH r AS (
    SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, ps_availqty / 10.0 AS t
    FROM partsupp
), b AS (
    SELECT sum(500.0) AS b0, sum(least(greatest(ceil(t - 0.5), 0.0), 500.0)) AS s0,
           bool_and(CASE WHEN isfinite(t) THEN true
                         ELSE error('computes a number too large for a DOUBLE')::BOOLEAN END) AS ok
    FROM r
), e AS (
    SELECT price, sum(dslope) OVER w AS slope, sum(doff) OVER w AS off
    FROM (SELECT t - 500.0 AS price, -1.0 AS dslope, t - 500.0 AS doff FROM r
          UNION ALL
          SELECT t, 1.0, -t FROM r)
    WINDOW w AS (ORDER BY price RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
), p AS (
    SELECT any_value(ok) AS ok, least(any_value(s0), 15000000.0) AS target,
           CASE WHEN any_value(s0) <= 15000000.0 THEN 0.0
                ELSE (15000000.0 - any_value(b0) - arg_max(off, price) FILTER (WHERE meets))
                     / arg_max(slope, price) FILTER (WHERE meets) END AS price
    FROM (SELECT b.ok, b.s0, b.b0, e.off, e.slope, e.price,
                 b.b0 + e.off + e.slope * e.price >= 15000000.0 AS meets
          FROM e, b)
), f AS (
    SELECT r.*, p.ok, p.target, floor(least(greatest(t - p.price, 0.0), 500.0)) AS fl
    FROM r, p
), o AS (
    SELECT *, row_number() OVER (ORDER BY CASE WHEN fl < 500.0 THEN fl - t END NULLS LAST) AS rank,
           sum(fl) OVER () AS floors
    FROM f
)
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost,
       CASE WHEN abs(round(fl)) <= 9007199254740992 THEN (fl + CASE WHEN rank <= target - floors THEN 1 ELSE 0 END)::BIGINT
            ELSE error('a whole-number answer past 2^53')::BIGINT END AS crates
FROM o
WHERE ok
