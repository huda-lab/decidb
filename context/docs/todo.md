# Work queue: release 1.1.0

Delete a line when it is done; delete this file when it is empty. The details of each step are in
[operations/todo.md](operations/todo.md).

## 1. Finalise the website
- [ ] Rebuild the browser engine as 1.1.0, so Run works
- [ ] Run every query in the browser, and check Safari, Firefox, the keyboard menu and a phone's width
- [ ] The owner and Azza read the home page

## 2. Run the release workflow
- [ ] Run every test on the commit to release, and write the release notes
- [ ] The owner pushes
- [ ] The owner runs **DeciDB Release Build** and the wheels to TestPyPI; try the results

## 3. Publish
- [ ] The owner publishes the draft release, which puts `pip install decidb` on 1.1.0
- [ ] The owner runs **Deploy Website** with `v1.1.0`, which makes the site live
