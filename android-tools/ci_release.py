#!/usr/bin/env python3
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
"""Signs and releases a build that `catch_up.py` made, on a GitHub runner.

`catch_up.py` builds the bundle signed with Chromium's debug key only, so the
upload key never leaves GitHub's secrets, and attaches it to a draft GitHub
release. This takes it from there:

1. signs the bundle with the upload key of the `UPLOAD_KEYSTORE` secret, for
   Play App Signing,
2. builds a universal APK from it for sideloading, signed with the same key,
3. publishes the GitHub release with the APK, and records the release in
   `released.json`, and
4. publishes the bundle on Google Play (`play.py`), with the store listing of
   the `PLAY_JSON` secret.

The two channels release independently: Play waits while it still reviews an
earlier submission, and the GitHub release goes out regardless.

Usage (in the release workflow):
  ci_release.py --chrome 160.0.8195.35 --tag v160.0.8195.35 \\
      [--track production|internal-only] [--from github|play]

`--track internal-only` uploads to Play's internal testing track and releases
nothing else. `--from play` skips the GitHub release, for a run that already
got that far.
"""

import argparse
import base64
import datetime
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

import play

TOOLS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(TOOLS)
ASSET = 'BuiltInAIBrowser-unsigned.aab'
BUNDLETOOL = ('https://github.com/google/bundletool/releases/download/1.18.3/'
              'bundletool-all-1.18.3.jar')
RELEASED = os.path.join(TOOLS, 'released.json')


def run(*cmd, cwd=None, capture=False, check=True):
  shown = [part if not part.startswith('pass:') else 'pass:***' for part in cmd]
  print('+', ' '.join(shown), flush=True)
  return subprocess.run(cmd, cwd=cwd, check=check, text=True,
                        capture_output=capture).stdout


def secrets(work):
  """Writes the keystore, the service account key, and play.json."""
  keystore = os.path.join(work, 'upload.keystore')
  with open(keystore, 'wb') as f:
    f.write(base64.b64decode(os.environ['UPLOAD_KEYSTORE']))
  account = os.path.join(work, 'service-account.json')
  with open(account, 'w') as f:
    f.write(os.environ['PLAY_SERVICE_ACCOUNT'])
  with open(play.CONFIG, 'w') as f:
    f.write(os.environ['PLAY_JSON'])
  return keystore, account


def strip_signature(bundle, out):
  """Copies `bundle` without the debug key's signature."""
  with zipfile.ZipFile(bundle) as source, zipfile.ZipFile(out, 'w') as target:
    for item in source.infolist():
      name = item.filename
      if name.startswith('META-INF/') and (
          name.endswith(('.SF', '.RSA', '.DSA', '.EC')) or
          name == 'META-INF/MANIFEST.MF'):
        continue
      target.writestr(item, source.read(name))


def sign(bundle, keystore):
  run('jarsigner', '-keystore', keystore,
      '-storepass:env', 'UPLOAD_KEYSTORE_PASSWORD',
      '-keypass:env', 'UPLOAD_KEY_PASSWORD',
      '-sigalg', 'SHA256withRSA', '-digestalg', 'SHA-256',
      bundle, os.environ['UPLOAD_KEY_ALIAS'])
  # No `-strict`: it fails on every self-signed certificate, and upload keys are
  # self-signed.
  run('jarsigner', '-verify', bundle)


def universal_apk(bundle, keystore, work):
  """Builds one APK for every device, to install without Play."""
  jar = os.path.join(work, 'bundletool.jar')
  urllib.request.urlretrieve(BUNDLETOOL, jar)
  apks = os.path.join(work, 'universal.apks')
  run('java', '-jar', jar, 'build-apks', '--mode=universal',
      f'--bundle={bundle}', f'--output={apks}', f'--ks={keystore}',
      '--ks-pass=pass:' + os.environ['UPLOAD_KEYSTORE_PASSWORD'],
      f'--ks-key-alias={os.environ["UPLOAD_KEY_ALIAS"]}',
      '--key-pass=pass:' + os.environ['UPLOAD_KEY_PASSWORD'])
  with zipfile.ZipFile(apks) as f:
    f.extract('universal.apk', work)
  return os.path.join(work, 'universal.apk')


def recorded():
  with open(RELEASED) as f:
    return json.load(f)


