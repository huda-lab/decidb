-- Two literals on one decision contradict: the smaller one is loosened in place (kind `change literal`), and the
-- last row holds the objective after the edit.
SELECT l_orderkey, l_linenumber, x
DECIDE x(INT)
FROM lineitem
WHERE l_orderkey <= 3
SUCH THAT x <= 5 AND x >= 8
MAXIMIZE SUM(x)
