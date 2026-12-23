CREATE TABLE Depot (depotID VARCHAR, region VARCHAR, country VARCHAR, capacity INT, priorityCapacity INT,
                    networkReserveShare DOUBLE, maxShipmentShare DOUBLE, networkCapacity INT, opening_cost INT);
INSERT INTO Depot VALUES
    ('D1', 'North', 'US', 100, 40, 0.10, 0.6, 300, 500),
    ('D2', 'North', 'US', 80, 30, 0.12, 0.7, 300, 300),
    ('D3', 'South', 'US', 90, 35, 0.08, 0.6, 300, 450),
    ('D4', 'South', 'MX', 60, 20, 0.15, 0.8, 300, 250);
CREATE TABLE Shipment (shipmentID VARCHAR, depotID VARCHAR, customerID VARCHAR, demand INT, priority BOOLEAN,
                       dispatchDay INT, transitDays INT, unit_cost DOUBLE);
INSERT INTO Shipment VALUES
    ('S1', 'D1', 'C1', 30, true, 1, 2, 2.0), ('S2', 'D1', 'C2', 25, false, 1, 1, 1.5),
    ('S3', 'D2', 'C1', 40, true, 2, 1, 2.5), ('S4', 'D3', 'C3', 35, false, 1, 3, 1.0),
    ('S5', 'D3', 'C2', 20, true, 2, 2, 3.0), ('S6', 'D4', 'C4', 45, false, 3, 1, 1.2),
    ('S7', 'D2', 'C3', 15, false, 2, 1, 2.2);
