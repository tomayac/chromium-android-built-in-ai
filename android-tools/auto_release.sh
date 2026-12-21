#!/bin/bash
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
#
# Catches up with the newest Chrome for Android Stable and releases the
# browser: what the weekly systemd timer runs, and what to paste when it
# couldn't.
#
#   ~/Documents/chromium/chromium-android-built-in-ai/android-tools/auto_release.sh [catch_up.py options]
#
# It works from any directory and without a terminal of its own: it sets up the
# PATH and git's credentials, and logs to $RELEASE_LOGS. When a run of the
# timer (`--scheduled`) fails, the release watchdog workflow opens a GitHub
# issue with the end of the log. The workflow opens it, and not this script,
# because GitHub emails nobody about an issue they opened themselves. A run by
# hand shows its output in the terminal and opens no issue.

set -u
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
GITHUB_REPO=tomayac/chromium-android-built-in-ai
RELEASE_LOGS=${RELEASE_LOGS:-$HOME/Documents/chromium/release-android/logs}
COMMAND='~/Documents/chromium/chromium-android-built-in-ai/android-tools/auto_release.sh'

export PATH="$HOME/depot_tools:/usr/local/bin:/usr/bin:/bin"
# Pushes go over HTTPS with gh's token, so nothing asks for an SSH passphrase.
export GIT_CONFIG_COUNT=2
export GIT_CONFIG_KEY_0='url.https://github.com/.insteadOf'
export GIT_CONFIG_VALUE_0='git@github.com:'
export GIT_CONFIG_KEY_1=credential.helper
export GIT_CONFIG_VALUE_1='!gh auth git-credential'

# Prints advice for the failures this log shows, as Markdown.
release_hints() {
  local log=$1 out=''
  if grep -qE 'LOAS credentials|loas_check failed|need to run "gcert"' "$log"; then
    out+="- **Credentials:** the Cloudtop's \`gcert\` had expired. Run \`gcert\` there, then the command below. Remote builds need it, and it lasts about 20 hours, so a Monday run only works when \`gcert\` ran on the Sunday evening or Monday morning."$'\n'
  fi
  if grep -qE 'git am|patch does not apply|Patch failed' "$log"; then
    out+="- **Patch conflict:** a patch no longer applies to the new Chrome. In \`~/Documents/chromium/release-android/src\`, run \`git am --show-current-patch=diff\`, fix the files, \`git add\` them, and run \`git am --continue\`. Then resume with \`--from patch\`."$'\n'
  fi
  if grep -qE 'gclient|Failed to fetch|fatal: unable to access|Could not resolve host' "$log"; then
    out+="- **Sync:** fetching Chromium failed, often a network hiccup. Run the command again; if it fails the same way, run \`gclient sync -D\` in \`~/Documents/chromium/release-android\` to see the error."$'\n'
  fi
  if grep -qE 'No space left on device' "$log"; then
    out+="- **Disk:** the Cloudtop ran out of space. \`df -h ~\` shows how much is left; old builds in \`~/Documents/chromium/release-android/src/out\` and \`lib.unstripped\` copies are the usual suspects."$'\n'
  fi
  if grep -qE 'gh auth login|HTTP 401|Bad credentials|authentication failed' "$log"; then
    out+="- **GitHub:** \`gh\` is logged out or its token expired. Run \`gh auth status\`, and \`gh auth login\` if needed."$'\n'
  fi
  [[ -n $out ]] && printf '\n**What the log points to:**\n\n%s\n' "$out"
}

scheduled=0
if [[ ${1:-} == --scheduled ]]; then
  scheduled=1
  shift
fi

mkdir -p "$RELEASE_LOGS"
LOG="$RELEASE_LOGS/release-$(date +%Y-%m-%d-%H%M).log"
echo "Logging to $LOG"

cd "$REPO" || exit 1
git pull -q --ff-only "https://github.com/$GITHUB_REPO.git" main >>"$LOG" 2>&1

if (( scheduled )); then
  android-tools/catch_up.py "$@" >>"$LOG" 2>&1
  code=$?
  tail -5 "$LOG"
else
  android-tools/catch_up.py "$@" 2>&1 | tee -a "$LOG"
  code=${PIPESTATUS[0]}
fi

if (( code && !scheduled )); then
  echo "Stopped with exit code $code. This run was started by hand, so it opens no issue."
elif (( code )); then
  hints=$(release_hints "$LOG")
  if [[ -n $hints ]]; then
    advice="Once fixed, run it again:

\`\`\`sh
$COMMAND
\`\`\`"
  else
    advice="If a patch no longer applies, resolve the conflict in the release checkout, run \`git am --continue\` there, and then:

\`\`\`sh
$COMMAND --from patch
\`\`\`

Otherwise, once fixed, run it again from the start:

\`\`\`sh
$COMMAND
\`\`\`"
  fi
  body=$(cat <<EOF
@tomayac The weekly release on your Cloudtop stopped with exit code $code.

The end of \`$LOG\`:

\`\`\`
$(tail -40 "$LOG")
\`\`\`
$hints

$advice

This issue closes itself once the release is out.
EOF
)
  title="Weekly release failed ($(date +%Y-%m-%d))"
  if gh workflow run release-watchdog.yml -R "$GITHUB_REPO" -f "title=$title" \
      -f "body=$body" >>"$LOG" 2>&1; then
    echo "Asked the release watchdog to open an issue: $title"
  else
    # Without the workflow, an issue of one's own is better than none.
    url=$(gh issue create -R "$GITHUB_REPO" --title "$title" --body "$body") &&
      echo "Opened $url."
  fi
fi
exit $code
