#!/usr/bin/env python3
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
"""Opens an issue when the release workflow fails.

The release workflow (`.github/workflows/release.yml`) runs this when one of
its steps fails. The issue names what the log points to and the command that
resumes the release from where it stopped. Issues that the workflow opens
reach the owner by email, unlike issues one opens oneself.

Reads `CHROME`, `TAG`, `TRACK`, `RUN_URL`, and `LOG` from the environment.
"""

import json
import os
import subprocess

OWNER = 'tomayac'
TITLE = 'Release workflow failed (Chrome {chrome})'
CATCH_UP = ('~/Documents/chromium/chromium-android-built-in-ai/android-tools/'
            'auto_release.sh')

# Patterns in the log, and what to do about them.
HINTS = [
    (('jarsigner error', 'password was incorrect', 'Keystore was tampered',
      'KeyStoreException', 'Invalid keystore format', "KeyError: 'UPLOAD_"),
     'The upload key could not sign the bundle. The `UPLOAD_KEYSTORE*` and '
     '`UPLOAD_KEY_*` repository secrets may be missing or out of date: run '
     '`android-tools/ci_secrets.sh` on the Cloudtop, which sets them from '
     '`android-tools/.secrets/`.'),
    (('invalid_grant', 'Invalid JWT', "KeyError: 'PLAY_"),
     'The service account key was rejected. If the key was deleted or rotated '
     'in Google Cloud, create a new one for '
     '`play-publisher@built-in-ai-browser-play.iam.gserviceaccount.com`, save '
     'it as `android-tools/.secrets/play-service-account.json`, and run '
     '`android-tools/ci_secrets.sh`.'),
    (('HTTP 401', 'HTTP 403', 'PERMISSION_DENIED',
      'does not have permission'),
     'Google Play refused the service account. In the Play Console, under '
     'Users and permissions, check that the service account still has release '
     'permissions for the app.'),
    (('already been used',),
     'Play already has a bundle with this version code. Release a respin, '
     'which gets a version code of its own: '
     f'`{CATCH_UP} --force --respin 1`.'),
    (('status draft may be created on draft app',),
     'The app is still a draft in Play, which only takes draft releases from '
     'the API. Finish the first rollout in the Play Console.'),
    (('release not found', 'no assets match'),
     'The draft GitHub release has no bundle any more. Upload it again from '
     f'the Cloudtop: `{CATCH_UP} --force --from upload`.'),
    (('timed out', 'Connection reset', 'urlopen error', 'HTTP 500', 'HTTP 502',
      'HTTP 503', 'Temporary failure'),
     'A network request failed, which is often temporary. Run the workflow '
     'again with the command below.'),
]


def gh(*args):
  return subprocess.run(['gh', *args], check=True, text=True,
                        capture_output=True).stdout


def released_on_github(tag):
  try:
    return not json.loads(gh('release', 'view', tag, '--json',
                             'isDraft'))['isDraft']
  except (subprocess.CalledProcessError, ValueError, KeyError):
    return False


def main():
  chrome = os.environ['CHROME']
  tag = os.environ['TAG']
  track = os.environ.get('TRACK', 'production')
  log = ''
  try:
    with open(os.environ['LOG']) as f:
      log = f.read()
  except (KeyError, OSError):
    pass

  title = TITLE.format(chrome=chrome)
  issues = json.loads(gh('issue', 'list', '--state', 'open', '--json',
                         'title'))
  if any(issue['title'] == title for issue in issues):
    print(f'"{title}" is open already.')
    return

  start = 'play' if track == 'production' and released_on_github(tag) else (
      'github')
  rerun = (f'gh workflow run release.yml -R tomayac/chromium-android-built-in-ai'
           f' -f chrome={chrome} -f tag={tag} -f track={track} -f from={start}')
  hints = [text for patterns, text in HINTS
           if any(pattern in log for pattern in patterns)]
  where = ('It released the browser on GitHub, so the rerun starts at Google '
           'Play.' if start == 'play' else 'Nothing went out yet.')
  tail = '\n'.join(log.strip().splitlines()[-40:]) or '(no log)'

  body = f'''@{OWNER} The release workflow for Chrome {chrome} failed: {os.environ.get('RUN_URL', '')}

{where}

The end of its log:

```
{tail}
```
'''
  if hints:
    body += '\n**What the log points to:**\n\n' + ''.join(
        f'- {hint}\n' for hint in hints)
  body += f'''
Once fixed, resume the release:

```sh
{rerun}
```

This issue closes itself once Google Play has the release.'''
  url = gh('issue', 'create', '--title', title, '--body', body).strip()
  print(f'Opened {url}.')


if __name__ == '__main__':
  main()
