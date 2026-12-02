-- An escape confined to one category: only AIR shipments are uncapped, so the repair caps `buy` (kind `add bound`)
-- and `applies_to` lists the AIR rows it escapes on.
SELECT l_orderkey, l_linenumber, buy
DECIDE buy(REAL)
FROM lineitem
WHERE l_orderkey <= 300
SUCH THAT when l_shipmode <> 'AIR': buy <= 100
MAXIMIZE SUM(buy * l_extendedprice)
