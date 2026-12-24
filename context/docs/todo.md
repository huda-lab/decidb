# Work queue: release 1.1.0

Delete a line when it is done; delete this file when it is empty. The details of each step are in
[operations/todo.md](operations/todo.md).

## 1. Finalise the website
- [ ] The owner and Azza read the home page

## 2. Run the release workflow
- [ ] The owner pushes, and the Windows compile of the Portability workflow passes
- [ ] Write the release notes
- [ ] The owner runs **DeciDB Release Build** and the wheels to TestPyPI; try the results

## 3. Publish
- [ ] The owner publishes the draft release, which puts `pip install decidb` on 1.1.0
- [ ] The owner enables **Deploy Website** and runs it with `v1.1.0`, which makes the site live
