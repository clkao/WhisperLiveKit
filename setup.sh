#!/bin/sh
# setup.sh — bootstrap the detached Spacedock workflow for WhisperLiveKit on a fresh clone.
#
# Run from the WhisperLiveKit code clone root. Idempotent: safe to re-run.
# The workflow spec and entity state live on a fork (CL's WhisperLiveKit fork),
# on two branches: main (spec) and dev-state (entity state, orphan).
# See DETACH.md for why the layout is shaped this way.
set -e

# The fork that holds the workflow spec + state branches. Set WLK_FORK to your
# fork URL before running, or edit this line.
WLK_FORK="${WLK_FORK:-https://github.com/clkao/WhisperLiveKit}"
DEV_WORKFLOW_DIR=.spacedock/dev
REPO=.spacedock/repo

# 1. Keep .spacedock/ and .worktrees/ off main (info/exclude, not .gitignore).
EX=.git/info/exclude
grep -qxF '.spacedock/' "$EX" 2>/dev/null || echo '.spacedock/' >> "$EX"
grep -qxF '.worktrees/' "$EX" 2>/dev/null || echo '.worktrees/' >> "$EX"

# 2. Clone the spec branch into .spacedock/repo (skip if already present).
if [ ! -d "$REPO/.git" ]; then
  echo ">> cloning spacedock-workflow from $WLK_FORK -> $REPO"
  git clone -q "$WLK_FORK" "$REPO"
  git -C "$REPO" checkout -q main
else
  echo ">> $REPO already present; fetching latest spec"
  git -C "$REPO" fetch -q origin main
  git -C "$REPO" checkout -q main
  git -C "$REPO" pull -q --ff-only origin main 2>/dev/null || true
fi

# 3. Symlink the spec into the workflow dir (FindGitRoot climbs past symlinks to
#    WhisperLiveKit, so worktrees land in the code repo — see DETACH.md constraint 2).
mkdir -p "$DEV_WORKFLOW_DIR"
ln -sf ../repo/README.md "$DEV_WORKFLOW_DIR/README.md"
ln -sf ../repo/_mods "$DEV_WORKFLOW_DIR/_mods"

# 4. Fetch the state branch and check it out as a linked worktree at
#    dev/.spacedock-state (the README declares state-branch: dev-state).
git -C "$REPO" fetch -q "$WLK_FORK" dev-state 2>/dev/null || true
if [ ! -d "$DEV_WORKFLOW_DIR/.spacedock-state" ]; then
  if git -C "$REPO" rev-parse -q --verify "origin/dev-state" >/dev/null; then
    git -C "$REPO" worktree add -B dev-state "$DEV_WORKFLOW_DIR/.spacedock-state" "origin/dev-state"
  else
    # first run: create the empty orphan branch locally
    git -C "$REPO" worktree add --detach "$DEV_WORKFLOW_DIR/.spacedock-state"
    git -C "$DEV_WORKFLOW_DIR/.spacedock-state" checkout -q --orphan dev-state
    git -C "$DEV_WORKFLOW_DIR/.spacedock-state" rm -rf --quiet . 2>/dev/null || true
    : > "$DEV_WORKFLOW_DIR/.spacedock-state/.gitkeep"
    git -C "$DEV_WORKFLOW_DIR/.spacedock-state" add .gitkeep
    git -C "$DEV_WORKFLOW_DIR/.spacedock-state" commit -qm "init dev-state (orphan)"
  fi
else
  git -C "$DEV_WORKFLOW_DIR/.spacedock-state" fetch -q "$WLK_FORK" dev-state 2>/dev/null || true
  git -C "$DEV_WORKFLOW_DIR/.spacedock-state" pull -q --rebase "$WLK_FORK" dev-state 2>/dev/null || true
fi

# 5. Converge state (pull peers' entity commits into the worktree).
echo ">> spacedock state ready --workflow-dir $DEV_WORKFLOW_DIR"
"${SPACEDOCK_BIN:-spacedock}" state ready --workflow-dir "$DEV_WORKFLOW_DIR"

echo
echo "Done. Discover with: spacedock status --workflow-dir $DEV_WORKFLOW_DIR"
