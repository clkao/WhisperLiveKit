# DETACH.md — why this workflow lives off WhisperLiveKit's main branch

This workflow is **detached**: its spec and state live in one repo
(`.spacedock/repo/`) that is separate from the WhisperLiveKit code repo, while
dispatched code worktrees still land in WhisperLiveKit. This file records why
the layout is shaped the way it is — adapted from the Cargento detached
split-root (`~/git/spacedock-research/cargento/.spacedock/repo/DETACH.md`).

## Layout

```
WhisperLiveKit/                           ← git repo, branch main (the code)
├── .git/info/exclude                      ← contains: .spacedock/  and  .worktrees/
├── .worktrees/                            ← where dispatched worktrees land (excluded)
└── .spacedock/                            ← excluded from main; NOT a git repo
    ├── dev/                               ← development workflow dir; real dir, NOT a git repo
    │   ├── README.md   → ../repo/README.md   (symlink)
    │   ├── _mods      → ../repo/_mods       (symlink)
    │   └── .spacedock-state/                ← git worktree of repo, branch dev-state
    │       └── *.md                         (task files)
    └── repo/                              ← THE one git repo
        ├── .git/
        ├── README.md                        (on branch main — the dev spec)
        ├── _mods/pr-merge.md                 (on branch main)
        └── DETACH.md                         (on branch main — this file)
```

One git repo (`.spacedock/repo/`), two branches, one object store:
- **`main`** — the workflow spec: `README.md`, `_mods/`, `DETACH.md`, and
  `setup.sh`.
- **`dev-state`** (orphan, declared via `state-branch: dev-state` in the README
  frontmatter) — the entity state, checked out as a linked worktree at
  `dev/.spacedock-state`.

## Remote shape

The code repo's `origin` is `QuentinFuxa/WhisperLiveKit` (upstream). The spec
and state branches need a push target CL controls — add a `fork` remote
pointing at CL's WhisperLiveKit fork, and push the spec/state branches there.
This simulates an outside-contributor shape: the workflow specs and state
ledgers are independent branches on the fork; a contributor clones the spec,
then checks out `dev-state` separately. `state ready` and `state commit` pull
and push the branch declared by the workflow.

## Why separate branches (not inline)

The spec (`README.md` + `_mods`) and the entity state are on **separate
branches** in the same repo. This is load-bearing for the detached shape:
inline mode would put entity files beside the README on one branch, and
`state commit` would resolve the worktree git root to WhisperLiveKit (via the
`FindGitRoot` climb) and commit entity files to **WhisperLiveKit's `main`** —
the churn this layout exists to avoid.

Split-root solves it: entity state lives on an orphan branch, checked out as a
worktree at `dev/.spacedock-state`. State commits land in `.spacedock/repo/`'s
object store on the orphan branch — not in WhisperLiveKit. The orphan branch
(no common ancestor with `main`) keeps the state tree disjoint from the spec
tree.

## The two hard constraints

1. **`state:` cannot use `..`.** `status.ClassifyState` rejects any `state:`
   path with a `..` segment. So the state checkout must be a relative path
   **under** the workflow dir. The state worktree sits at
   `dev/.spacedock-state`, under the workflow dir `dev/`, so
   `state: .spacedock-state` is valid.

2. **No `.git` on the `FindGitRoot` climb path from the workflow dir to
   WhisperLiveKit.** `FindGitRoot(workflowDir)` walks up stat-ing `d/.git` at
   each level and returns the first hit; it does **not** resolve symlinks.
   `dispatch build`/`stamp` derive the worktree git root from
   `FindGitRoot(workflowDir)`, so worktrees land wherever that climb stops. For
   worktrees to land in WhisperLiveKit, the climb from
   `WhisperLiveKit/.spacedock/dev` must hit `WhisperLiveKit/.git` first. So
   `.spacedock/dev/` is a real dir, not a git repo, and `.spacedock/` is not a
   git repo either. `.spacedock/repo/.git` exists but is not on the climb path.

## The symlink trick

The workflow spec must be readable at `.spacedock/dev/README.md` for discovery,
but `.spacedock/dev/` cannot be a git repo (constraint 2). So `dev/README.md`
and `dev/_mods` are **symlinks** into `repo/`. Discovery reads `README.md`
(follows the file symlink); the spec is version-controlled in `repo/` on
`main`; and because symlinks are not resolved by `FindGitRoot`, the climb
still stops at WhisperLiveKit.

## Why `info/exclude` not `.gitignore`

Discovery prunes tracked-`.gitignore` patterns but does **not** prune
`.git/info/exclude`, and it does not skip untracked directories. So
`.spacedock/` and `.worktrees/` go in `WhisperLiveKit/.git/info/exclude`: they
stay off `main` (zero churn) while remaining visible to the FO's
`status --boot` auto-discovery from the WhisperLiveKit root.

## Resuming this layout (outside-contributor simulation)

`.spacedock/repo/` is untracked from WhisperLiveKit's `main` (via
`info/exclude`), so a fresh clone has neither the spec nor the state. To
rebuild on a fresh clone:

1. Recreate `.git/info/exclude` entries: `.spacedock/` and `.worktrees/`.
2. Clone the spec branch:
   `git clone -b main <fork-url> .spacedock/repo`
3. Create the workflow dir with symlinks:
   `mkdir -p .spacedock/dev && ln -s ../repo/README.md .spacedock/dev/README.md && ln -s ../repo/_mods .spacedock/dev/_mods`
4. Fetch the state branch and add it as a linked worktree:
   `git -C .spacedock/repo fetch origin dev-state && git -C .spacedock/repo worktree add ../dev/.spacedock-state dev-state`

The binary's `state init` fetches from the workflow dir's repo on the *default*
state branch name (`spacedock-state/<basename>`), not the README-declared
`state-branch: dev-state`. So it fails on a fresh clone unless you manually
fetch `dev-state` and add the worktree (the overlay-contribution sprint DoD-3
gap; same as Cargento). The manual `fetch origin dev-state` in step 4 works
around it.
