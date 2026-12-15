#!/bin/bash
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
#
# Installs the systemd user timer that runs `auto_release.sh --scheduled` every
# Monday at 09:00 UTC on the Cloudtop. If the Cloudtop is stopped then, the
# timer runs it once it is up again. If it stays off, the release watchdog
# workflow opens an issue instead.
#
#   android-tools/install_weekly_release.sh            # install or update
#   android-tools/install_weekly_release.sh --remove   # uninstall

set -eu
NAME=built-in-ai-browser-release
UNITS="$HOME/.config/systemd/user"
SCRIPT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/auto_release.sh"

systemctl --user disable --now "$NAME.timer" 2>/dev/null || true
if [[ ${1:-} == --remove ]]; then
  rm -f "$UNITS/$NAME.service" "$UNITS/$NAME.timer"
  systemctl --user daemon-reload
  echo "Removed $NAME."
  exit 0
fi

mkdir -p "$UNITS"
cat >"$UNITS/$NAME.service" <<EOF
[Unit]
Description=Release Built-In AI Browser on the newest Chrome for Android

[Service]
Type=oneshot
ExecStart=$SCRIPT --scheduled
EOF

cat >"$UNITS/$NAME.timer" <<EOF
[Unit]
Description=Weekly release of Built-In AI Browser

[Timer]
OnCalendar=Mon *-*-* 09:00:00 UTC
# Runs a missed Monday once the Cloudtop is up again.
Persistent=true

[Install]
WantedBy=timers.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now "$NAME.timer"
# Keeps the user's systemd running without a login session, so the timer fires
# while nobody is logged in.
loginctl enable-linger "$USER" ||
  echo "Run \`loginctl enable-linger $USER\` so the timer also fires while you are logged out."
systemctl --user list-timers "$NAME.timer" --no-pager
