"""Databases for the section on queries with no answer (docs/sql-users.html#diagnose)."""

LINES = """CREATE TABLE Lines (line VARCHAR, ordered INT, available INT);
INSERT INTO Lines VALUES ('L1', 20, 30), ('L2', 25, 18), ('L3', 10, 40), ('L4', 15, 12);"""

ROUTES = """CREATE TABLE Routes (route VARCHAR, region VARCHAR, margin INT);
INSERT INTO Routes VALUES
    ('R1', 'East', 3), ('R2', 'East', 5), ('R3', 'West', 3),
    ('R4', 'West', 5), ('R5', 'North', 3), ('R6', 'North', 5);"""

FIXTURES = {
    # order lines whose stock falls short of the order on two lines (a conflict in the data)
    "diagnose-lines": {"setup": LINES},
    # shipping routes with one region left uncapped (an unbounded query)
    "diagnose-routes": {"setup": ROUTES},
}
