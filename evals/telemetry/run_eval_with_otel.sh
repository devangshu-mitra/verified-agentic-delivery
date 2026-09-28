#!/usr/bin/env bash
# Enable Claude Code's OTel export for ONE wrapped command only -- an evaluation
# window (matrix cell build.observability) -- never globally, never persisted, and
# never by editing .claude/settings.json (which stays telemetry-off by default).
#
# usage: evals/telemetry/run_eval_with_otel.sh [--env-file PATH] -- <command...>
#
# Reads KEY=VALUE lines from --env-file (default: otel.env.example next to this
# script), skipping blank lines and full-line comments, and runs <command...> with
# exactly those variables added to its environment via `env`. The variables are never
# exported into the calling shell.
set -euo pipefail

usage() {
  echo "usage: $(basename "$0") [--env-file PATH] -- <command...>" >&2
  exit 2
}

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
env_file="$script_dir/otel.env.example"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file)
      [[ $# -ge 2 ]] || usage
      env_file="$2"
      shift 2
      ;;
    --)
      shift
      break
      ;;
    -h | --help)
      usage
      ;;
    *)
      break
      ;;
  esac
done

[[ $# -gt 0 ]] || usage
[[ -f "$env_file" ]] || {
  echo "run_eval_with_otel: env file not found: $env_file" >&2
  exit 2
}

vars=()
while IFS= read -r line || [[ -n "$line" ]]; do
  trimmed="${line#"${line%%[![:space:]]*}"}"
  [[ -z "$trimmed" || "$trimmed" == \#* ]] && continue
  [[ "$trimmed" == *=* ]] || continue
  vars+=("$trimmed")
done <"$env_file"

echo "run_eval_with_otel: enabling OTel export for this command only (${#vars[@]} var(s) from $env_file)" >&2
exec env "${vars[@]}" "$@"
