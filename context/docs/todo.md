# Work queue: 1.1.0 is fast, matches the paper, and is presented at CIDR

Scratchpad. Each line points to a task in a nested todo; details live there. Delete a line when its task ships; delete
this file when it is empty.

Read first: `context/website/assets/DeciDB_Paper.pdf`, `operations/todo.md`, `operations/release_workflow.md`. Checks:
`direct_solve/framework/todo.md` § How to work any task in these todo files.

## 1. Quick (parallel: WEB-9 | REL-5)
- [ ] WEB-9 Publish the site without links to the code — operations/todo.md § WEB-9
- [ ] REL-5 Update the Python formatter — operations/todo.md § REL-5

## 2. A faster, simpler executor (one lane)
- [ ] EXE-1 Number variants with the hash table — pipeline/08_execution/todo.md § EXE-1
- [ ] EXE-2 Group a clause's rows in vectors — pipeline/08_execution/todo.md § EXE-2 (needs: EXE-1)
- [ ] EXE-3 Store the model's rows as one matrix — pipeline/06_model_formulation/todo.md § EXE-3
- [ ] EXE-4 Write a native ABS's rows in bulk — pipeline/06_model_formulation/todo.md § EXE-4 (needs: EXE-3)
- [ ] EXE-7 Hand the rows to the solver in one call — pipeline/07_solver/todo.md § EXE-7 (needs: EXE-3)
- [ ] SOL-5 Stop Gurobi near the time limit — pipeline/07_solver/todo.md § SOL-5
- [ ] EXE-6 Decide whether evaluation runs on several threads — pipeline/08_execution/todo.md § EXE-6 (needs: EXE-2)
- [ ] EXE-5 Review the pipeline for steps and code to remove — pipeline/todo.md § EXE-5 (needs: EXE-2, EXE-4, EXE-7)

## 3. Master matches the paper: language (one lane)
- [ ] PAP-1 Accept a decision's type without parentheses — operations/todo.md § PAP-1
- [ ] PAP-2 Accept the paper's key spellings — operations/todo.md § PAP-2 (needs: PAP-1)
- [ ] PAP-5 Accept an expression as a frame's offset and stride — operations/todo.md § PAP-5 (needs: PAP-1)
- [ ] PAP-6 Accept COUNT over decisions — operations/todo.md § PAP-6
- [ ] PAP-3 Say how many constraint instances a NULL omitted — operations/todo.md § PAP-3

## 4. Master matches the paper: everything else (parallel: PAP-7 | PAP-8 | PAP-10)
- [ ] PAP-7 Move DECIDE below a join, or record the gap — operations/todo.md § PAP-7
- [ ] PAP-8 Check the paper's sections 4 and 5 against the code — operations/todo.md § PAP-8 (needs: 2)
- [ ] PAP-10 Commit the results behind the paper's speed figures — operations/todo.md § PAP-10

## 5. Clean up the settings (needs: 3, 4) (one lane)
- [ ] SET-1 Keep four settings, and name them for the user — operations/todo.md § SET-1
- [ ] SET-2 One setting for how a query is answered — operations/todo.md § SET-2 (needs: SET-1)
- [ ] SET-3 Bound a frame by memory, not by a count — operations/todo.md § SET-3

## 6. Pin it (needs: 2, 5) (one lane)
- [ ] PAP-9 Put the paper's queries in the test suite — operations/todo.md § PAP-9
- [ ] PAP-11 Bring the docs to the final paper — operations/todo.md § PAP-11

## 7. Build the release (needs: 6) (one lane)
- [ ] REL-3 Build the draft release — operations/todo.md § REL-3

## 8. The website matches the release (needs: 1, 2, 3, 4, 5) (one lane)
- [ ] WEB-8 Lead the home page with decision-making — operations/todo.md § WEB-8
- [ ] WEB-1 Show the DIAGNOSE relation of the release — operations/todo.md § WEB-1
- [ ] WEB-2 Describe the fourteen problem classes — operations/todo.md § WEB-2
- [ ] WEB-3 Show the language of the release — operations/todo.md § WEB-3
- [ ] WEB-7 Document the settings of the release — operations/todo.md § WEB-7
- [ ] WEB-4 Bring the developer page to the release — operations/todo.md § WEB-4
- [ ] WEB-5 Rebuild the browser engine from the release — operations/todo.md § WEB-5 (needs: REL-3)
- [ ] WEB-6 Build and review the site on the release — operations/todo.md § WEB-6

## 9. Publish (needs: 7, 8) (one lane)
- [ ] REL-4 Publish the release, then the site — operations/todo.md § REL-4
