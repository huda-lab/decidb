SELECT nurse, shift, on_duty
FROM Availability
DECIDE on_duty BOOL
SUCH THAT per shift: SUM(on_duty) by (shift) = 1 AND {CLAUSES}
