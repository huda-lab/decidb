add_library_unity(
  duckdb_func_generic_main
  OBJECT
  constant_or_null.cpp
  decide_bound_disagreement.cpp
  decide_invalid_value.cpp
  decide_warn_numbers.cpp
  decide_warn_skipped.cpp
  error.cpp
  getvariable.cpp)

set(ALL_OBJECT_FILES
    ${ALL_OBJECT_FILES} $<TARGET_OBJECTS:duckdb_func_generic_main>
    PARENT_SCOPE)
