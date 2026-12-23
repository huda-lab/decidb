-- the cheapest nurse of every shift would give Alice two shifts, so the best roster is another one
CREATE TABLE Availability (nurse VARCHAR, shift VARCHAR, cost INT);
INSERT INTO Availability VALUES
    ('Alice', 'Saturday', 180), ('Alice', 'Sunday', 200), ('Bob', 'Saturday', 210),
    ('Bob', 'Monday', 190), ('Carol', 'Sunday', 270), ('Carol', 'Monday', 220);
