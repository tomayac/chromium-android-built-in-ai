#!/system/bin/sh
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
#
# Records the video for Google Play's REQUEST_INSTALL_PACKAGES declaration on
# the phone: the app opens, loads the page that explains the permission,
# downloads an APK, and opens it, which hands it to the package installer. The
# video stops at the installer's prompt and installs nothing. Do Not Disturb
# keeps notifications out of the video while it records.
#
#   adb push android-tools/record_request_install_packages.sh /data/local/tmp/
#   adb shell sh /data/local/tmp/record_request_install_packages.sh
#   adb pull /sdcard/request-install-packages.mp4

PACKAGE=com.tomayac.chromium.builtinaibrowser
PAGE="https://tomayac.github.io/chromium-android-built-in-ai/install-apk/?demo&v=$(date +%s)"
OUT=/sdcard/request-install-packages.mp4
UI=/sdcard/record-ui
rm -rf $UI; mkdir -p $UI
STEP=0

# Taps the center of the first element whose text is `$1`, after waiting up to
# `$2` seconds for it to appear. Keeps each UI dump for debugging.
tap_text() {
  tries=${2:-10}
  while [ $tries -gt 0 ]; do
    STEP=$((STEP + 1))
    uiautomator dump $UI/$STEP.xml >/dev/null 2>&1
    bounds=$(grep -o "text=\"$1\"[^>]*bounds=\"[^\"]*\"" $UI/$STEP.xml | head -1 |
      sed 's/.*bounds="\[\([0-9]*\),\([0-9]*\)\]\[\([0-9]*\),\([0-9]*\)\]"/\1 \2 \3 \4/')
    if [ -n "$bounds" ]; then
      set -- $bounds
      input tap $((($1 + $3) / 2)) $((($2 + $4) / 2))
      return 0
    fi
    sleep 1
    tries=$((tries - 1))
  done
  echo "Not found: $1"
  return 1
}

# `zen_mode` values: 0 off, 1 priority only, 2 total silence, 3 alarms only.
ZEN=$(settings get global zen_mode)
cmd notification set_dnd none
rm -f /sdcard/Download/F-Droid*.apk
input keyevent KEYCODE_WAKEUP
input keyevent KEYCODE_HOME
am force-stop $PACKAGE
sleep 2

monkey -p $PACKAGE -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1
sleep 0.3
screenrecord --time-limit 90 $OUT &
RECORDER=$!
sleep 4
am start -a android.intent.action.VIEW -d "$PAGE" -p $PACKAGE >/dev/null
sleep 9

# The download button starts focused.
input keyevent KEYCODE_ENTER
sleep 2
tap_text 'Download anyway' 10 && sleep 2
tap_text 'Open' 30 && sleep 3
tap_text 'Settings' 10 && sleep 6
input keyevent KEYCODE_BACK
sleep 3

kill -INT $RECORDER
wait $RECORDER
case $ZEN in
  1) cmd notification set_dnd priority ;;
  2) cmd notification set_dnd none ;;
  3) cmd notification set_dnd alarms ;;
  *) cmd notification set_dnd off ;;
esac
rm -f /sdcard/Download/F-Droid*.apk
echo "Saved $OUT"
