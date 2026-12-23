SELECT part, week, ordered
FROM Needs
DECIDE ordered INT
SUCH THAT ordered <= 10
      AND {CLAUSES}
MAXIMIZE SUM(ordered);
