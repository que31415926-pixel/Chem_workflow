#!/usr/bin/env bash
# precommit_guard.sh -- refuse commits that would leak results or secrets into
# this public repository (repo_audit C-ix / D6; MASTER_lessons G-02, K-13).
#
# Usage:
#   precommit_guard.sh                    scan the files staged for commit
#                                         (pre-commit hook mode)
#   precommit_guard.sh --range BASE..HEAD scan every file added, modified or
#                                         type-changed by each commit in
#                                         merge-base(BASE,HEAD)..HEAD
#                                         (CI / pull-request mode; BASE may be
#                                         the all-zero sha = scan all of HEAD)
#
# A blob is rejected when it
#   * is larger than PRECOMMIT_MAX_BYTES (default 50 MB = 52428800 bytes);
#   * is named *.out, *.gbw or *.tgz (case-insensitive);
#   * has a name containing ledger, settlement, budget-policy, account-proof or
#     cloud.json (case-insensitive);
#   * contains a PEM/PGP private-key block header, a JSON private-key field or
#     a token (GitHub ghp_/gho_/ghu_/ghs_/ghr_/github_pat_, AWS AKIA, Google
#     AIza, Slack xox?-);
#   * contains an ORCA output signature (the program banner or the normal
#     termination line), whatever its extension, unless it is a marked
#     synthetic fixture or code covered by an orca: allowlist entry (below).
# Fail closed: a blob that cannot be read is a rejection, and any git error
# while listing files aborts with exit status 2.
#
# Allowlist: .precommit-allowlist at the repository root, one glob per line
# (* also matches /), # comments allowed.
#   <glob>        exempt from the name, extension and all content checks;
#   orca:<glob>   exempt from the ORCA-signature check only; meant for parser
#                 source code (.py, README, Dockerfile, ...). It does NOT apply
#                 to text-log files (*.log *.txt *.out *.dat *.err *.stdout
#                 *.stderr, case-insensitive): a real log copied into a fixture
#                 directory must not pass because of its path.
# Synthetic ORCA-style test logs are exempt from the ORCA-signature check only
# when their FIRST line contains the marker SYNTHETIC-ORCA-FIXTURE. Key, token,
# name and size checks still apply to them.
# The size limit always applies. The allowlist that counts is the one being
# committed: the staged copy in hook mode, HEAD's copy in --range mode (an
# unstaged edit has no effect); a change to it is reported as a warning so
# that reviewers see it.
# Bypass once (think twice, the repository is public): git commit --no-verify
#
# Install as a hook with tools/install_precommit.sh.
# Written for bash 3.2 (macOS /bin/bash): no associative arrays, no mapfile,
# no ${var,,}, no [[ =~ ]].
set -euo pipefail

max_bytes="${PRECOMMIT_MAX_BYTES:-52428800}"
zero_sha="0000000000000000000000000000000000000000"

die() {
    printf 'precommit_guard: ERROR %s\n' "$1" >&2
    exit 2
}

