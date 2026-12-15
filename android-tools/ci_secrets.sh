#!/bin/bash
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
#
# Sets the repository secrets the release workflow needs:
#
#   UPLOAD_KEYSTORE            the upload key's keystore, base64-encoded
#   UPLOAD_KEYSTORE_PASSWORD   its password
#   UPLOAD_KEY_ALIAS           the key's alias
#   UPLOAD_KEY_PASSWORD        the key's password
#   PLAY_SERVICE_ACCOUNT       the service account's JSON key
#   PLAY_JSON                  `android-tools/play.json`
#
#   android-tools/ci_secrets.sh <service-account.json>
#
# The first run creates the upload key in `android-tools/.secrets/`, which git
# ignores. Keep a backup of that folder: Play App Signing holds the app signing
# key, but a lost upload key takes a reset through Play support.

set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=tomayac/chromium-android-built-in-ai
SECRETS="$HERE/.secrets"
KEYSTORE="$SECRETS/upload.keystore"
ALIAS=upload
KEYTOOL=${KEYTOOL:-$HOME/Documents/chromium/src/third_party/jdk/current/bin/keytool}

if [[ $# -ne 1 ]]; then
  echo "Usage: $0 <service-account.json>" >&2
  exit 1
fi

mkdir -p "$SECRETS"
chmod 700 "$SECRETS"
if [[ ! -f $KEYSTORE ]]; then
  openssl rand -hex 24 >"$SECRETS/keystore-password"
  chmod 600 "$SECRETS/keystore-password"
  # PKCS #12 keystores have a single password for the store and the key.
  "$KEYTOOL" -genkeypair -keystore "$KEYSTORE" -storetype PKCS12 \
    -storepass:file "$SECRETS/keystore-password" -alias "$ALIAS" \
    -keyalg RSA -keysize 4096 -validity 10000 \
    -dname "CN=Built-In AI Browser upload key"
  echo "Created the upload key in $KEYSTORE. Back up $SECRETS."
fi
PASSWORD=$(cat "$SECRETS/keystore-password")

base64 -w0 "$KEYSTORE" | gh secret set UPLOAD_KEYSTORE --repo "$REPO"
printf %s "$PASSWORD" | gh secret set UPLOAD_KEYSTORE_PASSWORD --repo "$REPO"
printf %s "$PASSWORD" | gh secret set UPLOAD_KEY_PASSWORD --repo "$REPO"
printf %s "$ALIAS" | gh secret set UPLOAD_KEY_ALIAS --repo "$REPO"
gh secret set PLAY_SERVICE_ACCOUNT --repo "$REPO" <"$1"
gh secret set PLAY_JSON --repo "$REPO" <"$HERE/play.json"
echo "Set the release secrets of $REPO."
