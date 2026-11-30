# Work queue: take in the test-suite redesign

Scratchpad. Each line points to a task in a nested todo; details live there. Delete a line when its task ships; delete
this file when it is empty.

Read first: testing/todo.md, testing/README.md, the branch's context/docs/testing/design.md. Checks:
direct_solve/framework/todo.md § How to work any task.

## 1. Push master (one lane)
- [ ] INT-1 Push master — testing/todo.md § INT-1

## 2. Verify the branch against its base (parallel: INT-2, INT-3 | INT-7; then INT-4, INT-5, INT-6 one at a time)
- [ ] INT-2 Every base test exists with its outcome — testing/todo.md § INT-2
- [ ] INT-3 Every moved test checks what it checked — testing/todo.md § INT-3 (needs: INT-2)
- [ ] INT-7 Independent review of the test kit — testing/todo.md § INT-7
- [ ] INT-4 The same queries reach DeciDB — testing/todo.md § INT-4
- [ ] INT-5 No branch arm lost — testing/todo.md § INT-5
- [ ] INT-6 Planted product bugs caught as on the base — testing/todo.md § INT-6

## 3. Owner decision (needs: 2)
- [ ] INT-8 Take the branch in or send it back — testing/todo.md § INT-8

## 4. Combine (one lane; needs: 1, 3)
- [ ] INT-9 Merge master into the branch — testing/todo.md § INT-9
- [ ] INT-10 Our new tests join the branch's checks — testing/todo.md § INT-10 (needs: INT-9)
- [ ] INT-11 HiGHS shared squares in the capability table — testing/todo.md § INT-11 (needs: INT-9)
- [ ] INT-12 The combined tree keeps master's tests — testing/todo.md § INT-12 (needs: INT-10, INT-11)

## 5. Docs and cleanup (one lane; needs: 4)
- [ ] INT-14 The branch's product-doc edits match the code — testing/todo.md § INT-14
- [ ] INT-15 The branch's follow-ups filed or dropped — testing/todo.md § INT-15
- [ ] INT-16 The migration tooling goes — testing/todo.md § INT-16
- [ ] INT-13 Testing docs hold the current suite only — testing/todo.md § INT-13
- [ ] INT-17 Working rules follow the new suite — testing/todo.md § INT-17

## 6. Land (needs: 5)
- [ ] INT-18 Land on master — testing/todo.md § INT-18
