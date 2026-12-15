#!/usr/bin/env python3
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
"""Publishes an Android App Bundle on Google Play with the Play Developer API.

Given a signed bundle, a service account with access to the app in the Play
Console, and `play.json`, this opens an edit, uploads the bundle, puts it on a
track with release notes, updates the store listing and the screenshots for
the production track, and commits the edit.

It never stacks submissions: it commits with `ERROR_IF_IN_REVIEW`, so a commit
fails while earlier changes wait for review. Then, if the review has waited
longer than `STALE_REVIEW`, it commits again and replaces it, since the newer
Chrome may carry security fixes. Otherwise it leaves the review alone and
reports that the bundle did not go out.

Play only takes the first bundle of a new app through the Play Console. Upload
that one by hand.

Usage:
  play.py --service-account key.json --bundle app.aab --chrome 160.0.8195.35 \\
      [--track production|internal] [--submitted 2026-12-01T09:00:00+00:00]

It prints a JSON object: `{"status": "committed"}`, or `{"status":
"in-review"}` when a review is pending.
"""

import argparse
import base64
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

TOOLS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(TOOLS)
PACKAGE = 'com.tomayac.chromium.builtinaibrowser'
# The store listing, release notes, and screenshots. Personal, so it comes
# from a secret, and is kept out of git.
CONFIG = os.path.join(TOOLS, 'play.json')
API = 'https://androidpublisher.googleapis.com/androidpublisher/v3'
UPLOAD_API = 'https://androidpublisher.googleapis.com/upload/androidpublisher/v3'
SCOPE = 'https://www.googleapis.com/auth/androidpublisher'
# A review that waits longer than this gives way to a newer bundle.
STALE_REVIEW = datetime.timedelta(days=7)


def b64url(data):
  return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def access_token(service_account):
  """Trades a JWT signed with the service account's key for a token."""
  with open(service_account) as f:
    key = json.load(f)
  now = int(time.time())
  header = b64url(json.dumps({'alg': 'RS256', 'typ': 'JWT'}).encode())
  claims = b64url(json.dumps({
      'iss': key['client_email'], 'scope': SCOPE, 'aud': key['token_uri'],
      'iat': now, 'exp': now + 3600}).encode())
  unsigned = f'{header}.{claims}'.encode()
  with tempfile.NamedTemporaryFile('w', suffix='.pem') as pem:
    pem.write(key['private_key'])
    pem.flush()
    signature = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', pem.name],
                               input=unsigned, capture_output=True,
                               check=True).stdout
  body = urllib.parse.urlencode({
      'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer',
      'assertion': f'{unsigned.decode()}.{b64url(signature)}'}).encode()
  with urllib.request.urlopen(key['token_uri'], body, timeout=60) as response:
    return json.load(response)['access_token']


class PlayError(Exception):

  def __init__(self, status, body):
    super().__init__(f'HTTP {status}: {body}')
    self.status = status
    self.body = body

  def reason(self):
    try:
      details = json.loads(self.body)['error'].get('details', [])
    except (ValueError, KeyError):
      return None
    return next((d.get('reason') for d in details if 'reason' in d), None)


class Play:

  def __init__(self, token):
    self.token = token

  def request(self, method, url, body=None, content_type='application/json'):
    data = body
    if body is not None and content_type == 'application/json':
      data = json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method, headers={
        'Authorization': f'Bearer {self.token}',
        **({'Content-Type': content_type} if data is not None else {})})
    try:
      with urllib.request.urlopen(request, timeout=900) as response:
        text = response.read().decode()
    except urllib.error.HTTPError as error:
      raise PlayError(error.code, error.read().decode()) from None
    return json.loads(text) if text else {}

  def edit(self):
    return Edit(self, self.request('POST', f'{API}/applications/{PACKAGE}/edits',
                                   {})['id'])


