# DeciQL query-length comparison

This repository holds the example queries behind the language-conciseness comparison in the DeciDB: In-Database Processing of Decision Queries paper (CIDR'27, Table 1). It also holds the scripts that compute the results. Each example is one decision problem, written once in DeciQL and once in the comparison language. We took the comparison queries from the DeQL and SolveDB papers and repositories, keeping their original identifiers.

## Layout

```
DeciQL vs DeQL/
  Example1/ … Example13/   each has: deql, deciql
  analyze_tokens.py
DeciQL vs SolveDB/
  Example1/ … Example9/    each has: solvedb, deciql
  analyze_tokens.py
```

Each query file is plain text with no extension. Every pair of queries builds the same decisions, constraints and objective, and returns the same columns.

## How to run

Requires Python 3 with `pandas` and `scipy`:

```bash
pip install -r requirements.txt

cd "DeciQL vs DeQL"    && python3 analyze_tokens.py && cd ..
cd "DeciQL vs SolveDB" && python3 analyze_tokens.py && cd ..
```

Each script prints per-example counts and a summary. Nothing is written to disk.

## What is measured

For each example, the script counts three lengths for each query, then computes the ratio **DeciQL ÷ other language**:

- **Words:** whitespace-separated tokens. This is the metric reported in the paper. A token made only of brackets or separators (such as a `(` left alone at the end of a line) is not counted, so line breaks don't change the count.
- **Characters:** every character in the file.
- **Lines:** non-blank lines.

A ratio below 1 means the DeciQL query is shorter. The summary gives the mean ratio across examples, a 95% confidence interval (t-distribution), and the number of examples where DeciQL is shorter.

## Results

### DeciQL vs DeQL (Examples 1–13)

| Metric | Mean ratio | 95% CI | DeciQL shorter in |
|---|---|---|---|
| Words | **0.828** | [0.757, 0.899] | 13/13 |
| Characters | 0.773 | [0.722, 0.825] | 13/13 |
| Lines | 0.648 | [0.602, 0.693] | 13/13 |

| Example | DeQL words | DeciQL words | Ratio |
|---|---|---|---|
| 1 | 38 | 27 | 0.711 |
| 2 | 33 | 23 | 0.697 |
| 3 | 75 | 70 | 0.933 |
| 4 | 46 | 44 | 0.957 |
| 5 | 66 | 59 | 0.894 |
| 6 | 87 | 59 | 0.678 |
| 7 | 51 | 42 | 0.824 |
| 8 | 40 | 29 | 0.725 |
| 9 | 54 | 45 | 0.833 |
| 10 | 96 | 64 | 0.667 |
| 11 | 97 | 94 | 0.969 |
| 12 | 47 | 45 | 0.957 |
| 13 | 87 | 80 | 0.920 |

### DeciQL vs SolveDB (Examples 1–9)

| Metric | Mean ratio | 95% CI | DeciQL shorter in |
|---|---|---|---|
| Words | **0.732** | [0.628, 0.835] | 9/9 |
| Characters | 0.737 | [0.629, 0.846] | 9/9 |
| Lines | 1.028 | [0.864, 1.191] | 3/9 |

| Example | SolveDB words | DeciQL words | Ratio |
|---|---|---|---|
| 1 | 37 | 24 | 0.649 |
| 2 | 40 | 26 | 0.650 |
| 3 | 42 | 38 | 0.905 |
| 4 | 32 | 24 | 0.750 |
| 5 | 77 | 75 | 0.974 |
| 6 | 38 | 26 | 0.684 |
| 7 | 40 | 22 | 0.550 |
| 8 | 82 | 54 | 0.659 |
| 9 | 72 | 55 | 0.764 |