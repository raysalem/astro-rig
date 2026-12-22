# Golden screens (visual reference per app)

Part of [GUI-PATH.md](GUI-PATH.md). Rules: [UI-STANDARD.md](UI-STANDARD.md). Tokens: [kit/tokens.css](../kit/tokens.css).

**A golden screen is a real screenshot of the running app that the owner approved once as the visual bar.** No mock-ups, no mood boards: it must be something the app actually renders. The design + flow critic ([SENSE-CRITIC.md](SENSE-CRITIC.md)) compares every new build's frames against it: same density, same hierarchy, same restraint? It is replaced only when the owner approves a better one.

How a slot is filled:
1. The planner proposes one screenshot: the app's best real screen at the owner's main width, light mode, with a one-line reason.
2. The owner approves it once.
3. It is saved in the project's notes as `golden/<app>.png` and listed in a table there: app, polish tier, file, approval date.

If the screen shows personal data, the critic gets the same frame from the seeded test library instead.
