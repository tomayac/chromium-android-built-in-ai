#!/system/bin/sh
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
#
# Records the video for Google Play's QUERY_ALL_PACKAGES declaration on the
# phone: the app opens, loads the page that explains the permission, and opens
# the Phone, Play Store, maps, and YouTube apps from its links. Do Not Disturb
# keeps notifications out of the video while it records. Key events stand in
# for taps, which `input tap` does not deliver on the test phone.
#
#   adb push android-tools/record_query_all_packages.sh /data/local/tmp/
#   adb shell sh /data/local/tmp/record_query_all_packages.sh
#   adb pull /sdcard/query-all-packages.mp4

PACKAGE=com.tomayac.chromium.builtinaibrowser
PAGE='https://tomayac.github.io/chromium-android-built-in-ai/open-in-app/?demo&v='"$(date +%s)"
OUT=/sdcard/query-all-packages.mp4

# `zen_mode` values: 0 off, 1 priority only, 2 total silence, 3 alarms only.
ZEN=$(settings get global zen_mode)
cmd notification set_dnd none
input keyevent KEYCODE_WAKEUP
input keyevent KEYCODE_HOME
am force-stop $PACKAGE
sleep 2

# The app opens from the launcher. The recording starts once the launch
# animation covers the home screen.
monkey -p $PACKAGE -c android.intent.category.LAUNCHER 1 >/dev/null
sleep 0.3
screenrecord --time-limit 80 $OUT &
RECORDER=$!
sleep 5
am start -a android.intent.action.VIEW -d "$PAGE" -p $PACKAGE >/dev/null
sleep 8

# Each link opens another app; Back returns to the browser, and Tab moves on
# to the next link.
for step in 1 2 3 4; do
  input keyevent KEYCODE_ENTER
  sleep 6
  input keyevent KEYCODE_BACK
  sleep 1
  # Some apps need a second Back to hand control back to the browser.
  if ! dumpsys activity activities | grep -q "topResumedActivity.*$PACKAGE"; then
    input keyevent KEYCODE_BACK
  fi
  sleep 3
  [ $step -lt 4 ] && input keyevent KEYCODE_TAB
  sleep 1
done

sleep 2
kill -INT $RECORDER
wait $RECORDER
case $ZEN in
  1) cmd notification set_dnd priority ;;
  2) cmd notification set_dnd none ;;
  3) cmd notification set_dnd alarms ;;
  *) cmd notification set_dnd off ;;
esac
echo "Saved $OUT"
