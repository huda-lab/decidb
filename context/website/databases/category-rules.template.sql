SELECT name, pick
FROM Products
WHERE in_stock
DECIDE pick BOOL
SUCH THAT SUM(pick * cost) <= (SELECT budget FROM Settings) AND {CLAUSES}
MAXIMIZE SUM(pick * value)
