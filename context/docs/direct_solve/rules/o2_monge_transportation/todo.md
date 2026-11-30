# O2 (Monge transportation) — open work

O2 moves divisible mass between the rows of two sorted sides, each source with its supply and each destination with its
demand, at the least total distance. The class is in [definition.md](definition.md). How to work and the checks are in
`../../framework/todo.md` § How to work any task; a new rule follows `../../architecture/rules.md` § Adding a rule.

O2 is O1 with masses: one `REAL` flow per pair of a complete cross product, `per l: SUM(flow) by (l) = l.supply` and
`per r: SUM(flow) by (r) = r.demand`. Each side's masses laid end to end in order of position make intervals on one
mass line, and each pair's flow is the overlap of its two intervals. The solver path builds one variable per pair, so a
side of 10,000 rows against another of 10,000 is a model of 100 million variables; the plan is two sorts and two
running sums.

## Rulings

- **D6 — value checks on the pairs (owner, 2026-11-30).** A mass read from data carries the bound-side rewrite's NaN
  check, and the rule driver runs such checks as reads of the whole source, which for O2 copies every pair. O2 makes
  them instead in the pass that already checks every pair (`checks_on_pairs`), so there is no copy, and with an empty
  side there are no pairs and no check, as on the solver. A column key that holds the mass column
  (`per s.spos, s.supply`) keeps the mass a column and applies; one that does not (`per s.sid`) declines (D7).
- **D7 — a mass read by a column key, deferred (owner, 2026-11-30).** Under a column key that does not hold the mass
  column (`per s.sid: SUM(flow) by (s.sid) = s.supply`), the bound-side rewrite cannot see that the key determines the
  mass, so it reads the mass from a table of each class's values built over the pairs, and O2 declines. Not built, for
  three reasons:
  1. The user has two spellings that apply: a relation key (`per s`) and a column key that holds the mass
     (`per s.sid, s.supply`). The solver path answers `per s.sid` correctly.
  2. The fix at the cause, the rewrite reading a declared primary key as determining its relation's columns, would
     not fire on TPC-H: `dbgen` declares only `NOT NULL`.
  3. O2 reading the rewrite's class table would give it a second reading of a mass, against one path per shape.

  Reopen when a user query names a declared key alone; the primary-key reading in the rewrite is then the change.
- **D4 — one reading of a cross product (owner, 2026-11-30).** O1's reading of a cross-product source (the cost, the
  side keys, the pair check, one source reader per side) moves unchanged into shared code (`direct_monge_pairs`), which
  O1 and O2 call (Extract Function, `../../architecture/rules.md`: shared once a second rule needs it). Each rule
  checks its own right side and chooses its own direction.
- **D5 — a negative mass within the tolerance (owner, 2026-11-30).** The solver path answers a mass of -5e-7: it sits
  within the feasibility tolerance. A mass below `-DECIDE_FEASIBILITY_TOLERANCE` raises the infeasible error; one
  within it is read as 0. This refines D3's "a negative mass raises it too".

- **D1 — planned (owner, 2026-11-30).** Of the classes not started, O2 has the largest gain over the solver path, and it
  reuses O1's reading of a cross-product source.
- **D2 — numeric policy (owner, 2026-11-30).** O2 follows the framework's "warn and solve" policy, as R3's D1 does:
  no certification pass, so `definition.md` § Prototype limitations and its "common exact mass quantum" line are
  dropped. Masses of any numeric type are admitted.
- **D3 — balance within the solver's tolerance (owner, 2026-11-30).** Total supply and total demand are equal when
  they agree within DeciDB's feasibility tolerance (`DECIDE_FEASIBILITY_TOLERANCE`, `decide_numeric_policy.hpp`), as
  the solver accepts them: `0.1 + 0.2` of supply meets `0.3` of demand. Totals that differ by more raise the solver's
  infeasible error. A negative mass raises it too.
