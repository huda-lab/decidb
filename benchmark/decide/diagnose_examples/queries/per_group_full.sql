-- per_group at full detail: one edit per order that falls short, `applies_to` naming its key.
SET diagnose_detail = 'full';
SELECT l_orderkey, l_linenumber, x
DECIDE x(BOOL)
FROM lineitem
WHERE l_orderkey <= 40
SUCH THAT per l_orderkey: SUM(x) by (l_orderkey) >= 5
MAXIMIZE SUM(x)
