#!/usr/bin/env bash
# Runner for the secondpass composite GitHub Action (action.yml).
# Runs the keyless static diff review and maps its exit code to step outputs.
# Inputs arrive through environment variables so workflow values are never
# interpolated into the shell script.
set -uo pipefail

rules_path="${INPUT_RULES_PATH:-}"
base_ref="${INPUT_BASE_REF:-}"
fail_on_findings="$(printf '%s' "${INPUT_FAIL_ON_FINDINGS:-true}" | tr '[:upper:]' '[:lower:]')"
pr_base_ref="${PR_BASE_REF:-}"

resolves() {
  git rev-parse --verify --quiet "$1^{commit}" >/dev/null 2>&1
}

if [ -z "$base_ref" ]; then
  if [ -n "$pr_base_ref" ] && resolves "origin/${pr_base_ref}"; then
    base_ref="origin/${pr_base_ref}"
  elif [ -n "$pr_base_ref" ] && resolves "$pr_base_ref"; then
    base_ref="$pr_base_ref"
  else
    base_ref="HEAD"
    if [ -n "$pr_base_ref" ]; then
      echo "::warning::Base branch '${pr_base_ref}' is not available locally (check out with fetch-depth: 0). Comparing against HEAD instead."
    fi
  fi
elif ! resolves "$base_ref" && resolves "origin/${base_ref}"; then
  base_ref="origin/${base_ref}"
fi

case "$fail_on_findings" in
  true|1|yes) gate=true ;;
  false|0|no) gate=false ;;
  *)
    echo "::error::fail-on-findings must be true or false, got '${INPUT_FAIL_ON_FINDINGS}'."
    exit 2
    ;;
esac

args=(review --mode static --diff --base "$base_ref" --json)
if [ -n "$rules_path" ]; then
  args+=(--rules "$rules_path")
fi
if [ "$gate" = true ]; then
  args+=(--fail-on-findings)
fi

report_file="$(mktemp)"
error_file="$(mktemp)"
trap 'rm -f "$report_file" "$error_file"' EXIT

secondpass "${args[@]}" >"$report_file" 2>"$error_file"
code=$?

cat "$report_file"
if [ -s "$error_file" ]; then
  cat "$error_file" >&2
fi

coverage="$(python - "$report_file" <<'PY'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        data = json.load(fh)
    print(data.get("coverage_status") or "unknown")
except Exception:
    print("unknown")
PY
)"
findings="$(python - "$report_file" <<'PY'
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        data = json.load(fh)
    print(int(data.get("finding_count") or 0))
except Exception:
    print("unknown")
PY
)"

case "$code" in
  0)
    if [ "$coverage" = "inconclusive" ]; then
      result="inconclusive"
    elif [ "$findings" != "0" ] && [ "$findings" != "unknown" ]; then
      result="findings"
    else
      result="clean"
    fi
    ;;
  1)
    if [ "$gate" = true ]; then
      result="findings"
    else
      result="inconclusive"
    fi
    ;;
  2)
    if [ "$coverage" = "inconclusive" ]; then
      result="inconclusive"
    elif [ "$coverage" = "unknown" ]; then
      result="error"
    else
      result="inconclusive"
    fi
    ;;
  *)
    result="error"
    ;;
esac

echo "secondpass result: ${result} (exit code ${code}, coverage ${coverage}, findings ${findings}, base ${base_ref})"
case "$result" in
  clean)
    echo "No rule matches on changed Python lines. This is not a verdict on the whole change."
    ;;
  findings)
    if [ "$code" = 0 ]; then
      echo "::warning::secondpass found ${findings} rule match(es) on changed lines; fail-on-findings is false, so the check does not fail."
    else
      echo "::error::secondpass found ${findings} rule match(es) on changed lines (exit code ${code})."
    fi
    ;;
  inconclusive)
    echo "::error::secondpass coverage is incomplete (exit code ${code}). The scan is inconclusive and must not be treated as clean."
    ;;
  error)
    echo "::error::secondpass could not complete the review (exit code ${code}). Check the base ref, rules file and Git checkout."
    ;;
esac

if [ -n "${GITHUB_OUTPUT:-}" ]; then
  {
    echo "exit-code=${code}"
    echo "result=${result}"
    echo "coverage-status=${coverage}"
    echo "base-ref=${base_ref}"
  } >>"$GITHUB_OUTPUT"
fi

if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  {
    echo "### secondpass keyless static diff"
    echo ""
    echo "| Result | Exit code | Coverage | Findings | Base ref |"
    echo "| --- | --- | --- | --- | --- |"
    echo "| ${result} | ${code} | ${coverage} | ${findings} | \`${base_ref}\` |"
  } >>"$GITHUB_STEP_SUMMARY"
fi

exit "$code"
