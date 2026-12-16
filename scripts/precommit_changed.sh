#!/usr/bin/env bash
# First step of a dev-ai check of qs-stock (test_command of dev-ai.json): the repository's pre-commit
# hooks on the files of the task's patch, so that a patch the commit hook would refuse at `dev-ai land`
# fails here, before the module suites. Copied from l10n_ma/scripts/precommit_changed.sh, where 33 lands
# had been refused at `git commit` on 14 tasks, each after a check and a review had passed.
#
# The files are those of the patch dev-ai checks: the work tree against its merge base with 20.0,
# untracked files included, deleted files left out; a file outside the patch is never checked. The hooks
# of .pre-commit-config.yaml only check, so the patch is left as it is. pre-commit runs with the
# interpreter the installed commit hook picks, in the same order.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)" || { echo "TEST_VERDICT=fail (pre-commit: not in a git work tree)"; exit 1; }

# Guard against a silent pylint-odoo: its unit tests (the guard itself runs in the pylint-odoo-alive hook
# below, with the plugin's own interpreter). It also runs when the pre-commit step is skipped or has no
# file to check. The Odoo interpreter, the same variable and default as run_module_tests.sh; `-I`: no
# user site; `-B`: no __pycache__ left in the work tree. Only the guard's tests are discovered:
# scripts/tests may hold other files.
guide_guards() {
  local py="${QS_ODOO_PYTHON:-/home/rachid/01_Workspace/odoo/venv/o20-3.14/bin/python}"
  echo "guide guards with $py"
  if ! "$py" -I -B -m unittest discover -s scripts/tests -p 'test_check_pylint_*.py'; then
    echo "TEST_VERDICT=fail (guide guards)"
    exit 1
  fi
}

HOOK="$(git rev-parse --git-path hooks/pre-commit)"
if [ ! -f "$HOOK" ]; then
  echo "pre-commit: no commit hook installed, step skipped"
  guide_guards
  exit 0
fi

BASE="$(git merge-base HEAD 20.0)" || { echo "TEST_VERDICT=fail (pre-commit: no merge base with 20.0)"; exit 1; }
LIST="$(mktemp)"
IDX="$(mktemp)"
trap 'rm -f "$LIST" "$IDX"' EXIT
if ! { git diff -z --name-only --diff-filter=d "$BASE" && git ls-files -z --others --exclude-standard; } >"$LIST"; then
  echo "TEST_VERDICT=fail (pre-commit: the files of the patch cannot be listed)"
  exit 1
fi
mapfile -d '' -t FILES <"$LIST"
if [ "${#FILES[@]}" -eq 0 ]; then
  echo "pre-commit: no file in the patch"
  guide_guards
  exit 0
fi

PY="$(sed -n 's/^INSTALL_PYTHON=//p' "$HOOK")"
if [ -x "$PY" ]; then
  RUN=("$PY" -m pre_commit)
elif command -v pre-commit >/dev/null; then
  RUN=(pre-commit)
else
  echo "TEST_VERDICT=fail (pre-commit not found: the commit hook would fail too)"
  exit 1
fi

# check-added-large-files weighs only the files staged as added: the hooks read a temporary index holding
# the whole patch, as the land commit stages it; the task's own index is left untouched.
if ! { cp "$(git rev-parse --git-path index)" "$IDX" && GIT_INDEX_FILE="$IDX" git add -A; }; then
  echo "TEST_VERDICT=fail (pre-commit: the patch cannot be staged in a temporary index)"
  exit 1
fi
echo "pre-commit on ${#FILES[@]} file(s) of the patch"
if ! GIT_INDEX_FILE="$IDX" "${RUN[@]}" run --files "${FILES[@]}"; then
  echo "TEST_VERDICT=fail (pre-commit)"
  exit 1
fi
guide_guards