mode="staged"
range=""
if [ $# -gt 0 ]; then
    if [ "$1" = "--range" ] && [ $# -eq 2 ]; then
        mode="range"
        range="$2"
    else
        echo "usage: $0 [--range BASE..HEAD]" >&2
        exit 2
    fi
fi

root="$(git rev-parse --show-toplevel)" || die "not inside a git work tree"
cd "$root"
empty_tree="$(git hash-object -t tree /dev/null)" || die "cannot compute the empty tree"

tmpdir="$(mktemp -d "${TMPDIR:-/tmp}/precommit_guard.XXXXXX")" || die "cannot create a temporary directory"
trap 'rm -rf "$tmpdir"' EXIT
blob="$tmpdir/blob"
listing="$tmpdir/listing"
allowlist_copy="$tmpdir/allowlist"

# --- patterns, assembled from pieces so that this script and documents that
# quote it do not match their own patterns ---------------------------------
dashes='-----'
pem_re="${dashes}BEGIN ([A-Z0-9]+ )*PRIVATE KEY( BLOCK)?${dashes}"
quote='"'
json_key_re="${quote}private""_key${quote}[[:space:]]*:"
gh="g""h"
token_re="(${gh}[pousr]_[A-Za-z0-9]{36}|git""hub_pat_[A-Za-z0-9_]{20,}|AK""IA[0-9A-Z]{16}|AI""za[0-9A-Za-z_-]{35}|xo""x[baprs]-[0-9A-Za-z-]{10,})"
sp='[[:space:]]+'
orca_banner_re="\\*${sp}O${sp}R${sp}C${sp}A${sp}\\*"
orca_end_re="OR""CA TERMINATED${sp}NORMALLY"
fixture_marker="SYNTHETIC-ORCA-FIXTURE"
first_line="$tmpdir/first_line"

# --- allowlist -------------------------------------------------------------
allow_all=()
allow_orca=()

load_allowlist() {
    # load_allowlist OBJECT  (":path" = staged copy, "rev:path" = committed copy;
    # the path is fixed, so the "<rev>:<path>" form is safe here)
    local cr line
    cr="$(printf '\r')"
    : > "$allowlist_copy"
    if git cat-file -e "$1" 2>/dev/null; then
        git cat-file blob "$1" > "$allowlist_copy" || die "cannot read allowlist $1"
    fi
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line%"$cr"}"
        line="${line#"${line%%[![:space:]]*}"}"
        line="${line%"${line##*[![:space:]]}"}"
        case "$line" in
            ''|'#'*) continue ;;
            orca:*) allow_orca+=("${line#orca:}") ;;
            *) allow_all+=("$line") ;;
        esac
    done < "$allowlist_copy"
}

matches_any() {
    # matches_any PATH PATTERN... ; unquoted $pattern on purpose: glob match
    local path="$1" pattern
    shift
    for pattern in "$@"; do
        # shellcheck disable=SC2254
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

# content_has REGEX -> 0 match, 1 no match; a grep error is fatal (fail closed)
content_has() {
    local rc=0
    LC_ALL=C grep -aqE -e "$1" "$blob" || rc=$?
    if [ "$rc" -gt 1 ]; then
        die "grep failed while scanning a blob"
    fi
    return "$rc"
}

# orca_exempt PATH LOWERCASE_BASENAME (blob already in $blob)
# 0 = skip the ORCA-signature check for this blob
orca_exempt() {
    local path="$1" base="$2" rc=0
    head -n 1 "$blob" > "$first_line" || die "cannot read the first line of a blob"
    LC_ALL=C grep -aqF -e "$fixture_marker" "$first_line" || rc=$?
    if [ "$rc" -eq 0 ]; then
        return 0
    elif [ "$rc" -gt 1 ]; then
        die "grep failed while checking the fixture marker"
    fi
    case "$base" in
        *.log|*.txt|*.out|*.dat|*.err|*.stdout|*.stderr) return 1 ;;
    esac
    matches_any "$path" ${allow_orca[@]+"${allow_orca[@]}"}
}

# check_entry NEW_MODE NEW_SHA PATH LABEL
check_entry() {
    local nmode="$1" nsha="$2" path="$3" label="$4" size base
    case "$nmode" in
        160000) return 0 ;;   # submodule gitlink: no blob in this repository
    esac
    # Read by object id, never by "<rev>:<path>": a path such as "0:key" would
    # otherwise be parsed as a stage number.
    if ! size="$(git cat-file -s "$nsha" 2>/dev/null)"; then
        report "$label" "cannot read blob $nsha (fail closed)"
        return 0
    fi
    case "$size" in
        ''|*[!0-9]*) report "$label" "unreadable blob size (fail closed)"; return 0 ;;
    esac
    if [ "$size" -gt "$max_bytes" ]; then
        report "$label" "size $size bytes exceeds limit $max_bytes bytes"
        return 0
    fi
    if matches_any "$path" ${allow_all[@]+"${allow_all[@]}"}; then
        return 0
    fi
    base="$(printf '%s' "${path##*/}" | tr '[:upper:]' '[:lower:]')"
    case "$base" in
        *.out|*.gbw|*.tgz)
            report "$label" "computation output/archive (*.out, *.gbw, *.tgz) must not be committed"
            return 0 ;;
    esac
    case "$base" in
        *ledger*|*settlement*|*budget-policy*|*account-proof*|*cloud.json)
            report "$label" "file name looks like a budget ledger, settlement, account proof or cloud profile"
            return 0 ;;
    esac
    if ! git cat-file blob "$nsha" > "$blob" 2>/dev/null; then
        report "$label" "cannot read blob content (fail closed)"
        return 0
    fi
    if content_has "$pem_re"; then
        report "$label" "contains a private-key block header"
        return 0
    fi
    if content_has "$json_key_re"; then
        report "$label" "contains a JSON private-key field"
        return 0
    fi
    if content_has "$token_re"; then
        report "$label" "contains an access token (GitHub/AWS/Google/Slack pattern)"
        return 0
    fi
    if ! orca_exempt "$path" "$base"; then
        if content_has "$orca_banner_re" || content_has "$orca_end_re"; then
            report "$label" "looks like ORCA output (banner or termination line); results belong in the private repository"
            return 0
        fi
    fi
    return 0
}

