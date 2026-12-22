# <Project>: testing

## Run
| Suite | Command | Time | Needs |
|---|---|---|---|
| unit | `<command>` | <~1 min> | <nothing> |

## CI
| Job | Runs | OS | Trigger |
|---|---|---|---|
| dev-notes | `python dev-notes/tools/check.py` | ubuntu | PR, push to main |

## Gaps
- <what no test covers, and why>

## Test sheet (current hand-off only)
Finished sheets move to `docs/archive/TESTING-<date>.md` with their results.

```
<flow diagram of what changed>
```

| Setup | Value |
|---|---|
| URL | <exact URL with port> |
| Version to expect | <name-X.Y.Z-sha, read off the running build> |
| Unlock or sign-in step | <none, or which step needs it> |

| # | Action | Expected | Pass? |
|---|---|---|---|
| 1 | <one action> | <what the screen says> | |

Send back: <what the owner returns, e.g. the Pass? column and one line per fail>

## Human checks (current change, at most 3)
| # | Check (one line, a judgment call, with the recommended answer) | Pass? |
|---|---|---|
