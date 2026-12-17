#!/system/bin/sh
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
#
# Records a video for one of Google Play's foreground service declarations on
# the phone: the app opens, loads the page that explains the service, starts
# the feature, approves the permission dialogs, leaves for the Display settings,
# and opens the notification shade to show the browser's ongoing notification.
# Do Not Disturb keeps new notifications out of the video while it records.
#
#   adb push android-tools/record_foreground_service.sh /data/local/tmp/
#   adb shell sh /data/local/tmp/record_foreground_service.sh media|camera|screen|download
#   adb pull /sdcard/fgs-<mode>.mp4
#   adb pull /sdcard/fgs-<mode>          # events.txt and UI dumps
#
# `events.txt` holds the times, in seconds from the start of the recording,
# when the shade was fully open and when it closed. `android-tools/
# blur_shade.py` blurs everything in the shade apart from the browser's
# notification.

MODE=$1
PACKAGE=com.tomayac.chromium.builtinaibrowser
PAGE="https://tomayac.github.io/chromium-android-built-in-ai/foreground-services/?t=$MODE&demo&v=$(date +%s)"
OUT=/sdcard/fgs-$MODE.mp4
UI=/sdcard/fgs-$MODE
rm -rf $UI; mkdir -p $UI
STEP=0

now() { cut -d' ' -f1 /proc/uptime; }
since() { awk -v a="$(now)" -v b="$T0" 'BEGIN { printf "%.2f", a - b }'; }
log() { echo "$1 $(since)" >>$UI/events.txt; }

# Prints the center of the first element whose text is `$1` in `$2`.
center() {
  grep -o "\(text\|content-desc\)=\"$1\"[^>]*bounds=\"[^\"]*\"" "$2" | head -1 |
    sed 's/.*bounds="\[\([0-9]*\),\([0-9]*\)\]\[\([0-9]*\),\([0-9]*\)\]"/\1 \2 \3 \4/' |
    awk '{ if (NF == 4) printf "%d %d", ($1 + $3) / 2, ($2 + $4) / 2 }'
}

# Taps the first element whose text is `$1`, waiting up to `$2` seconds.
tap_text() {
  tries=${2:-10}
  while [ $tries -gt 0 ]; do
    STEP=$((STEP + 1))
    uiautomator dump $UI/$STEP.xml >/dev/null 2>&1
    xy=$(center "$1" $UI/$STEP.xml)
    if [ -n "$xy" ]; then
      input tap $xy
      return 0
    fi
    sleep 1
    tries=$((tries - 1))
  done
  echo "Not found: $1"
  return 1
}

# Approves the dialogs that follow a capture request: Chromium's site
# permission prompt, Android's runtime permission prompts, and the screen
# sharing dialog. Stops once no dialog has shown up for a few seconds.
approve() {
  idle=0
  rounds=0
  while [ $idle -lt 3 ] && [ $rounds -lt 20 ]; do
    rounds=$((rounds + 1))
    STEP=$((STEP + 1))
    uiautomator dump $UI/$STEP.xml >/dev/null 2>&1
    tapped=
    for label in 'Allow while visiting the site' 'Allow this time' \
        'While using the app' 'Only this time' 'Allow' \
        'Share entire screen' 'Entire screen' 'Share screen' 'Start' 'Next'; do
      xy=$(center "$label" $UI/$STEP.xml)
      if [ -n "$xy" ]; then
        echo "Tapping: $label"
        input tap $xy
        tapped=1
        idle=0
        sleep 2
        break
      fi
    done
    [ -z "$tapped" ] && idle=$((idle + 1)) && sleep 1
  done
}

input keyevent KEYCODE_WAKEUP
sleep 1
if dumpsys window | grep -q 'mDreamingLockscreen=true\|isKeyguardShowing=true\|mShowingLockscreen=true'; then
  echo 'The phone is locked. Unlock it and run this again.'
  exit 1
fi
# Keeps the screen on while recording.
STAY=$(settings get global stay_on_while_plugged_in)
svc power stayon true

# `zen_mode` values: 0 off, 1 priority only, 2 total silence, 3 alarms only.
ZEN=$(settings get global zen_mode)
# "Alarms only" silences notifications and still lets media play.
cmd notification set_dnd alarms
rm -f /sdcard/Download/gemma-4-E2B-it*
input keyevent KEYCODE_WAKEUP
input keyevent KEYCODE_HOME
am force-stop $PACKAGE
sleep 2

monkey -p $PACKAGE -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1
sleep 0.3
screenrecord --time-limit 120 $OUT &
RECORDER=$!
T0=$(now)
sleep 4
am start -a android.intent.action.VIEW -d "$PAGE" -p $PACKAGE >/dev/null
sleep 9
log page

# The button starts focused.
input keyevent KEYCODE_ENTER
log started
sleep 2
case $MODE in
  camera|screen) approve ;;
esac
sleep 5
log running

if [ $MODE = download ]; then
  # Earlier downloads of the same file make Chromium ask whether to download
  # it again.
  tap_text 'Download' 6 && sleep 4
fi


# The app goes to the background, and the shade shows its notification.
am start -a android.settings.DISPLAY_SETTINGS >/dev/null
sleep 3
log shade_expand
if [ $MODE = media ] || [ $MODE = download ]; then
  # The media controls and the download progress sit at the top of the shade.
  cmd statusbar expand-notifications
  sleep 3
else
  # Other notifications can push the browser's below the fold, so this opens
  # Android's list of apps that run foreground services, from the button in
  # the Quick Settings footer.
  cmd statusbar expand-settings
  sleep 2
  STEP=$((STEP + 1))
  uiautomator dump $UI/$STEP.xml >/dev/null 2>&1
  xy=$(grep -o 'content-desc="[0-9]* app[s]* [a-z]* active"[^>]*bounds="[^"]*"' $UI/$STEP.xml | head -1 |
    sed 's/.*bounds="\[\([0-9]*\),\([0-9]*\)\]\[\([0-9]*\),\([0-9]*\)\]"/\1 \2 \3 \4/' |
    awk '{ if (NF == 4) printf "%d %d", ($1 + $3) / 2, ($2 + $4) / 2 }')
  [ -n "$xy" ] && input tap $xy || echo 'No active apps button'
  sleep 3
fi
uiautomator dump $UI/shade.xml >/dev/null 2>&1
log shade_open
sleep 6
log shade_closing
[ $MODE = media ] || [ $MODE = download ] || input keyevent KEYCODE_BACK
cmd statusbar collapse
sleep 1
log shade_closed

# Back to the browser, where the page is still running.
monkey -p $PACKAGE -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1
sleep 4
log end

kill -INT $RECORDER
wait $RECORDER
dumpsys activity services $PACKAGE | grep -E 'ServiceRecord|isForeground' >$UI/services.txt
am force-stop $PACKAGE
settings put global stay_on_while_plugged_in $STAY
case $ZEN in
  1) cmd notification set_dnd priority ;;
  2) cmd notification set_dnd none ;;
  3) cmd notification set_dnd alarms ;;
  *) cmd notification set_dnd off ;;
esac
rm -f /sdcard/Download/gemma-4-E2B-it*
echo "Saved $OUT"
cat $UI/events.txt