class Edit:

  def __init__(self, play, edit_id):
    self.play = play
    self.url = f'{API}/applications/{PACKAGE}/edits/{edit_id}'
    self.upload_url = f'{UPLOAD_API}/applications/{PACKAGE}/edits/{edit_id}'

  def upload_bundle(self, path):
    with open(path, 'rb') as f:
      data = f.read()
    print(f'Uploading {os.path.basename(path)} ({len(data) >> 20} MB).',
          flush=True)
    result = self.play.request('POST', f'{self.upload_url}/bundles'
                               '?uploadType=media', data,
                               'application/octet-stream')
    return int(result['versionCode'])

  def set_track(self, track, version_code, name, notes):
    self.play.request('PUT', f'{self.url}/tracks/{track}', {
        'track': track,
        'releases': [{
            'name': name,
            'versionCodes': [str(version_code)],
            'status': 'completed',
            'releaseNotes': [{'language': language, 'text': text}
                             for language, text in notes.items()],
        }],
    })

  def set_listing(self, language, listing):
    self.play.request('PUT', f'{self.url}/listings/{language}',
                      {'language': language, **listing})

  def set_screenshots(self, language, image_type, paths):
    self.play.request('DELETE', f'{self.url}/listings/{language}/{image_type}')
    for path in paths:
      with open(os.path.join(REPO, path), 'rb') as f:
        self.play.request('POST', f'{self.upload_url}/listings/{language}/'
                          f'{image_type}?uploadType=media', f.read(),
                          'image/png')

  def commit(self, behavior):
    return self.play.request('POST', f'{self.url}:commit'
                             f'?changesInReviewBehavior={behavior}')


def load_config():
  with open(CONFIG) as f:
    return json.load(f)


def release_notes(config, chrome):
  notes = config.get('releaseNotes') or {'en-US': 'Catches up with Chrome '
                                                  '{chrome}.'}
  return {language: text.format(chrome=chrome)
          for language, text in notes.items()}


def publish(service_account, bundle, chrome, track, submitted=None, now=None):
  """Publishes `bundle` on `track`. Returns "committed" or "in-review"."""
  config = load_config()
  play = Play(access_token(service_account))
  edit = play.edit()
  version_code = edit.upload_bundle(bundle)
  edit.set_track(track, version_code, chrome, release_notes(config, chrome))
  if track == 'production':
    for language, listing in config.get('listings', {}).items():
      edit.set_listing(language, listing)
    for language, images in config.get('screenshots', {}).items():
      for image_type, paths in images.items():
        edit.set_screenshots(language, image_type, paths)
  try:
    edit.commit('ERROR_IF_IN_REVIEW')
    print(f'Committed version code {version_code} to the {track} track.')
    return 'committed'
  except PlayError as error:
    if error.reason() != 'CHANGES_ALREADY_IN_REVIEW':
      raise
  now = now or datetime.datetime.now(datetime.timezone.utc)
  if submitted and now - datetime.datetime.fromisoformat(
      submitted) >= STALE_REVIEW:
    print(f'The review of the submission of {submitted[:10]} has waited a week, '
          'so this bundle takes its place.', flush=True)
    edit.commit('CANCEL_IN_REVIEW_AND_SUBMIT')
    print(f'Committed version code {version_code} to the {track} track.')
    return 'committed'
  print('Play still reviews earlier changes, so this bundle waits for the next '
        'release.', flush=True)
  return 'in-review'


def main():
  parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
  parser.add_argument('--service-account', required=True)
  parser.add_argument('--bundle', required=True)
  parser.add_argument('--chrome', required=True)
  parser.add_argument('--track', choices=['production', 'internal'],
                      default='production')
  parser.add_argument('--submitted',
                      help='when the submission in review, if any, went out')
  args = parser.parse_args()
  status = publish(args.service_account, args.bundle, args.chrome, args.track,
                   args.submitted)
  print(json.dumps({'status': status}))


if __name__ == '__main__':
  sys.exit(main())
