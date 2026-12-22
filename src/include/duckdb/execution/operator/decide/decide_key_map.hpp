//===----------------------------------------------------------------------===//
//                         DeciDB
//
// duckdb/execution/operator/decide/decide_key_map.hpp
//
// A key's dictionary: its values to dense slots, on DuckDB's GROUP BY hash table.
//===----------------------------------------------------------------------===//

#pragma once

#include "duckdb/execution/aggregate_hashtable.hpp"

namespace duckdb {

//! Key -> dense slot (language/guide.md §6.1): DuckDB's GROUP BY hash table (GroupedAggregateHashTable) with no
//! aggregate but one register in each group's row, which holds the group's slot. A lookup is the table's vectorized
//! probe, and values compare as GROUP BY compares them: NULL equal to NULL, a collated column under its collation
//! when the caller passes its grouping form.
class DecideKeyMap {
public:
	//! `types`, at least one: an empty key has one slot, which needs no table. With `memo`, every column is an id the
	//! caller numbers (UBIGINT, never NULL), the first a dense one (an enclosing slot), and the map remembers, per
	//! first id, the last key it found and that key's slot: a row equal to it takes the slot with no probe, as a hash
	//! aggregate's pre-aggregation reuses the group it found last.
	DecideKeyMap(ClientContext &context, const vector<LogicalType> &types, bool memo = false);

	//! The slot of each row of `keys`: a key no earlier row read takes `next`, which then counts up, so slots number
	//! the keys in the order rows first read them. Slots outside this table's own (a scope whose keys come in several
	//! layouts) share one count through `next`.
	void FindOrCreate(DataChunk &keys, idx_t *slots, idx_t &next);

private:
	GroupedAggregateHashTable table;
	Vector addresses;
	SelectionVector created;
	//! Where the register lies in a group's row.
	idx_t offset;
	//! The memo's columns, 0 without one; per id of the first column, its slot (INVALID for none) and its key's ids.
	idx_t memo_width = 0;
	unsafe_vector<idx_t> memo_slots;
	unsafe_vector<uint64_t> memo_keys;

	//! Probes the table for rows `selection[0, count)` of `keys`.
	void Probe(DataChunk &keys, const SelectionVector *selection, idx_t count, idx_t *slots, idx_t &next);
};

//! Numbers `count` rows by the distinct values of their key, columns of `types`, in the order rows first read them:
//! each row's number into `numbers`, and how many there are is returned. `read` gives the columns of the rows from
//! `start` on, a window at a time, into a chunk of `types`. An empty key has one value.
idx_t DecideNumberKeys(ClientContext &context, const vector<LogicalType> &types, idx_t count,
                       const std::function<void(idx_t start, idx_t size, DataChunk &keys)> &read,
                       unsafe_vector<idx_t> &numbers);

} // namespace duckdb
