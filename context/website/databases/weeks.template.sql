SELECT week, make
FROM Weeks
DECIDE make INT
SUCH THAT make <= capacity
      AND {CLAUSES}
MINIMIZE SUM(make * make_cost);
