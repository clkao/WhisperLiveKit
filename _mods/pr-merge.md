# pr-merge mod

The `pr-merge` mod handles the PR lifecycle at the `done` stage. A task's PR
is tracked on its `pr` frontmatter field, not as a stage — `pending_merge` and
`awaiting_merge` are not stages (the dev template's pr-merge framing).

When a task reaches `done`, the mod:
1. Opens a PR from the task's worktree branch to `QuentinFuxa/WhisperLiveKit:main`
   (upstream). The fork remote (CL's `WhisperLiveKit` fork) is the push target;
   the PR opens against upstream.
2. Sets the task's `pr` field to the PR URL.
3. Merges on approval (the captain approves the PR; the mod merges and lands
   the worktree branch onto `main`).

## Remote setup (one-time)

The code repo's `origin` is `QuentinFuxa/WhisperLiveKit` (upstream, read-mostly).
Add a `fork` remote pointing at CL's fork for pushing feature branches:

```
git remote add fork https://github.com/<cl-fork>/WhisperLiveKit.git
```

Worktree branches push to `fork`; PRs open against `origin`.
