SELECT S.shipmentID, ship
FROM Shipment S JOIN Depot D USING (depotID)
DECIDE ship INT, per D.depotID: reserve REAL
SUCH THAT ship <= S.demand AND {CLAUSES}
MAXIMIZE SUM(ship)
