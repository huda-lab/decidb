-- O2 (Monge transportation: a flow between two sides by position, each class shipping and receiving its mass).
-- Move stock between suppliers: every supplier ships as many units as its nation key from its place on the balance line
-- and receives as many at its place on the key line; the least total distance moved.
-- decision: flow
-- objective: SUM(ABS(left_balance - right_supplier) * flow)
SELECT l.s_suppkey AS left_supplier, l.s_acctbal AS left_balance, r.s_suppkey AS right_supplier, flow
FROM supplier l CROSS JOIN supplier r
DECIDE flow(REAL)
SUCH THAT per l: SUM(flow) by (l) = l.s_nationkey
AND per r: SUM(flow) by (r) = r.s_nationkey
MINIMIZE SUM(ABS(l.s_acctbal - r.s_suppkey) * flow)
