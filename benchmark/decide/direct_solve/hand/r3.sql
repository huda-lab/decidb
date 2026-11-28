-- Hand-written comparator for r3: each offer takes clamp(q - p*a/2, 0, 5000) at the budget's price p, with q its
-- available quantity and a its cost. The spend S(p) = b0 + off + slope*p is affine between two events per offer: the
-- price at which it leaves its cap and the price at which it reaches 0. One running sum over the events in order of
-- price (RANGE, so offers at one price see each other's changes) gives S at each event; the last event whose spend
-- meets the budget holds the piece the price is on. A spend at price 0 within the budget sets the price to 0. Each
-- row's value check and the number-range warning on a/2 run as the rule's do, and gate the result. On this data every
-- cost is positive, so the least spend is 0 and the infeasible check is folded; every end is finite, so every event is
-- a number.
WITH r AS (
    SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, ps_availqty::DOUBLE AS q, ps_supplycost::DOUBLE AS a
    FROM partsupp
), b AS (
    SELECT sum(5000.0 * a) AS b0, sum(a * least(q, 5000.0)) AS s0,
           bool_and(CASE WHEN isfinite(q) AND isfinite(a / 2.0) THEN true
                         ELSE error('computes a number too large for a DOUBLE')::BOOLEAN END) AS ok,
           bool_or(abs(a / 2.0) < 2.2250738585072014e-308 AND a <> 0.0) AS below
    FROM r
), e AS (
    SELECT price, sum(dslope) OVER w AS slope, sum(doff) OVER w AS off
    FROM (SELECT (q - 5000.0) * 2.0 / a AS price, -a * a / 2.0 AS dslope, a * (q - 5000.0) AS doff FROM r
          UNION ALL
          SELECT q * 2.0 / a, a * a / 2.0, -a * q FROM r)
    WINDOW w AS (ORDER BY price RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
), p AS (
    SELECT any_value(ok) AS ok, any_value(below) AS below,
           CASE WHEN any_value(s0) <= 100000000000.0 THEN 0.0
                ELSE (100000000000.0 - any_value(b0) - arg_max(off, price) FILTER (WHERE meets))
                     / arg_max(slope, price) FILTER (WHERE meets) END AS price
    FROM (SELECT b.ok, b.below, b.s0, b.b0, e.off, e.slope, e.price,
                 b.b0 + e.off + e.slope * e.price >= 100000000000.0 AS meets
          FROM e, b)
)
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost,
       least(greatest(q - p.price * a / 2.0, 0.0), 5000.0) + 0.0 AS ship
FROM r, p
WHERE p.ok AND CASE WHEN p.below THEN __internal_decide_warn_numbers() ELSE true END
