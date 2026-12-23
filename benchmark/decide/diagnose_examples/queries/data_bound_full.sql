-- data_bound at full detail: one `add offset` per kept row, each with its own overshoot, `applies_to`
-- naming the row.
SET diagnose_detail = 'full';
SELECT l_orderkey, l_linenumber, x
DECIDE x(BOOL)
FROM lineitem
WHERE l_orderkey <= 3
SUCH THAT x >= l_quantity
MAXIMIZE SUM(x)
