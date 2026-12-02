#!/usr/bin/env bash
# install_precommit.sh -- install tools/precommit_guard.sh as this clone's
# pre-commit hook. The hook is a thin wrapper that runs the guard from the
# working tree, so later updates to the guard take effect without reinstalling.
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
if [ ! -f "$root/tools/precommit_guard.sh" ]; then
    echo "install_precommit: $root/tools/precommit_guard.sh not found" >&2
    exit 1
fi

# --git-path honours worktrees; refuse if core.hooksPath points elsewhere,
# because .git/hooks would then be silently ignored.
hooks_path="$(git config --get core.hooksPath || true)"
if [ -n "$hooks_path" ]; then
    echo "install_precommit: core.hooksPath is set to '$hooks_path'; add tools/precommit_guard.sh to that hook manually" >&2
    exit 1
fi
hook="$(git rev-parse --git-path hooks/pre-commit)"
case "$hook" in
    /*) ;;
    *) hook="$root/$hook" ;;
esac
mkdir -p "$(dirname "$hook")"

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
exec bash "\$(git rev-parse --show-toplevel)/tools/precommit_guard.sh"
EOF
chmod +x "$hook"
echo "install_precommit: installed $hook"
