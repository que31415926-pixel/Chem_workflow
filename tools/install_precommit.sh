#!/usr/bin/env bash
# install_precommit.sh -- install tools/precommit_guard.sh as this clone's
# pre-commit hook. The hook is a thin wrapper that runs the guard from the
# working tree, so later updates to the guard take effect without reinstalling.
# Works from any subdirectory of the clone and from linked worktrees.
#
# Usage: tools/install_precommit.sh [--force]
#   --force  replace an existing pre-commit hook that was not installed by
#            this script (the old hook is kept as pre-commit.bak).
# bash 3.2 compatible.
set -euo pipefail

force=0
if [ "${1:-}" = "--force" ]; then
    force=1
elif [ $# -gt 0 ]; then
    echo "usage: $0 [--force]" >&2
    exit 2
fi

root="$(git rev-parse --show-toplevel)"
# git rev-parse --git-path answers relative to the current directory, so work
# from the top level and make the result absolute below.
cd "$root"
if [ ! -f "$root/tools/precommit_guard.sh" ]; then
    echo "install_precommit: $root/tools/precommit_guard.sh not found" >&2
    exit 1
fi

hooks_path="$(git config --get core.hooksPath || true)"
if [ -n "$hooks_path" ]; then
    echo "install_precommit: core.hooksPath is set to '$hooks_path', so git ignores .git/hooks;" \
         "add 'bash \"\$(git rev-parse --show-toplevel)/tools/precommit_guard.sh\"' to the pre-commit hook there," \
         "or unset core.hooksPath and rerun" >&2
    exit 1
fi
hooks_dir="$(git rev-parse --git-path hooks)"
case "$hooks_dir" in
    /*) ;;
    *) hooks_dir="$root/$hooks_dir" ;;
esac
mkdir -p "$hooks_dir"
hooks_dir="$(cd "$hooks_dir" && pwd -P)"
hook="$hooks_dir/pre-commit"

marker="# installed-by: tools/install_precommit.sh"
if [ -e "$hook" ] && ! grep -qF "$marker" "$hook"; then
    if [ "$force" -ne 1 ]; then
        echo "install_precommit: $hook already exists and was not installed by this script; rerun with --force (old hook is kept as pre-commit.bak)" >&2
        exit 1
    fi
    mv "$hook" "$hook.bak"
fi

cat > "$hook" <<EOF
#!/usr/bin/env bash
$marker
set -euo pipefail
guard="\$(git rev-parse --show-toplevel)/tools/precommit_guard.sh"
if [ ! -f "\$guard" ]; then
    # fail closed: e.g. a branch that predates the guard
    echo "pre-commit: \$guard is missing on this branch; commit refused." >&2
    echo "Check the staged files by hand, then use 'git commit --no-verify'." >&2
    exit 1
fi
exec bash "\$guard"
EOF
chmod +x "$hook"
echo "install_precommit: installed $hook"
