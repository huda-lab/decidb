-- Q10  MAXIMIZE ABS + a lower bound on a SUM of ABS (full lineitem scale)
-- NOTE: Gurobi takes each ABS natively; on HiGHS each is lowered to a sign binary and Big-M
--       rows. Either way the constructs scale with rows but are per-row independent, so cost
--       stays near-linear. The heaviest query in the suite.
-- TAGS: type=REAL; class=MILP; obj=MAXIMIZE-SUM(ABS);
--       func=ABS-in-MAXIMIZE,ABS-in-SUM(>= constraint)
SELECT l_orderkey, l_linenumber, l_quantity, adj
FROM (SELECT l_orderkey, l_linenumber, l_quantity FROM lineitem ORDER BY l_orderkey, l_linenumber LIMIT ${Q10_ROW_LIMIT}) lineitem
DECIDE adj(REAL)
SUCH THAT adj BETWEEN 0 AND 30
    AND SUM(adj) <= ${Q10_SUM_CAP}
    AND SUM(ABS(adj - 15)) >= ${Q10_ABS_FLOOR}
MAXIMIZE SUM(ABS(adj - l_quantity));
