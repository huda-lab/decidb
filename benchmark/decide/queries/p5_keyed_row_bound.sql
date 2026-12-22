-- P5  Keyed decision bounded by each of its rows: one constraint per distinct (l_orderkey, l_quantity)
-- TAGS: type=INTEGER; class=ILP; obj=MAXIMIZE-SUM; per=per-single-column; cons=per-row(<=)
SELECT l_orderkey, x
FROM lineitem
DECIDE per l_orderkey: x(INT)
SUCH THAT x <= l_quantity
MAXIMIZE SUM(x);
