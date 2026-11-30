-- Hand-written comparator for s4_groups: each supplier picks 2 offers under a cost budget of 700, the best one with the
-- largest available quantity. One window per supplier, in order of cost, holds the rank and the running total; a
-- second gives the supplier's totals of its 1 and 2 cheapest offers. An offer can be the best of the pick when the
-- cheapest selection holding it fits: the 2 cheapest when it is one of them, else the cheapest beside it. A third
-- window takes, per supplier, the offer of largest quantity that fits (the cheapest on ties), and the pick is it with
-- the cheapest others. Carried, as the rule carries it: the verdict, a supplier whose 2 cheapest offers do not fit
-- raises the solver's infeasible error below the last window, so before the first row is released. Totals are DOUBLE
-- sums over a ROWS frame, compared with the budget as the rule compares them. Left out because the data has nothing to
-- raise or to decide: costs and quantities are exact numbers and never NULL (no NaN, infinity or NULL check), a total
-- of at most 80 * 1,000 does not pass a DOUBLE, every supplier has 80 offers (no count above its rows), no cost is
-- negative, and every quantity is at least 1, so leaving the best offer out (worth 0) never beats picking it.
WITH ranked AS (
    SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, row_number() OVER w AS rank,
           sum(ps_supplycost::DOUBLE) OVER (w ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS total
    FROM partsupp
    WINDOW w AS (PARTITION BY ps_suppkey ORDER BY ps_supplycost)
), totals AS (
    SELECT *, max(total) FILTER (WHERE rank = 1) OVER g AS before, max(total) FILTER (WHERE rank = 2) OVER g AS at_k
    FROM ranked
    WINDOW g AS (PARTITION BY ps_suppkey)
), fits AS (
    SELECT *, CASE WHEN rank <= 2 THEN at_k ELSE before + ps_supplycost::DOUBLE END <= 700.0 AS fits,
           CASE WHEN at_k <= 700.0 THEN true ELSE error('infeasible')::BOOLEAN END AS ok
    FROM totals
), best AS (
    SELECT *, first_value(rank) OVER (PARTITION BY ps_suppkey ORDER BY fits DESC, ps_availqty DESC, rank) AS winner
    FROM fits
    WHERE ok
)
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost,
       CASE WHEN rank <= CASE WHEN winner <= 2 THEN 2 ELSE 1 END OR rank = winner THEN 1 ELSE 0 END AS p
FROM best
