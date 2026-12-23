"""Databases for the problem classes that have no example page: each is used by both documentation pages."""

FIXTURES = {
    "a3": {"setup": """CREATE TABLE Campaigns (product VARCHAR, lift INT, ad_cost INT, discount_gain INT);
INSERT INTO Campaigns VALUES ('Tea', 50, 20, -10), ('Coffee', 30, 20, -15), ('Mugs', 10, 15, 5);"""},
    "r2": {"setup": """CREATE TABLE Routes (route VARCHAR, wanted DOUBLE NOT NULL);
INSERT INTO Routes VALUES ('Airport', 6.4), ('Campus', 4.3), ('Harbor', 3.1);"""},
    "r3": {"setup": """CREATE TABLE Departments (department VARCHAR, asked DOUBLE NOT NULL);
INSERT INTO Departments VALUES ('Parks', 30), ('Roads', 60), ('Schools', 40);"""},
    "s4": {"setup": """CREATE TABLE Speakers (speaker VARCHAR, draw INT, fee INT);
INSERT INTO Speakers VALUES
    ('Ada', 95, 9000), ('Ben', 90, 7000), ('Cleo', 60, 2500), ('Dina', 40, 1500), ('Eli', 30, 1000);"""},
    "o2": {"setup": """CREATE TABLE Quarries (quarry VARCHAR, km INT NOT NULL, tons INT NOT NULL);
INSERT INTO Quarries VALUES ('North', 10, 30), ('South', 50, 20);
CREATE TABLE Sites (site VARCHAR, km INT NOT NULL, needs INT NOT NULL);
INSERT INTO Sites VALUES ('Bridge', 20, 10), ('Tunnel', 40, 40);"""},
}
