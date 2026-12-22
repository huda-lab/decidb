#include "duckdb/common/exception.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/parser/transformer.hpp"

namespace duckdb {

static DecideVariableType TransformDecideVariableType(duckdb_libpgquery::PGDecideVariableType type) {
	switch (type) {
	case duckdb_libpgquery::PG_DECIDE_TYPE_REAL:
		return DecideVariableType::REAL;
	case duckdb_libpgquery::PG_DECIDE_TYPE_BOOL:
		return DecideVariableType::BOOL;
	default:
		return DecideVariableType::INT;
	}
}

static DecideSense TransformDecideSense(duckdb_libpgquery::PGObjectiveSense sense) {
	switch (sense) {
	case duckdb_libpgquery::PG_OBJ_MAXIMIZE:
		return DecideSense::MAXIMIZE;
	case duckdb_libpgquery::PG_OBJ_MINIMIZE:
		return DecideSense::MINIMIZE;
	default:
		return DecideSense::FEASIBILITY;
	}
}

DecideSourceText Transformer::TransformDecideSourceText(duckdb_libpgquery::PGDecideClause &clause) {
	DecideSourceText text;
	auto &query = RootTransformer().parsed_query;
	if (!query || clause.decl_start < 0 || clause.decl_start > clause.tail_start ||
	    clause.tail_end > NumericCast<int>(query->size())) {
		return text;
	}
	text.start = NumericCast<idx_t>(clause.decl_start);
	text.tail_start = NumericCast<idx_t>(clause.tail_start);
	text.text = query->substr(text.start, NumericCast<idx_t>(clause.tail_end) - text.start);
	auto add_span = [&](idx_t anchor, idx_t role, int start, int end, idx_t binding) {
		for (auto value : {anchor - text.start, role, NumericCast<idx_t>(start) - text.start,
		                   NumericCast<idx_t>(end) - text.start, binding}) {
			text.spans.push_back(value);
		}
	};
	for (auto cell = clause.spans ? clause.spans->head : nullptr; cell; cell = cell->next) {
		auto &span = *reinterpret_cast<duckdb_libpgquery::PGDecideSpan *>(cell->data.ptr_value);
		if (span.anchor >= clause.decl_start && span.end <= clause.tail_end) {
			add_span(NumericCast<idx_t>(span.anchor), static_cast<idx_t>(span.role), span.start, span.end, 0);
		}
	}
	// Every expression of the clause, anchored at the location its parsed expression took.
	for (auto &entry : RootTransformer().decide_expr_spans) {
		auto &span = entry.second;
		if (span.start >= clause.decl_start && span.end <= clause.tail_end) {
			add_span(NumericCast<idx_t>(entry.first), static_cast<idx_t>(DecideSpanRole::EXPR), span.start, span.end,
			         NumericCast<idx_t>(span.binding));
		}
	}
	return text;
}

unique_ptr<ParsedDecide> Transformer::TransformDecideClause(duckdb_libpgquery::PGDecideClause &clause) {
	auto result = make_uniq<ParsedDecide>();
	if (clause.spans) {
		RootTransformer().IndexDecideExpressions(*clause.spans);
	}
	for (auto cell = clause.variables->head; cell; cell = cell->next) {
		auto &declaration = PGCast<duckdb_libpgquery::PGDecideDeclaration>(
		    *PGPointerCast<duckdb_libpgquery::PGNode>(cell->data.ptr_value));
		if (declaration.var_type == duckdb_libpgquery::PG_DECIDE_TYPE_NONE) {
			// Refused only now, after the whole query has parsed, so that a syntax error after the name is the one
			// reported.
			throw ParserException::SyntaxError(*RootTransformer().parsed_query,
			                                   StringUtil::Format("decision '%s' has no type", declaration.name),
			                                   NumericCast<idx_t>(declaration.location));
		}
		DecideDeclaration variable;
		variable.name = declaration.name;
		variable.type = TransformDecideVariableType(declaration.var_type);
		variable.scope = TransformDecideScope(declaration.scope);
		variable.location = NumericCast<idx_t>(declaration.location);
		result->variables.push_back(std::move(variable));
	}
	if (!clause.constraints) {
		throw ParserException::SyntaxError(*RootTransformer().parsed_query, DECIDE_NO_CONSTRAINTS_MESSAGE,
		                                   NumericCast<idx_t>(clause.decl_start));
	}
	for (auto cell = clause.constraints->head; cell; cell = cell->next) {
		result->constraints.push_back(
		    TransformDecideItem(*PGPointerCast<duckdb_libpgquery::PGNode>(cell->data.ptr_value)));
	}
	result->sense = TransformDecideSense(clause.sense);
	if (clause.objective) {
		result->objective = TransformDecideItem(*clause.objective);
	}
	// Read once every expression has its location.
	result->text = TransformDecideSourceText(clause);
	return result;
}

} // namespace duckdb
