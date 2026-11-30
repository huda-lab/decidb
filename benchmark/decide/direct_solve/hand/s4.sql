-- Hand-written comparator for s4: 5 offers under a cost budget of 1,000 across every row, the best one with the
-- largest available quantity. The same plan as s4_groups over one group: one window in order of cost holds the rank and
-- the running total, a second gives the totals of the 4 and 5 cheapest offers, and a third takes the offer of largest
-- quantity whose cheapest selection fits (the cheapest on ties); the pick is it with the cheapest others (see
-- s4_groups for what the plan carries and which of the rule's checks have nothing to raise on this data; a total of at
-- most 5 * 1,000 does not pass a DOUBLE, and the table holds at least 5 offers).
WITH ranked AS (
    SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost, row_number() OVER w AS rank,
           sum(ps_supplycost::DOUBLE) OVER (w ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS total
    FROM partsupp
    WINDOW w AS (ORDER BY ps_supplycost)
), totals AS (
    SELECT *, max(total) FILTER (WHERE rank = 4) OVER () AS before, max(total) FILTER (WHERE rank = 5) OVER () AS at_k
    FROM ranked
), fits AS (
    SELECT *, CASE WHEN rank <= 5 THEN at_k ELSE before + ps_supplycost::DOUBLE END <= 1000.0 AS fits,
           CASE WHEN at_k <= 1000.0 THEN true ELSE error('infeasible')::BOOLEAN END AS ok
    FROM totals
), best AS (
    SELECT *, first_value(rank) OVER (ORDER BY fits DESC, ps_availqty DESC, rank) AS winner
    FROM fits
    WHERE ok
)
SELECT ps_partkey, ps_suppkey, ps_availqty, ps_supplycost,
       CASE WHEN rank <= CASE WHEN winner <= 5 THEN 5 ELSE 4 END OR rank = winner THEN 1 ELSE 0 END AS p
FROM best
