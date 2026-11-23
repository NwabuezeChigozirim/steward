#!/usr/bin/env bash
# @command  {{NAME}}
# @summary  {{SUMMARY}}
# @writes   {{WRITES}}
# @risk     {{RISK}}
#
{{#writes}}
# Usage: steward {{NAME}} [--dry-run]
{{/writes}}
{{^writes}}
# Usage: steward {{NAME}}
{{/writes}}
#
# Replace this paragraph: what the command checks before it starts, what it
{{#writes}}
# changes, how it verifies the result, and how to undo the change.
{{/writes}}
{{^writes}}
# reports, and what a nonzero exit means.
{{/writes}}
set -euo pipefail

{{#writes}}
dry_run=0
{{/writes}}
for arg in "$@"; do
  case "$arg" in
{{#writes}}
    --dry-run) dry_run=1 ;;
{{/writes}}
    *) echo "steward {{NAME}}: unknown argument $arg" >&2; exit 2 ;;
  esac
done

echo "steward {{NAME}}: not implemented yet" >&2
exit 1
