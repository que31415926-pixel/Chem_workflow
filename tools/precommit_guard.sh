#!/usr/bin/env bash
# precommit_guard.sh -- refuse commits that would leak results or secrets into
# this public repository (repo_audit C-ix / D6; MASTER_lessons G-02, K-13).
#
# Scans the files staged for commit (git diff --cached) and rejects:
#   * any file larger than PRECOMMIT_MAX_BYTES (default 50 MB = 52428800 bytes);
#   * ORCA outputs and archives: *.out, *.gbw, *.tgz;
#   * file names containing ledger, settlement, budget-policy, account-proof
#     or cloud.json (budget ledgers, settlement backups, cloud profiles);
#   * contents containing a PEM private-key header or a JSON private-key
#     field (service-account key files).
#
# False positives: list the path or a glob (one per line, # comments allowed)
# in .precommit-allowlist at the repository root. An allowlisted file skips the
# name, extension and content checks; the size limit always applies.
# Bypass once (think twice, the repository is public): git commit --no-verify
#
# Install as a hook with tools/install_precommit.sh.
# Written for bash 3.2 (macOS /bin/bash): no associative arrays, no mapfile,
# no ${var,,}.
set -euo pipefail

max_bytes="${PRECOMMIT_MAX_BYTES:-52428800}"

root="$(git rev-parse --show-toplevel)"
allowlist_file="$root/.precommit-allowlist"

# Content patterns are assembled from pieces so that this script (and any
# document quoting it) does not match its own patterns.
dashes='-----'
pem_re="${dashes}BEGIN ([A-Z0-9]+ )*PRIVATE KEY${dashes}"
quote='"'
key_field="private""_key"
json_key_re="${quote}${key_field}${quote}[[:space:]]*:"

allow_patterns=()
if [ -f "$allowlist_file" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
        # strip CR (files edited on Windows) and surrounding whitespace
        line="${line%$'\r'}"
        line="${line#"${line%%[![:space:]]*}"}"
        line="${line%"${line##*[![:space:]]}"}"
        case "$line" in
            ''|'#'*) continue ;;
        esac
        allow_patterns+=("$line")
    done < "$allowlist_file"
fi

is_allowed() {
    local path="$1" pattern
    # "${arr[@]+...}" keeps bash 3.2 quiet under set -u when the array is empty
    for pattern in ${allow_patterns[@]+"${allow_patterns[@]}"}; do
        # shellcheck disable=SC2254  # unquoted on purpose: glob match
        case "$path" in
            $pattern) return 0 ;;
        esac
    done
    return 1
}

violations=0
report() {
    printf 'precommit_guard: REJECT %s -- %s\n' "$1" "$2" >&2
    violations=$((violations + 1))
}

while IFS= read -r -d '' path; do
    # Size of the staged blob, not of the working-tree copy.
    size="$(git cat-file -s ":$path" 2>/dev/null || echo 0)"
    if [ "$size" -gt "$max_bytes" ]; then
        report "$path" "staged size $size bytes exceeds limit $max_bytes bytes"
        continue
    fi

    if is_allowed "$path"; then
        continue
    fi

    base="$(basename "$path" | tr '[:upper:]' '[:lower:]')"
    case "$base" in
        *.out|*.gbw|*.tgz)
            report "$path" "computation output/archive (*.out, *.gbw, *.tgz) must not be committed"
            continue ;;
    esac
    case "$base" in
        *ledger*|*settlement*|*budget-policy*|*account-proof*|*cloud.json)
            report "$path" "file name looks like a budget ledger, settlement, account proof or cloud profile"
            continue ;;
    esac

    # Content scan of the staged blob (symlinks and submodules are skipped).
    mode="$(git ls-files -s -- "$path" | awk '{print $1; exit}')"
    case "$mode" in
        100644|100755) ;;
        *) continue ;;
    esac
    # Process substitution instead of a pipe: with pipefail, grep -q exiting
    # early would SIGPIPE git cat-file and turn a match into a failure.
    if LC_ALL=C grep -aqE -e "$pem_re" < <(git cat-file blob ":$path"); then
        report "$path" "contains a private-key header"
        continue
    fi
    if LC_ALL=C grep -aqE -e "$json_key_re" < <(git cat-file blob ":$path"); then
        report "$path" "contains a JSON private-key field"
        continue
    fi
done < <(git diff --cached --name-only --diff-filter=ACMR -z)

if [ "$violations" -gt 0 ]; then
    {
        printf 'precommit_guard: %d file(s) rejected; nothing was committed.\n' "$violations"
        printf 'Results belong in runs/, private/ or the private results repository.\n'
        printf 'For a false positive add the path (or a glob) to .precommit-allowlist.\n'
    } >&2
    exit 1
fi
exit 0
