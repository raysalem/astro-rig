# LESSONS.md: development lessons learned

Read before planning any feature, and again before any hand-off. Each lesson is a rule, why it exists (what went wrong), and how to apply it. Newest first within each group. Add a lesson only when a real session paid for it; keep project names and personal data out.

## Purpose first

**L18. Fix the data model before the screen that shows it.**
Why: a filter panel mixed four kinds of tags because three kinds lived in one table and the kind was worked out at read time. A tidy new panel over that pool would only have hidden the mixing.
Apply: when a UI mixes concepts, first trace where each concept is stored and who decides its kind. Land the server rule and its tests first, then build the screen on kind-strict keys.

**L19. Show the current state as a tree before proposing a change.**
Why: the owner had to ask "first present current" before a redesign could be discussed; proposals without the as-is map read as noise.
Apply: start a design discussion with the existing structure (tabs, sections, controls, and which data each one reads), marked with where concepts collide. Then the proposal, as a second tree.

**L1. Draw the user's flow, then the system's flow, before building any input.**
Why: a tool whose only goal was "name what is in the photo" grew several days of setup screens for time, site, offsets and cameras. A two-column flow diagram (user steps | system steps) showed the whole job was "pick folder, press Solve, look", and that time and place mattered only for one small branch.
Apply: before adding a setting, step or screen, put it on the flow diagram. If it is not on the user's main path, it is optional, closed by default, and asked for only where the branch needs it.

**L2. Ask "what does this input actually change?" and write the answer down.**
Why: the team treated capture time and location as core inputs. They never affect the main computation (pattern matching against a fixed catalog) and only matter for a few moving objects. Effort and UI went to the wrong place.
Apply: for every input, state in the plan which outputs it changes. An input that changes nothing on the main path never blocks the main path and is never asked up front.

**L3. When the owner says "step back" or "what is our goal", stop all running work first.**
Why: agents kept building a design the owner had already doubted; partial work had to be thrown away.
Apply: stop background agents, state the goal in three lines and the flow diagram, get the owner's yes, then resume. Discard stopped partial work cleanly (it lives in its own worktree, so nothing leaks).

## One term, one meaning

**L4. Never fold two different quantities into one number.**
Why: an object's "confidence" was multiplied by the whole result's fit quality, so a plainly visible bright star read 92 instead of 100; the owner could not trust any number.
Apply: name each quantity by what it measures (e.g. "solve accuracy" for the whole result, "confidence = how visible this object is"), show them separately, and write the rule into the docs and the code header so later agents keep it.

**L5. One word per meaning in the UI and the API.**
Why: two different "Grade" values (solve quality and photo sharpness) appeared under one label, so two very different photos both showed "C". A field named `time_offset` (a clock correction) reads like a UTC zone offset to every other tool.
Apply: before naming a field or label, search the domain's standard vocabulary (EXIF, XMP, etc.) for collisions. Rename while it is cheap.

## Data and scope

**L20. Store a classification; never derive it from state that can change.**
Why: whether a tag belonged to an add-on was decided by "is that add-on installed right now". With add-ons off or removed, its tags silently turned into the user's own tags. A rename that selected rows by name only also renamed rows of another kind with the same name.
Apply: persist ownership or kind when the row is written, give every reader one shared rule for it, and scope every bulk edit (rename, merge, delete) to the source's kind. Test with the owner absent and with a name shared by two kinds.

**L21. A swallowed error that feeds a write is data loss.**
Why: a lookup returned empty values on any exception; a backfill then upserted those empties over good cached names and reported them as filled. The next run could not repair what was lost.
Apply: let failures raise. Never write an empty value over an existing one, and never count it as done. Add a test that makes the dependency fail and checks the old value survives.

**L6. A shared setting must only apply to the items it describes.**
Why: one clock offset fitted from one camera's photo was applied to a folder holding six cameras over six nights; every other photo got a wrong time.
Apply: record what a shared value was derived from (camera, night, place) and apply it only to matching items. Warn when a container mixes sources.

**L7. Label every inferred value with its source; never present a guess as a measurement.**
Why: a "-9h41m camera clock error" was really the PC's time zone standing in for a missing zone (9 h) plus fit noise. It was then saved and applied.
Apply: every derived value carries where it came from ("from the PC zone", "from the photo GPS", "you set it"). A value resting on a guess is shown but never auto-applied.

**L8. Keep the original next to the correction; never overwrite source data.**
Why: users correct capture times; once the camera's own value is gone, later errors cannot be diagnosed or undone.
Apply: store the source value once, at the first correction, beside the corrected one; show both; derive the difference on read.

