-- data_bound in the expanded slack scope: one `add offset` per kept row, each with its own overshoot, `applies_to`
-- naming the row.
SET diagnose_decide_infeasible_slack_scope = 'expanded';
SELECT l_orderkey, l_linenumber, x
DECIDE x(BOOL)
FROM lineitem
WHERE l_orderkey <= 3
SUCH THAT x >= l_quantity
MAXIMIZE SUM(x)
