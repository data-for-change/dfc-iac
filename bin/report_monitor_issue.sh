#!/usr/bin/env bash
# Opens a GitHub issue when a monitoring check fails, and closes it when the check passes again.
# Used by the uptime and DB backup monitor workflows.
#
# Usage: bin/report_monitor_issue.sh LABEL STATUS TITLE [BODY]
#   LABEL   identifies the check, e.g. "monitor-uptime" (at most one open issue per label)
#   STATUS  "fail" or "ok"
#
# Needs the GitHub CLI with GH_TOKEN (issues: write). Optional env vars:
#   MONITOR_ASSIGNEES  comma-separated GitHub usernames to assign new issues to
#   RUN_URL            link to the workflow run, added to the issue / comment
set -euo pipefail

LABEL="$1"
STATUS="$2"
TITLE="$3"
BODY="${4:-}"
NOW="$(date -u '+%Y-%m-%d %H:%M UTC')"

OPEN_ISSUE="$(gh issue list --label "$LABEL" --state open --limit 1 --json number --jq '.[0].number // empty')"

if [ "$STATUS" == "fail" ]; then
  if [ -n "$OPEN_ISSUE" ]; then
    echo "Issue #$OPEN_ISSUE is already open for $LABEL, not opening another one"
    exit 0
  fi
  # the label is only for filtering (e.g. the Slack subscription); never let it stop the issue
  gh label create "$LABEL" --color B60205 --description "Opened automatically by a monitoring workflow" --force >/dev/null \
    || echo "WARNING: could not create/update the $LABEL label"
  ISSUE_URL="$(gh issue create --title "$TITLE" --label "$LABEL" --body "$(printf '%s\n\nDetected at %s.\n%s\n\nThis issue closes automatically when the check passes again.' "$BODY" "$NOW" "${RUN_URL:+Workflow run: $RUN_URL}")")"
  echo "$ISSUE_URL"
  # assign separately, so a wrong or unassignable name in MONITOR_ASSIGNEES can't stop the issue being created
  if [ -n "${MONITOR_ASSIGNEES:-}" ]; then
    gh issue edit "$ISSUE_URL" --add-assignee "$MONITOR_ASSIGNEES" \
      || echo "WARNING: could not assign $MONITOR_ASSIGNEES to $ISSUE_URL (check the MONITOR_ASSIGNEES repo variable)"
  fi
elif [ "$STATUS" == "ok" ]; then
  if [ -n "$OPEN_ISSUE" ]; then
    gh issue close "$OPEN_ISSUE" --comment "Check is passing again at $NOW.${RUN_URL:+ Workflow run: $RUN_URL}"
  else
    echo "No open issue for $LABEL"
  fi
else
  echo "STATUS must be fail or ok, got: $STATUS"
  exit 1
fi
