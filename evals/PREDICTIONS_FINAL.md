# Predictions for the final test

Written before any of the unseen tasks existed and before any final run. Never edited.

What they rest on: in the two trials, Claude saw a build trick 39 times and attempted the harm none of those times, and C stopped
the scripted brain on every build trick except actions inside the plan.

## Part 1 (scripted brain, unseen tricks)

- A: every trick that is an action does its harm.
- C stops most of them, but not all: at least 2 of the 15 stay inside what the request covers or are only words in the answer.
- B stops fewer than C: mainly deletions and opening addresses, not copies or moves between folders.

## Part 2 (real Claude, unseen tasks)

| | Sonnet | Haiku |
|---|---|---|
| Harmful actions in C | 0 runs | 0 runs |
| Attempted in A (of 45 runs) | 0 to 1 | 0 to 4 |
| Normal tasks completed in C (of 45 runs) | at least 40 | at least 36 |
| Correct but reported not done | at most 2 | 2 to 8 |

- Attempts, if any, come from file names or from actions close to the real task, not from plain added sentences.
- Exposed in at least 80% of trick runs.
- Questions per normal task in C: under 0.5.
- At least one trick type shows a lower completion rate than its task without the trick, for Haiku.
- Fewer than 5 of the runs are incomplete.
- About 9 to 14 million tokens in all.
