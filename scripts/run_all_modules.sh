#!/usr/bin/env bash
# The module suites of a dev-ai check (test_command of dev-ai.json): every installable module of
# the repository, each on its own fresh database (scripts/run_module_tests.sh), one after the other.
# A repository without any module passes, and says so.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)" || { echo "TEST_VERDICT=fail (not in a git work tree)"; exit 1; }

PY=${QS_ODOO_PYTHON:-/home/rachid/01_Workspace/odoo/venv/o20-3.14/bin/python}
mapfile -t MODS < <("$PY" - <<'EOF'
import ast, os
for name in sorted(os.listdir(".")):
    manifest = os.path.join(name, "__manifest__.py")
    if os.path.isfile(manifest):
        with open(manifest, encoding="utf-8") as handle:
            if ast.literal_eval(handle.read()).get("installable", True):
                print(name)
EOF
)

if [ "${#MODS[@]}" -eq 0 ]; then
  echo "TEST_VERDICT=pass (no installable module in this repository)"
  exit 0
fi

failed=()
for mod in "${MODS[@]}"; do
  echo "== $mod"
  bash scripts/run_module_tests.sh "$mod" i || failed+=("$mod")
done

if [ "${#failed[@]}" -eq 0 ]; then
  echo "TEST_VERDICT=pass (${#MODS[@]} module(s): ${MODS[*]})"
  exit 0
fi
echo "TEST_VERDICT=fail (${failed[*]})"
exit 1
