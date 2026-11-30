#pragma once

#include "duckdb/optimizer/decide/direct/direct_rule.hpp"

namespace duckdb {

//! The factory of every direct-solve rule. A new rule adds its declaration here and one line in direct_registry.cpp.

//! The first direct-solve rule: one row-scoped Boolean under uniform-matroid (cardinality) bounds (S1).
unique_ptr<DirectSolveRule> MakeS1UniformMatroidRule();

//! The second direct-solve rule: separable box-constrained decisions: independent row-scoped decisions, each under
//! bounds of its own, with an objective that is a sum of one linear or quadratic term per row (A1).
unique_ptr<DirectSolveRule> MakeA1SeparableBoxRule();

//! The third direct-solve rule: one row-scoped REAL decision under per-row bounds and one `SUM(w*x) <= B` budget, with
//! a linear objective (R1, the continuous knapsack).
unique_ptr<DirectSolveRule> MakeR1ContinuousKnapsackRule();

//! The fourth direct-solve rule: one row-scoped REAL decision in a box [0, inf) or (-inf, inf) under one
//! `SUM(POWER(x, 2)) <= B`, with a linear objective or one square (N1, the Euclidean ball).
unique_ptr<DirectSolveRule> MakeN1EuclideanBallRule();

//! The fifth direct-solve rule: one query-wide REAL decision in a constant interval under one square of the decision
//! minus a source value, whose answer is the mean of the values clamped into the interval (A2, single-facility
//! location).
unique_ptr<DirectSolveRule> MakeA2SingleFacilityLocationRule();

//! The sixth direct-solve rule: a one-to-one matching of the classes of the two sides of a cross product, under a
//! distance or product cost of one position of each class, answered by pairing equal (or opposite) ranks (O1, the
//! Monge assignment).
unique_ptr<DirectSolveRule> MakeO1MongeAssignmentRule();

//! The seventh direct-solve rule: one row-scoped Boolean under one budget `SUM(w*x) <= B`, maximizing how many rows it
//! selects, answered by the longest prefix of the rows sorted by weight that fits the budget (S3, the
//! maximum-cardinality knapsack).
unique_ptr<DirectSolveRule> MakeS3MaxCardinalityKnapsackRule();

//! The eighth direct-solve rule: one row-scoped Boolean under upper count quotas whose groups nest (departments inside
//! divisions inside one global cap), maximizing a linear score, answered by one ranking per level from the finest to
//! the coarsest (S2, the laminar matroid).
unique_ptr<DirectSolveRule> MakeS2LaminarMatroidRule();

//! The ninth direct-solve rule: one row-scoped REAL decision in a box [0, cap] under one budget `SUM(w*x) <= B`,
//! maximizing the smallest `x / demand`, answered by one common level for every row (R4, weighted max-min fair
//! allocation).
unique_ptr<DirectSolveRule> MakeR4MaxMinFairnessRule();

//! The tenth direct-solve rule: one row-scoped REAL decision in a box under one budget `L <= SUM(a*x) <= U`,
//! minimizing one square per row of one constant curvature plus linear terms, answered by the one budget price at which
//! the clamped answers spend the limit (R3, the continuous quadratic knapsack).
unique_ptr<DirectSolveRule> MakeR3QuadraticKnapsackRule();

//! The eleventh direct-solve rule: one row-scoped INT decision in a box under one budget `L <= SUM(x) <= U` over every
//! row, minimizing one square per row of one constant curvature plus linear terms, answered by R3's price, each answer
//! floored there, and the units still owed given to the items whose next unit costs least (R2, discrete separable
//! convex resource allocation).
unique_ptr<DirectSolveRule> MakeR2DiscreteResourceAllocationRule();

//! The twelfth direct-solve rule: one row-scoped REAL flow per pair of a cross product, each class of each side
//! shipping or receiving the mass a column of its side holds, under a distance cost of one position of each class,
//! answered by laying each side's classes end to end on one mass line in order of position and shipping the overlap of
//! each pair's intervals (O2, the Monge transportation problem).
unique_ptr<DirectSolveRule> MakeO2MongeTransportationRule();
//! The thirteenth direct-solve rule: one row-scoped Boolean under a count `SUM(x) = k` and one budget `SUM(w*x) <= B`,
//! maximizing the best selected reward `MAX(r*x)`, answered by the best row whose cheapest completion to `k` rows fits
//! the budget (S4, the cardinality-constrained bottleneck knapsack).
unique_ptr<DirectSolveRule> MakeS4BottleneckKnapsackRule();
//! The fourteenth direct-solve rule: two to four row-scoped REAL decisions, each in a finite box and under no other
//! clause, with an objective of linear terms and products of two of them, answered per row by the best corner of the
//! box (A3, multilinear optimization over a box).
unique_ptr<DirectSolveRule> MakeA3MultilinearBoxRule();

} // namespace duckdb