**L9. Make the storage model match how users organize, and support both levels.**
Why: users keep one outing per folder, or mix many in one folder. A folder-only or file-only model fails one of them.
Apply: one human-readable file per folder for what is common, optional per-item files or sections for exceptions, one documented precedence rule, and the rule shown per item ("from your file", "camera + folder offset").

**L10. Test data must look like real usage.**
Why: a test folder mixing nine unrelated photos from six cameras both hid bugs and created false ones, and confused the owner about what a folder means.
Apply: keep fixtures shaped like the real use (one outing per folder) plus one deliberately mixed fixture to test the warning path; name fixture folders by what they hold.

## Hand-off and testing

**L22. Run each test suite with the project's own runner.**
Why: calling the test framework directly skipped the project's setup and reported 364 failing files; the project's runner passed all of them. Time was nearly spent chasing a non-problem.
Apply: use the command the project's scripts or docs name (for example `npm test`), and read the repo's notes before trusting a red run. Trust the compiler over the editor too: IDE diagnostics can be stale; rerun the type check before acting.

**L23. Agents sharing one working tree stage files by path.**
Why: two agents committed in the same worktree at once; a broad `git add -A` would have swept one agent's half-done files into the other's commit.
Apply: prefer one worktree per agent. If they must share, tell each which files the other owns, and stage only explicit paths (never `add -A`, `add .` or `commit -a`).

**L24. Make sure the test data can exercise every step on the test sheet.**
Why: a test step for searching places ran on a library copy where no photo had a location, so it could only ever show "nothing found".
Apply: before writing a manual step, query the test copy for the data it needs. If it is missing, make the step create it (set one value, save one place), or seed the fixture.

**L25. "Is everything in this build?" gets a list per branch, checked two ways.**
Why: commit counts said work was missing that had in fact been merged under different commit ids, and the reverse.
Apply: for each branch, check ancestry and patch identity (`git merge-base --is-ancestor`, `git cherry`), then confirm doubtful ones by content. Report included, missing and superseded per branch, in the owner's words.

**L26. A shared test sheet may hold another session's section.**
Why: one current test sheet is the rule, but two features were staged the same day by two sessions.
Apply: replace or archive only your own section. Leave another session's active section in place and say so.

**L11. Never hand over anything you have not seen running.**
Why: links to servers that had been stopped, and builds whose header did not match the commit, wasted the owner's time.
Apply: restart, read the version id off the running page, quote it first, and confirm the port answers right before the hand-off message.

**L12. Automated GUI checks must use isolated state.**
Why: a test run wrote into the real app's recent-folders database for a minute before switching to a copy; another run could not start because the owner's open tab held a one-tab lock.
Apply: point every state path (DB, ledger, config home) at a temp copy through environment variables before the first start; when a lock is held by a human, stop and report, never work around it.

**L13. Watch disk space before long or parallel runs.**
Why: parallel test suites filled the system drive to 0 bytes and stopped a build halfway.
Apply: put test temp directories (`--basetemp`), data copies and golden copies on a data drive; check free space before starting; clean up your own temp when done, and never delete another session's files.

**L14. Independent reviews from two different models before anything leaves the machine.**
Why: two reviewers found different real issues (a swallowed error that could erase data in an export, an ambiguous field name, scope creep into a shared rule) that the author's own reviewer had passed.
Apply: for any change headed to a shared or upstream branch, run two independent read-only reviews, verify each finding against the code, and fix or record each one before pushing further.

**L15. During development, one language only.**
Why: maintaining nine translations on every string change cost time and produced stale, low-quality text.
Apply: new strings in the source language only, listed in a pending file; translate once per release in one reviewed pass.

## Working with the owner

**L27. Two reviewers disagree: pick, say why, ask once.**
Why: two model reviews agreed on direction but split on four placements; listing both sides would have handed the owner four low-level questions.
Apply: show the shared verdict, then each difference with the pick and a one-line reason, and ask one yes/no on the combined result. Real bugs the reviews found go first in the fix order.

**L16. Decide low-level questions; bring the owner direction-level choices only.**
Why: a stream of small questions cost more of the owner's time than the work.
Apply: take the reasonable default, say "Chose X because Y" in one line, and ask at most one question per report, with a recommendation.

**L17. Start every reply with the state: ready (what to do) or hold (why, when).**
Why: long status reports hid whether the owner had anything to do.
Apply: first line HOLD or READY, then just enough context to act, then one next step.
