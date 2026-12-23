"""Databases for one section each of the documentation for SQL users: a rule, a frame, a warning."""

FIXTURES = {
    # bike stations that send or receive bikes: a lower limit read from the data
    "stations": {"setup": """CREATE TABLE Stations (station VARCHAR, bikes INT, wanted INT, can_send INT);
INSERT INTO Stations VALUES
    ('Harbor', 12, 6, 5), ('Library', 3, 7, 0), ('Market', 8, 8, 2), ('Riverside', 2, 3, 0);"""},
    # parts ordered some weeks before they arrive: a frame whose distance is a column
    "orders": {
        "setup": """CREATE TABLE Needs (part VARCHAR, week INT, lead_weeks INT, need INT);
INSERT INTO Needs VALUES
    ('Bolt', 1, 1, 0), ('Bolt', 2, 1, 5), ('Bolt', 3, 1, 0), ('Bolt', 4, 1, 8),
    ('Gear', 1, 2, 0), ('Gear', 2, 2, 0), ('Gear', 3, 2, 4), ('Gear', 4, 2, 6);""",
        "template": """SELECT part, week, ordered
FROM Needs
DECIDE ordered INT
SUCH THAT ordered <= 10
      AND {CLAUSES}
MAXIMIZE SUM(ordered);""",
    },
    # a room whose size is missing: a rule skipped, and the warning that says so
    "rooms": {"setup": """CREATE TABLE Rooms (room VARCHAR, seats INT);
INSERT INTO Rooms VALUES ('Atrium', 40), ('Hall', NULL), ('Studio', 25);"""},
}
