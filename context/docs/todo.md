# Work queue: 1.1.0 is fast, matches the paper, and is presented at CIDR

Scratchpad. Each line points to a task in a nested todo; details live there. Delete a line when its task ships; delete
this file when it is empty.

Read first: `context/website/assets/DeciDB_Paper.pdf`, `operations/todo.md`, `operations/release_workflow.md`. Checks:
`direct_solve/framework/todo.md` § How to work any task in these todo files.

## 7. The website matches the release (one lane)
- [ ] WEB-8 Lead the home page with decision-making — operations/todo.md § WEB-8

## 8. Build the release (needs: 7) (one lane)
- [ ] REL-3 Build the draft release — operations/todo.md § REL-3

## 9. Build the site on the release (needs: 8) (one lane)
- [ ] WEB-5 Rebuild the browser engine from the release — operations/todo.md § WEB-5
- [ ] WEB-6 Build and review the site on the release — operations/todo.md § WEB-6

## 10. Publish (needs: 9) (one lane)
- [ ] REL-4 Publish the release, then the site — operations/todo.md § REL-4