# scan_listing PREFIX : read raw diff records (-z) from $listing
scan_listing() {
    local prefix="$1" meta path omode nmode osha nsha status
    while IFS= read -r -d '' meta; do
        IFS= read -r -d '' path || die "truncated diff listing"
        meta="${meta#:}"
        read -r omode nmode osha nsha status <<EOF_META
$meta
EOF_META
        case "$status" in
            A*|C*|M*|R*|T*) ;;
            *) continue ;;
        esac
        check_entry "$nmode" "$nsha" "$path" "$prefix$path"
    done < "$listing"
}

allowlist_warning() {
    printf 'precommit_guard: WARNING .precommit-allowlist is changed by %s; review the new exemptions\n' "$1" >&2
}

short() {
    printf '%s' "${1%"${1#???????}"}"
}

if [ "$mode" = "staged" ]; then
    if git rev-parse --verify -q HEAD >/dev/null; then
        parent="HEAD"
    else
        parent="$empty_tree"
    fi
    load_allowlist ":.precommit-allowlist"
    git diff-index --cached -z --no-renames --diff-filter=ACMRT "$parent" > "$listing" \
        || die "git diff-index failed"
    scan_listing ""
    if ! git diff-index --cached --quiet "$parent" -- .precommit-allowlist; then
        allowlist_warning "this commit"
    fi
else
    case "$range" in
        *..*) ;;
        *) die "--range expects BASE..HEAD" ;;
    esac
    base="${range%%..*}"
    head="${range##*..}"
    { [ -n "$base" ] && [ -n "$head" ]; } || die "--range expects BASE..HEAD"
    head="$(git rev-parse --verify -q "$head^{commit}")" || die "cannot resolve head of range $range"
    load_allowlist "$head:.precommit-allowlist"
    if [ "$base" = "$zero_sha" ]; then
        # no base (new branch without history to compare): scan all of HEAD
        git diff-tree -r -z --no-renames --diff-filter=ACMRT "$empty_tree" "$head" > "$listing" \
            || die "git diff-tree failed"
        scan_listing "$(short "$head"):"
    else
        base="$(git rev-parse --verify -q "$base^{commit}")" || die "cannot resolve base of range $range"
        start="$(git merge-base "$base" "$head")" || start="$base"
        commits="$tmpdir/commits"
        git rev-list --reverse "$start..$head" > "$commits" || die "git rev-list failed"
        # Each commit separately, so that a file added and removed again inside
        # the range (and therefore still in history) is caught as well.
        while IFS= read -r commit; do
            git diff-tree -r -z --no-renames --no-commit-id --root --diff-filter=ACMRT "$commit" > "$listing" \
                || die "git diff-tree failed for $commit"
            scan_listing "$(short "$commit"):"
        done < "$commits"
        if ! git diff --quiet "$start" "$head" -- .precommit-allowlist; then
            allowlist_warning "the range $range"
        fi
    fi
fi

if [ "$violations" -gt 0 ]; then
    {
        printf 'precommit_guard: %d file(s) rejected.\n' "$violations"
        printf 'Results belong in runs/, private/ or the private results repository.\n'
        printf 'For a reviewed false positive add the path (or a glob) to .precommit-allowlist.\n'
    } >&2
    exit 1
fi
exit 0