def record(state):
  with open(RELEASED, 'w') as f:
    json.dump(state, f, indent=2)
    f.write('\n')


def push_record(message):
  run('git', 'add', 'android-tools/released.json', cwd=REPO)
  if subprocess.run(['git', 'diff', '--cached', '--quiet'], cwd=REPO).returncode:
    run('git', 'commit', '-m', message, cwd=REPO)
    run('git', 'push', cwd=REPO)


def release_github(chrome, tag, apk):
  name = f'BuiltInAIBrowser-{tag[1:]}.apk'
  renamed = os.path.join(os.path.dirname(apk), name)
  os.rename(apk, renamed)
  run('gh', 'release', 'upload', tag, renamed, '--clobber', cwd=REPO)
  run('gh', 'release', 'edit', tag, '--draft=false', '--latest', cwd=REPO)
  state = recorded()
  state['chrome'] = chrome
  record(state)
  push_record(f'Release Chrome {chrome}')
  # Pushes with the workflow's token start no workflows, so this publishes the
  # site itself.
  run('gh', 'workflow', 'run', 'pages.yml', cwd=REPO)


def release_play(chrome, bundle, account, track, tag=None):
  """Publishes `bundle` on `track`.

  On production, a bundle that has to wait for an earlier review stays on its
  GitHub release and is recorded as pending, so that the next run of
  `catch_up.py` submits it, even when no newer Chrome has come out by then.
  """
  state = recorded()
  submitted = state.get('play', {}).get('submitted')
  # The app's first review covers the whole store listing, and cancelling it
  # would start it over, so a waiting bundle never replaces it. The first
  # commit that goes through, after Google approved the app, drops the flag.
  if state.get('play', {}).get('firstReview'):
    submitted = None
  status = play.publish(account, bundle, chrome, track, submitted)
  if track != 'production':
    return status
  pending = state.pop('playPending', None)
  if status == 'committed':
    state['play'] = {
        'chrome': chrome,
        'submitted': datetime.datetime.now(
            datetime.timezone.utc).isoformat(timespec='seconds'),
    }
    message = f'Submit Chrome {chrome} to Google Play'
  else:
    state['playPending'] = {'chrome': chrome, 'tag': tag}
    message = f'Hold Chrome {chrome} for Google Play'
  record(state)
  push_record(message)
  # Bundles that Play got, or that a newer one replaced, are done with.
  done = set()
  if pending and pending.get('tag') != tag:
    done.add(pending['tag'])
  if status == 'committed':
    done.add(tag)
  for old in sorted(t for t in done if t):
    run('gh', 'release', 'delete-asset', old, ASSET, '--yes', cwd=REPO,
        check=False)
  return status


def main():
  parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
  parser.add_argument('--chrome', required=True, help='the Chrome version')
  parser.add_argument('--tag', required=True,
                      help='the draft GitHub release with the unsigned bundle')
  parser.add_argument('--track', choices=['production', 'internal-only'],
                      default='production')
  parser.add_argument('--from', dest='start', choices=['github', 'play'],
                      default='github')
  args = parser.parse_args()

  with tempfile.TemporaryDirectory() as work:
    keystore, account = secrets(work)
    run('gh', 'release', 'download', args.tag, '--pattern', ASSET, '--dir',
        work, cwd=REPO)
    bundle = os.path.join(work, 'BuiltInAIBrowser.aab')
    strip_signature(os.path.join(work, ASSET), bundle)
    sign(bundle, keystore)

    if args.track == 'internal-only':
      status = release_play(args.chrome, bundle, account, 'internal')
      # A draft release has no tag yet, so deleting the draft is all there is.
      run('gh', 'release', 'delete', args.tag, '--yes', cwd=REPO)
      if status != 'committed':
        sys.exit('Play still reviews earlier changes, so the internal testing '
                 'track did not get the bundle.')
      print('The bundle is on the internal testing track.')
      return

    if args.start == 'github':
      release_github(args.chrome, args.tag, universal_apk(bundle, keystore,
                                                          work))
    status = release_play(args.chrome, bundle, account, 'production',
                          args.tag)

  if status == 'in-review':
    print(f'Released Chrome {args.chrome} on GitHub. Google Play still reviews '
          'an earlier submission, so it gets a later release.')
  else:
    print(f'Released Chrome {args.chrome} on GitHub, and submitted it to Google '
          'Play for review.')


if __name__ == '__main__':
  main()
