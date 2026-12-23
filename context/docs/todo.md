# Work queue: release 1.1.0

Delete a line when it is done; delete this file when it is empty. The details of each step are in
[operations/todo.md](operations/todo.md).

## 1. Finalise the website
- [ ] Rebuild the browser engine as 1.1.0, so Run works
- [ ] Build the pages, run every query on them, and check Safari, Firefox, the keyboard menu and a phone's width
- [ ] The owner and Azza read the home page
- [ ] Commit the site last, and do not push it

## 2. Run the release workflow
- [ ] Run every test on the commit to release, and write the release notes
- [ ] The owner pushes everything except the site
- [ ] The owner runs **DeciDB Release Build** and the wheels to TestPyPI; try the results

## 3. Publish and push
- [ ] The owner publishes the draft release, which puts `pip install decidb` on 1.1.0
- [ ] The owner pushes the site, which makes it live
