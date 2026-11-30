-- Hand-written comparator for o2: each side's masses laid end to end in the order of its position (a running sum), and
-- each pair shipping the overlap of its two intervals. It carries the rule's checks that a mass is not negative and that
-- the two totals balance, raised on the pairs. Every supplier row is distinct, so the rule's one-copy window has nothing
-- to do here; every mass is a whole number of a few digits, so its checks for a NaN, an infinite mass and a total past
-- a DOUBLE have nothing to raise.
WITH l AS (SELECT s_suppkey, s_acctbal, s_nationkey,
                  SUM(s_nationkey) OVER (ORDER BY s_acctbal, s_suppkey ROWS UNBOUNDED PRECEDING) AS hi,
                  SUM(s_nationkey) OVER () AS total, MIN(s_nationkey) OVER () AS least FROM supplier),
     r AS (SELECT s_suppkey, s_nationkey, SUM(s_nationkey) OVER (ORDER BY s_suppkey ROWS UNBOUNDED PRECEDING) AS hi,
                  SUM(s_nationkey) OVER () AS total, MIN(s_nationkey) OVER () AS least FROM supplier)
SELECT l.s_suppkey AS left_supplier, l.s_acctbal AS left_balance, r.s_suppkey AS right_supplier,
       CASE WHEN l.least < 0 OR r.least < 0 OR l.total <> r.total THEN error('infeasible')
            ELSE GREATEST(LEAST(l.hi, r.hi) - GREATEST(l.hi - l.s_nationkey, r.hi - r.s_nationkey), 0)::DOUBLE END AS flow
FROM l CROSS JOIN r
