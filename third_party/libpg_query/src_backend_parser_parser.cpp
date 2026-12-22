/*--------------------------------------------------------------------
 * Symbols referenced in this file:
 * - raw_parser
 * - base_yylex
 * - raw_parser
 *--------------------------------------------------------------------
 */

/*-------------------------------------------------------------------------
 *
 * parser.c
 *		Main entry point/driver for PostgreSQL grammar
 *
 * Note that the grammar is not allowed to perform any table access
 * (since we need to be able to do basic parsing even while inside an
 * aborted transaction).  Therefore, the data structures returned by
 * the grammar are "raw" parsetrees that still need to be analyzed by
 * analyze.c and related files.
 *
 *
 * Portions Copyright (c) 1996-2017, PostgreSQL Global Development PGGroup
 * Portions Copyright (c) 1994, Regents of the University of California
 *
 * IDENTIFICATION
 *	  src/backend/parser/parser.c
 *
 *-------------------------------------------------------------------------
 */

#include "pg_functions.hpp"

#include "parser/gramparse.hpp"
#include "parser/parser.hpp"
#include "parser/kwlist.hpp"

namespace duckdb_libpgquery {

/*
 * raw_parser
 *		Given a query in string form, do lexical and grammatical analysis.
 *
 * Returns a list of raw (un-analyzed) parse trees.  The immediate elements
 * of the list are always PGRawStmt nodes.
 */
PGList *raw_parser(const char *str) {
	core_yyscan_t yyscanner;
	base_yy_extra_type yyextra;
	int yyresult;

	/* initialize the flex scanner */
	yyscanner = scanner_init(str, &yyextra.core_yy_extra, ScanKeywords, NumScanKeywords);

	/* base_yylex() only needs this much initialization */
	yyextra.have_lookahead = false;
	yyextra.in_decide_clause = false;
	yyextra.decide_case_depth = 0;
	yyextra.decide_declared_before_from = false;
	yyextra.decide_after_rparen = false;
	yyextra.decide_paren_depth = 0;
	yyextra.decide_subquery_depth = -1;
	yyextra.decide_over_parens = 0;
	yyextra.decide_after_over = false;
	yyextra.decide_last_token = 0;
	yyextra.decide_token_before_last = 0;
	yyextra.decide_in_body = false;
	yyextra.decide_state_depth = 0;
	yyextra.decide_spans = NIL;
	yyextra.decide_paren_node = NULL;

	/* initialize the bison parser */
	parser_init(&yyextra);

	/* Parse! */
	yyresult = base_yyparse(yyscanner);

	/* Clean up (release memory) */
	scanner_finish(yyscanner);

	if (yyresult) /* error */
		return NIL;

	return yyextra.parsetree;
}

PGKeywordCategory is_keyword(const char *text) {
	auto keyword = ScanKeywordLookup(text, ScanKeywords, NumScanKeywords);
	if (keyword) {
		return static_cast<PGKeywordCategory>(keyword->category);
	}
	return PGKeywordCategory::PG_KEYWORD_NONE;
}

std::vector<PGKeyword> keyword_list() {
    std::vector<PGKeyword> result;
	for(size_t i = 0; i < NumScanKeywords; i++) {
		PGKeyword keyword;
		keyword.text = ScanKeywords[i].name;
		switch(ScanKeywords[i].category) {
		case UNRESERVED_KEYWORD:
			keyword.category = PGKeywordCategory::PG_KEYWORD_UNRESERVED;
			break;
		case RESERVED_KEYWORD:
			keyword.category = PGKeywordCategory::PG_KEYWORD_RESERVED;
			break;
		case TYPE_FUNC_NAME_KEYWORD:
			keyword.category = PGKeywordCategory::PG_KEYWORD_TYPE_FUNC;
			break;
		case COL_NAME_KEYWORD:
			keyword.category = PGKeywordCategory::PG_KEYWORD_COL_NAME;
			break;
		}
		result.push_back(keyword);
	}
	return result;
}

std::vector<PGSimplifiedToken> tokenize(const char *str) {
	core_yyscan_t yyscanner;
	base_yy_extra_type yyextra;

	std::vector<PGSimplifiedToken> result;
	yyscanner = scanner_init(str, &yyextra.core_yy_extra, ScanKeywords, NumScanKeywords);
	yyextra.have_lookahead = false;
	yyextra.in_decide_clause = false;
	yyextra.decide_case_depth = 0;
	yyextra.decide_declared_before_from = false;
	yyextra.decide_after_rparen = false;
	yyextra.decide_paren_depth = 0;
	yyextra.decide_subquery_depth = -1;
	yyextra.decide_over_parens = 0;
	yyextra.decide_after_over = false;
	yyextra.decide_last_token = 0;
	yyextra.decide_token_before_last = 0;
	yyextra.decide_in_body = false;
	yyextra.decide_state_depth = 0;

	while(true) {
		YYSTYPE type;
		YYLTYPE loc;
		int token;
		try {
			token = base_yylex(&type, &loc, yyscanner);
		} catch(...) {
			token = 0;
		}
		if (token == 0) {
			break;
		}
		PGSimplifiedToken current_token;
		switch(token) {
		case IDENT:
			current_token.type = PGSimplifiedTokenType::PG_SIMPLIFIED_TOKEN_IDENTIFIER;
			break;
		case ICONST:
		case FCONST:
			current_token.type = PGSimplifiedTokenType::PG_SIMPLIFIED_TOKEN_NUMERIC_CONSTANT;
			break;
		case SCONST:
		case BCONST:
		case XCONST:
			current_token.type = PGSimplifiedTokenType::PG_SIMPLIFIED_TOKEN_STRING_CONSTANT;
			break;
		case Op:
		case PARAM:
		case COLON_EQUALS:
		case EQUALS_GREATER:
		case LESS_EQUALS:
		case GREATER_EQUALS:
		case NOT_EQUALS:
			current_token.type = PGSimplifiedTokenType::PG_SIMPLIFIED_TOKEN_OPERATOR;
			break;
		default:
			if (token >= 255) {
				// non-ascii value, probably a keyword
				current_token.type = PGSimplifiedTokenType::PG_SIMPLIFIED_TOKEN_KEYWORD;
			} else {
				// ascii value, probably an operator
				current_token.type = PGSimplifiedTokenType::PG_SIMPLIFIED_TOKEN_OPERATOR;
			}
			break;
		}
		current_token.start = loc;
		result.push_back(current_token);
	}

	scanner_finish(yyscanner);
	return result;
}



/*
 * Intermediate filter between parser and core lexer (core_yylex in scan.l).
 *
 * This filter is needed because in some cases the standard SQL grammar
 * requires more than one token lookahead.  We reduce these cases to one-token
 * lookahead by replacing tokens here, in order to keep the grammar LALR(1).
 *
 * Using a filter is simpler than trying to recognize multiword tokens
 * directly in scan.l, because we'd have to allow for comments between the
 * words.  Furthermore it's not clear how to do that without re-introducing
 * scanner backtrack, which would cost more performance than this filter
 * layer does.
 *
 * The filter also provides a convenient place to translate between
 * the core_YYSTYPE and YYSTYPE representations (which are really the
 * same thing anyway, but notationally they're different).
 */
int base_yylex(YYSTYPE *lvalp, YYLTYPE *llocp, core_yyscan_t yyscanner) {
	base_yy_extra_type *yyextra = pg_yyget_extra(yyscanner);
	int cur_token;
	int next_token;
	int cur_token_length;
	YYLTYPE cur_yylloc;

	/* Get next token --- we might already have it */
	if (yyextra->have_lookahead) {
		cur_token = yyextra->lookahead_token;
		lvalp->core_yystype = yyextra->lookahead_yylval;
		*llocp = yyextra->lookahead_yylloc;
		*(yyextra->lookahead_end) = yyextra->lookahead_hold_char;
		yyextra->have_lookahead = false;
	} else
		cur_token = core_yylex(&(lvalp->core_yystype), llocp, yyscanner);

	/* DeciDB: ')' is never rewritten below, so the raw token is enough here. */
	bool after_rparen = yyextra->decide_after_rparen;
	yyextra->decide_after_rparen = cur_token == ')';

	/*
	 * DeciDB: the parenthesis depth, and the SQL subquery or frame OVER the current
	 * token is inside. A subquery ends with the parenthesis that holds it, which may
	 * be read as the lookahead of a nested DECIDE clause; the depth is counted over
	 * every token, so it is right whichever clause's state is current.
	 */
	bool after_over = yyextra->decide_after_over;
	yyextra->decide_after_over = false;
	const int last_token = yyextra->decide_last_token;
	const int token_before_last = yyextra->decide_token_before_last;
	yyextra->decide_token_before_last = last_token;
	yyextra->decide_last_token = cur_token;
	if (cur_token == '(') {
		yyextra->decide_paren_depth++;
		const int depth = yyextra->decide_paren_depth;
		if (after_over && depth > 0 && depth < 64)
			yyextra->decide_over_parens |= (uint64_t)1 << depth;
	} else if (cur_token == ')') {
		const int depth = yyextra->decide_paren_depth;
		if (depth > 0 && depth < 64)
			yyextra->decide_over_parens &= ~((uint64_t)1 << depth);
		yyextra->decide_paren_depth--;
	}
	if (yyextra->decide_subquery_depth >= 0 && yyextra->decide_paren_depth < yyextra->decide_subquery_depth)
		yyextra->decide_subquery_depth = -1;
	if (yyextra->in_decide_clause && yyextra->decide_subquery_depth < 0) {
		const bool after_lparen = last_token == '(';
		const bool opens_query = cur_token == SELECT ||
		                         (after_lparen && (cur_token == WITH || cur_token == VALUES || cur_token == TABLE ||
		                                           cur_token == PIVOT || cur_token == UNPIVOT ||
		                                           (cur_token == FROM && token_before_last != IDENT)));
		if (opens_query)
			yyextra->decide_subquery_depth = yyextra->decide_paren_depth;
	}
	/* In a clause's body, outside every SQL subquery written in it. */
	bool decide_level =
	    yyextra->in_decide_clause && yyextra->decide_in_body && yyextra->decide_subquery_depth < 0;

	/*
	 * DeciDB: track whether we are lexing inside a DECIDE clause, and while we
	 * are, emit the clause's WHEN as a DECIDE-specific token. This keeps
	 * DECIDE WHEN out of the global expression grammar (where WHEN after a
	 * function call collided with WITHIN GROUP and corrupted ordinary function
	 * parsing). A BY directly after ')' is a reducer's BY and gets its own token
	 * for the same reason. No lookahead is needed for these decisions.
	 */
	if (cur_token == DECIDE || cur_token == SUCH) {
		/*
		 * DeciDB: a DECIDE clause may open while another is still being lexed
		 * (a DECIDE query as a subquery inside an outer DECIDE clause). Save
		 * the enclosing clause's state so the inner clause's reduction restores
		 * it instead of disarming the outer clause's remaining WHENs. The
		 * matching pop lives in the decide_clause / decide_declaration /
		 * decide_tail actions, one per DECIDE and one per SUCH.
		 */
		PGDecidePushLexState(yyextra);
		/*
		 * SUCH re-arms the flag for the split clause order
		 * (SELECT ... DECIDE ... FROM ... SUCH THAT ...), where the
		 * declaration slot cleared it so that FROM / JOIN ... ON / WHERE lex
		 * as ordinary SQL. In the single-block order the flag is already set
		 * and this is a no-op. SUCH is a reserved keyword, so it cannot reach
		 * here as an identifier.
		 */
		yyextra->in_decide_clause = true;
		yyextra->decide_case_depth = 0;
		/* DeciDB: a declaration list after DECIDE, the clause's body after SUCH */
		yyextra->decide_in_body = cur_token == SUCH;
	} else if (yyextra->in_decide_clause) {
		/*
		 * Keep WHENs that belong to a CASE...END as ordinary WHEN so the CASE
		 * still parses. Only a bare DECIDE WHEN (depth 0) is rewritten.
		 */
		if (cur_token == CASE)
			yyextra->decide_case_depth++;
		else if (cur_token == END_P) {
			if (yyextra->decide_case_depth > 0)
				yyextra->decide_case_depth--;
		} else if (cur_token == WHEN && yyextra->decide_case_depth == 0)
			return WHEN_DECIDE;
		else if (cur_token == BY && after_rparen)
			return BY_DECIDE;
		/*
		 * A frame's OVER follows its ')' (at(...) over (S), sum(from ...: e) over
		 * (S)); a SQL window has none at the clause's own level, where it is
		 * refused anyway. Inside the frame's parentheses WITHIN names its timeline,
		 * not WITHIN GROUP.
		 */
		else if (decide_level && cur_token == OVER && after_rparen) {
			yyextra->decide_after_over = true;
			return OVER_DECIDE;
		} else if (decide_level && cur_token == WITHIN && yyextra->decide_paren_depth > 0 &&
		           yyextra->decide_paren_depth < 64 &&
		           (yyextra->decide_over_parens >> yyextra->decide_paren_depth & 1))
			return WITHIN_DECIDE;
		/*
		 * A range's `every` stands directly after its last end's position word, where
		 * no other identifier may; as a token of its own it tells `previous every 2`
		 * from an offset, `lag previous`.
		 */
		else if (decide_level && cur_token == IDENT && yyextra->decide_paren_depth > 0 &&
		         (last_token == FIRST_P || last_token == LAST_P || last_token == NEXT || last_token == IDENT) &&
		         PGDecideSpells(lvalp->core_yystype.str, "every")) {
			yyextra->decide_last_token = EVERY_DECIDE; /* the stride may be a column of that name */
			return EVERY_DECIDE;
		}
	}

	/*
	 * If this token isn't one that requires lookahead, just return it.  If it
	 * does, determine the token length.  (We could get that via strlen(), but
	 * since we have such a small set of possibilities, hardwiring seems
	 * feasible and more efficient.)
	 */
	switch (cur_token) {
	case NOT:
		cur_token_length = 3;
		break;
	case NULLS_P:
		cur_token_length = 5;
		break;
	case WITH:
		cur_token_length = 4;
		break;
	case PER:
		/* DeciDB: PER is a keyword only inside a DECIDE clause */
		if (!yyextra->in_decide_clause)
			return cur_token;
		cur_token_length = 3;
		break;
	case AT:
		/* DeciDB: at( opens a frame selector at a DECIDE clause's own level */
		if (!decide_level)
			return cur_token;
		cur_token_length = 2;
		break;
	case ALL:
		/* DeciDB: a range frame's `all` stands before ':', where SQL's ALL never does */
		if (!decide_level)
			return cur_token;
		cur_token_length = 3;
		break;
	default:
		return cur_token;
	}

	/*
	 * Identify end+1 of current token.  core_yylex() has temporarily stored a
	 * '\0' here, and will undo that when we call it again.  We need to redo
	 * it to fully revert the lookahead call for error reporting purposes.
	 */
	yyextra->lookahead_end = yyextra->core_yy_extra.scanbuf + *llocp + cur_token_length;
	Assert(*(yyextra->lookahead_end) == '\0');

	/*
	 * Save and restore *llocp around the call.  It might look like we could
	 * avoid this by just passing &lookahead_yylloc to core_yylex(), but that
	 * does not work because flex actually holds onto the last-passed pointer
	 * internally, and will use that for error reporting.  We need any error
	 * reports to point to the current token, not the next one.
	 */
	cur_yylloc = *llocp;

	/* Get next token, saving outputs into lookahead variables */
	next_token = core_yylex(&(yyextra->lookahead_yylval), llocp, yyscanner);
	yyextra->lookahead_token = next_token;
	yyextra->lookahead_yylloc = *llocp;

	*llocp = cur_yylloc;

	/* Now revert the un-truncation of the current token */
	yyextra->lookahead_hold_char = *(yyextra->lookahead_end);
	*(yyextra->lookahead_end) = '\0';

	yyextra->have_lookahead = true;

	/* Replace cur_token if needed, based on lookahead */
	switch (cur_token) {
	case NOT:
		/* Replace NOT by NOT_LA if it's followed by BETWEEN, IN, etc */
		switch (next_token) {
		case BETWEEN:
		case IN_P:
		case LIKE:
		case ILIKE:
		case SIMILAR:
			cur_token = NOT_LA;
			break;
		}
		break;

	case NULLS_P:
		/* Replace NULLS_P by NULLS_LA if it's followed by FIRST or LAST */
		switch (next_token) {
		case FIRST_P:
		case LAST_P:
			cur_token = NULLS_LA;
			break;
		}
		break;

	case WITH:
		/* Replace WITH by WITH_LA if it's followed by TIME or ORDINALITY */
		switch (next_token) {
		case TIME:
		case ORDINALITY:
			cur_token = WITH_LA;
			break;
		}
		break;

	case AT:
		/* DeciDB: AT TIME ZONE keeps AT; at(...) is a frame selector */
		if (next_token == '(')
			cur_token = AT_DECIDE;
		break;

	case ALL:
		if (next_token == ':')
			cur_token = ALL_DECIDE;
		break;

	case PER:
		/*
		 * DeciDB: split PER by what follows. PER () or PER (<key>), PER ROW or PER *,
		 * and PER <key> are not LALR(1)-separable otherwise: '(' also opens an
		 * expression, ROW is also a column name, and '*' is also an expression.
		 */
		switch (next_token) {
		case '(':
			cur_token = PER_DECIDE_PAREN;
			break;
		case ROW:
		case '*':
			cur_token = PER_DECIDE_ROW;
			break;
		default:
			cur_token = PER_DECIDE;
			break;
		}
		break;
	}

	return cur_token;
}

}
