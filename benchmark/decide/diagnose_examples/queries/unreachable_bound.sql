-- A bound no assignment can reach: the clause is named, its repair leaving the bound to the user
-- (`SUM(x) >= <bound>`, kind `change literal`), and no objective row follows.
SELECT l_orderkey, l_linenumber, x
DECIDE x(INT)
FROM lineitem
WHERE l_orderkey <= 3
SUCH THAT x <= 6 AND SUM(x) >= 'Infinity'::DOUBLE
MAXIMIZE SUM(x)
