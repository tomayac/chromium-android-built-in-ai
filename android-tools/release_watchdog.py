#!/usr/bin/env python3
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
"""Opens an issue when a Chrome release did not go out, and closes it again.

The weekly systemd timer on the Cloudtop (`install_weekly_release.sh`) runs
`auto_release.sh` on Mondays at 09:00 UTC. The release workflow records each
release in `android-tools/released.json`. This compares that with the newest
Chrome for Android Stable, and when the Cloudtop's Monday run after that Stable
came out should have released it by now, opens an issue that mentions the
owner, with the command to run by hand. Once the release is out, it closes its
reminders and the failure issues of the weekly run.

Usage (in the release watchdog workflow, with `GH_TOKEN` set):
  release_watchdog.py [--scheduled] [--test]
  release_watchdog.py --title TITLE --body BODY

Only `--scheduled` runs, which the workflow's cron starts, open reminders. A
run started by hand reports what it finds and opens nothing. `--test` opens the
reminder right away, marked as a test, to check that it gets noticed.
`--title` and `--body` open the issue that the Cloudtop's weekly run sends when
it fails, so that it comes from the workflow and GitHub emails about it: GitHub
emails nobody about an issue they opened themselves.
"""

import argparse
import datetime
import json
import os
import subprocess
import urllib.request

TOOLS = os.path.dirname(os.path.abspath(__file__))
REPO = 'tomayac/chromium-android-built-in-ai'
OWNER = 'tomayac'
DASH = ('https://chromiumdash.appspot.com/fetch_releases'
        '?channel=Stable&platform=Android&num=10')
# The Cloudtop's run starts Mondays at 09:00 UTC, and a build and release take
# a few hours.
RUN_WEEKDAY = 0
RUN_HOUR_UTC = 9
GRACE = datetime.timedelta(hours=12)
REMINDER = 'Release Chrome {version}'
# The titles of the issues that this closes once the release is out.
OWN_TITLES = ('Release Chrome ', '[Test] Release Chrome ',
              'Weekly release failed', 'Release workflow failed')
# The release workflow's failures, which only close once Play has caught up.
PLAY_TITLES = ('Release workflow failed',)
COMMAND = ('~/Documents/chromium/chromium-android-built-in-ai/android-tools/'
           'auto_release.sh')


def gh(*args):
  return subprocess.run(['gh', *args, '-R', REPO], check=True,
                        capture_output=True, text=True).stdout


def version_key(version):
  return tuple(int(part) for part in version.split('.'))


def deadline(published):
  """When the Cloudtop's first run after `published` should have released it."""
  run = published.replace(hour=RUN_HOUR_UTC, minute=0, second=0, microsecond=0)
  run += datetime.timedelta(days=(RUN_WEEKDAY - run.weekday()) % 7)
  if run <= published:
    run += datetime.timedelta(days=7)
  return run + GRACE


def own_issues():
  issues = json.loads(gh('issue', 'list', '--state', 'open', '--limit', '100',
                         '--json', 'number,title,author'))
  return [i for i in issues if i['title'].startswith(OWN_TITLES)]


def open_issue(title, body):
  url = gh('issue', 'create', '--title', title, '--body', body).strip()
  print(f'Opened {url}.')


def main():
  parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
  parser.add_argument('--scheduled', action='store_true',
                      help='a run of the cron schedule, which may open a '
                      'reminder')
  parser.add_argument('--test', action='store_true',
                      help='open a test reminder right away')
  parser.add_argument('--title', default='')
  parser.add_argument('--body', default='')
  args = parser.parse_args()

  if args.title and args.body:
    open_issue(args.title, args.body)
    return

  with urllib.request.urlopen(DASH, timeout=30) as response:
    # Releases come by date, and a respin of the previous milestone can come
    # out after the new one, so this takes the highest version.
    stable = max(json.load(response), key=lambda r: version_key(r['version']))
  version = stable['version']
  published = datetime.datetime.fromtimestamp(stable['time'] / 1000,
                                              datetime.timezone.utc)
  with open(os.path.join(TOOLS, 'released.json')) as f:
    state = json.load(f)
  released = state['chrome']
  on_play = state.get('play', {}).get('chrome', '0.0.0.0')
  now = datetime.datetime.now(datetime.timezone.utc)
  print(f'Chrome Android Stable {version}, out since '
        f'{published:%Y-%m-%d %H:%M} UTC. Released: {released}.')

  if args.test:
    version, released = '999.0.0.0', version
  elif version_key(released) >= version_key(version):
    play_done = (version_key(on_play) >= version_key(released) and
                 not state.get('playPending'))
    for issue in own_issues():
      if issue['title'].startswith(PLAY_TITLES) and not play_done:
        print(f'#{issue["number"]} stays open until Google Play has Chrome '
              f'{released}.')
        continue
      gh('issue', 'close', str(issue['number']), '--comment',
         f'Chrome {released} is released. Closing.')
      print(f'Closed #{issue["number"]}.')
    return

  due = deadline(published)
  if not args.test and now < due:
    print(f'The Cloudtop has until {due:%Y-%m-%d %H:%M} UTC to release it.')
    return
  if not args.test and not args.scheduled:
    print('The release is overdue. This run was started by hand, so it opens '
          'no reminder.')
    return
  title = ('[Test] ' if args.test else '') + REMINDER.format(version=version)
  if any(issue['title'] == title for issue in own_issues()):
    print(f'"{title}" is open already.')
    return
  body = f'''@{OWNER} Chrome {version} for Android has been out since {published:%B %-d}, but the weekly release on your Cloudtop didn't go out, so the browser is still on Chrome {released}. The Cloudtop may have been stopped, or the run failed: then there's an issue with its log.

Start the Cloudtop, run `gcert` there, and paste this in a terminal:

```sh
{COMMAND}
```

To find out why the Monday run didn't happen:

- `systemctl --user list-timers built-in-ai-browser-release.timer` shows when the timer last fired and fires next. If it lists nothing, install it with `android-tools/install_weekly_release.sh`.
- `journalctl --user -u built-in-ai-browser-release.service --since -8d` shows the runs and their exit codes.
- `ls -t ~/Documents/chromium/release-android/logs | head` lists the newest logs.
- `loginctl show-user $USER -p Linger` should say `Linger=yes`, or the timer only fires while you are logged in.

It builds the browser and starts the release workflow, which releases it on GitHub and Google Play. This issue closes itself once the release is out.'''
  if args.test:
    body += ('\n\n**This is a test of the release reminder.** No release is '
             'due; close this issue.')
  open_issue(title, body)


if __name__ == '__main__':
  main()
