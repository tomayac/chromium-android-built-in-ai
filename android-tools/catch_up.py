#!/usr/bin/env python3
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
"""Catches the browser up with the newest Chrome for Android, and releases it.

It asks Chromium Dash for the newest Chrome Android Stable version. If that is
newer than the one in `released.json`, this:

1. checks out that Chrome release in a Chromium checkout of its own, a git
   worktree of the main one, and syncs its dependencies,
2. applies `patches/` onto it, and writes them back, so they keep up with
   Chrome's changes,
3. regenerates the task API prompts from the newest polyfills, and folds any
   change into the patch that adds them,
4. builds the Android App Bundle with `release.gn`, signed with Chromium's
   debug key only, and keeps the unstripped libraries for symbolizing crashes,
   and
5. pushes the new patches, attaches the bundle to a draft GitHub release, and
   starts the release workflow, which signs it with the upload key and
   releases it on Google Play (see `ci_release.py`).

Every stage can run again. If a patch does not apply, this stops with the
checkout in the middle of `git am`: resolve the conflict, run
`git am --continue`, and run this again with `--from patch`.

Usage:
  catch_up.py [--version 160.0.8188.57] [--force [--respin N]]
              [--no-release | --internal-only]
              [--from sync|patch|polyfills|build|upload]
"""

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

TOOLS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(TOOLS)

# The main Chromium checkout, whose git objects the release checkout shares,
# and where the release checkout goes.
HOME = os.path.expanduser('~')
MAIN_SRC = os.environ.get('CHROMIUM_SRC',
                          os.path.join(HOME, 'Documents/chromium/src'))
RELEASE_ROOT = os.environ.get(
    'RELEASE_ROOT', os.path.join(HOME, 'Documents/chromium/release-android'))
RELEASE_SRC = os.path.join(RELEASE_ROOT, 'src')
OUT_DIR = 'out/release'
TARGET = 'chrome_public_bundle'
BUNDLE = os.path.join(RELEASE_SRC, OUT_DIR, 'apks', 'ChromePublic.aab')
# Unstripped native libraries of every build, by version, for symbolizing
# crash reports. Release builds ship stripped ones.
SYMBOLS = os.path.join(RELEASE_ROOT, 'symbols')
ASSET = 'BuiltInAIBrowser-unsigned.aab'

CHROMIUM_URL = 'https://chromium.googlesource.com/chromium/src.git'
WEB_AI_DEMOS_URL = 'https://github.com/GoogleChromeLabs/web-ai-demos.git'
# The prompts that Summarizer, Writer, Rewriter, Proofreader, and Translator
# send to the language model, generated from the task API polyfills. The patch
# that serves those APIs adds this file.
PROMPTS_PATH = 'chrome/browser/ai/built_in_ai/task_prompts.h'

STAGES = ['sync', 'patch', 'polyfills', 'build', 'upload']
GITHUB_REPO = 'tomayac/chromium-android-built-in-ai'
DASH = ('https://chromiumdash.appspot.com/fetch_releases'
        '?channel=Stable&platform=Android&num=10')

os.environ['PATH'] = os.pathsep.join([
    os.environ.get('DEPOT_TOOLS', os.path.join(HOME, 'depot_tools')),
    os.environ['PATH']])


def public_gitconfig():
  """Points git at the global config minus its URL rewrites.

  Some setups rewrite https://*.googlesource.com to a remote that needs a
  login, but Chromium and its dependencies are all public.
  """
  source = os.path.join(HOME, '.gitconfig')
  if not os.path.exists(source):
    return
  kept, skipping = [], False
  with open(source) as f:
    for line in f:
      if line.lstrip().startswith('['):
        skipping = line.lstrip().lower().startswith('[url ')
      if not skipping:
        kept.append(line)
  os.makedirs(RELEASE_ROOT, exist_ok=True)
  path = os.path.join(RELEASE_ROOT, 'gitconfig')
  with open(path, 'w') as f:
    f.writelines(kept)
  os.environ['GIT_CONFIG_GLOBAL'] = path


def run(*cmd, cwd=None, env=None, check=True, capture=False):
  print('+', ' '.join(cmd), flush=True)
  result = subprocess.run(cmd, cwd=cwd, env=env, check=False, text=True,
                          capture_output=capture)
  if check and result.returncode:
    if capture:
      sys.stderr.write(result.stdout + result.stderr)
    sys.exit(f'Failed ({result.returncode}): {" ".join(cmd)}')
  return result


def git(*args, cwd=RELEASE_SRC, check=True):
  return run('git', *args, cwd=cwd, check=check, capture=True)


def newest_chrome():
  # Chromium Dash lists releases by date, and a respin of the previous
  # milestone can come out after the new one, so this takes the highest.
  with urllib.request.urlopen(DASH, timeout=30) as response:
    return max((r['version'] for r in json.load(response)), key=version_key)


def version_key(version):
  return tuple(int(part) for part in version.split('.'))


def released():
  with open(os.path.join(TOOLS, 'released.json')) as f:
    return json.load(f)['chrome']


def play_pending():
  """Returns the bundle that waits for Google Play, if any."""
  with open(os.path.join(TOOLS, 'released.json')) as f:
    return json.load(f).get('playPending')


def branch_name(version):
  return f'built-in-ai-android-{version}'


def patches():
  return sorted(glob.glob(os.path.join(REPO, 'patches', '*.patch')))


def am_in_progress():
  # A worktree keeps its `git am` state in the main checkout's git directory.
  path = git('rev-parse', '--git-path', 'rebase-apply').stdout.strip()
  return os.path.exists(os.path.join(RELEASE_SRC, path))


def git_dependencies(root):
  """The paths of the git repositories that gclient checked out under root."""
  revinfo = run('gclient', 'revinfo', cwd=root, capture=True).stdout
  paths = []
  for line in revinfo.splitlines():
    path = line.split(': ', 1)[0]
    # CIPD packages and Cloud Storage files have colons in their names.
    if path != 'src' and ':' not in path and \
        os.path.isdir(os.path.join(root, path, '.git')):
      paths.append(path)
  return paths


def seed_dependencies():
  """Clones the dependencies of a new release checkout from the main one.

  `--shared` borrows the main checkout's objects, so this takes seconds and no
  space, and `gclient sync` then only fetches what the release needs on top.
  """
  main_root = os.path.dirname(MAIN_SRC)
  for path in git_dependencies(main_root):
    source = os.path.join(main_root, path)
    target = os.path.join(RELEASE_ROOT, path)
    if os.path.exists(target):
      continue
    url = git('remote', 'get-url', 'origin', cwd=source).stdout.strip()
    run('git', 'clone', '--quiet', '--shared', '--no-checkout', source, target)
    git('remote', 'set-url', 'origin', url, cwd=target)


def share_objects():
  """Drops the objects that the main checkout's dependencies already have.

  Links each dependency of the release checkout to the same one in the main
  checkout, and repacks it without the objects it can borrow from there.
  """
  main_root = os.path.dirname(MAIN_SRC)
  for path in git_dependencies(RELEASE_ROOT):
    source = os.path.join(main_root, path, '.git', 'objects')
    alternates = os.path.join(RELEASE_ROOT, path, '.git', 'objects', 'info',
                              'alternates')
    if not os.path.isdir(source) or os.path.exists(alternates):
      continue
    with open(alternates, 'w') as f:
      f.write(source + '\n')
    git('repack', '-a', '-d', '-l', '-q', cwd=os.path.join(RELEASE_ROOT, path))


def sync(version):
  """Checks out the Chrome release in the release checkout, with its deps."""
  tag = f'refs/tags/{version}'
  # By URL, since the main checkout's remote may need a login.
  git('fetch', CHROMIUM_URL, f'+{tag}:{tag}', '--no-tags', cwd=MAIN_SRC)
  if not os.path.exists(RELEASE_SRC):
    os.makedirs(RELEASE_ROOT, exist_ok=True)
    # A worktree shares the main checkout's objects, which saves a 70 GB clone,
    # and leaves whatever the main checkout is doing alone.
    git('worktree', 'add', '--detach', RELEASE_SRC, tag, cwd=MAIN_SRC)
    seed_dependencies()
  gclient = os.path.join(RELEASE_ROOT, '.gclient')
  if not os.path.exists(gclient):
    shutil.copy(os.path.join(os.path.dirname(MAIN_SRC), '.gclient'), gclient)
  with open(gclient) as f:
    if '"android"' not in f.read():
      sys.exit(f'{gclient} needs `target_os = ["android"]`.')
  if am_in_progress():
    sys.exit('The release checkout is in the middle of `git am`. Finish it with '
             '`git am --continue` or drop it with `git am --abort`, then run '
             'this again.')
  # Edits in the checkout, which formatters and builds leave behind, would
  # block the checkout. A named stash keeps them for later.
  if git('status', '--porcelain', '--untracked-files=no').stdout.strip():
    name = (f'catch_up.py: edits found before Chrome {version}, '
            f'{time.strftime("%Y-%m-%d %H:%M")}')
    git('stash', 'push', '-m', name)
    print(f'Stashed the edits in the release checkout as "{name}". '
          '`git stash list` there shows it.', flush=True)
  git('checkout', '-B', branch_name(version), tag)
  run('gclient', 'sync', '-D', '--force', '--reset', cwd=RELEASE_ROOT)
  share_objects()


def apply_patches(version):
  """Applies patches/ onto the release, and writes them back from it."""
  tag = f'refs/tags/{version}'
  applied = int(git('rev-list', '--count', f'{tag}..HEAD').stdout)
  if applied == 0 and patches():
    # `--keep-non-patch` keeps the "[Android]" that starts each subject.
    result = run('git', 'am', '-3', '--keep-non-patch',
                 '--committer-date-is-author-date', *patches(),
                 cwd=RELEASE_SRC, check=False)
    if result.returncode:
      sys.exit(f'A patch did not apply onto Chrome {version}. In {RELEASE_SRC}, '
               'resolve the conflict, `git add` the files, run '
               '`git am --continue`, and then run this again with '
               '`--from patch`.')
  # Without any patches yet, the commits in the checkout become the first ones.
  elif patches() and applied != len(patches()):
    sys.exit(f'{RELEASE_SRC} has {applied} commits on Chrome {version}, but there '
             f'are {len(patches())} patches. Check the branch, or start over '
             'with `--from sync`.')
  write_patches(version)


def write_patches(version):
  for path in patches():
    os.remove(path)
  os.makedirs(os.path.join(REPO, 'patches'), exist_ok=True)
  git('format-patch', '--no-signature', '--zero-commit', '--no-numbered',
      '-o', os.path.join(REPO, 'patches'), f'refs/tags/{version}..HEAD')


def polyfills(version):
  """Regenerates the task API prompts from the newest web-ai-demos."""
  if not os.path.exists(os.path.join(RELEASE_SRC, PROMPTS_PATH)):
    print(f'No {PROMPTS_PATH} yet, so there are no prompts to regenerate.')
    return
  demos = os.path.join(RELEASE_ROOT, 'web-ai-demos')
  if not os.path.exists(demos):
    run('git', 'clone', '--filter=blob:none', '--no-checkout', WEB_AI_DEMOS_URL,
        demos)
  git('fetch', 'origin', 'main', cwd=demos)
  git('checkout', '--force', '-B', 'release', 'origin/main', cwd=demos)
  bundle = os.path.join(REPO, 'bundle')
  run('npm', 'ci', '--silent', cwd=bundle)
  run('node', os.path.join(bundle, 'generate-task-prompts.mjs'),
      os.path.join(RELEASE_SRC, PROMPTS_PATH),
      env={**os.environ, 'WEB_AI_DEMOS': demos})
  if not git('status', '--porcelain', PROMPTS_PATH).stdout.strip():
    print('The task prompts are unchanged.')
    return
  # Folds the new prompts into the patch that added them, so the patches stay
  # one per change.
  owner = git('log', '-1', '--format=%H', 'HEAD', '--', PROMPTS_PATH).stdout.strip()
  git('commit', '--fixup', owner, PROMPTS_PATH)
  run('git', 'rebase', '--autosquash', '--committer-date-is-author-date',
      '--interactive', f'refs/tags/{version}', cwd=RELEASE_SRC,
      env={**os.environ, 'GIT_SEQUENCE_EDITOR': 'true'})
  write_patches(version)


def version_code(version, respin):
  """The version code of a build: (BUILD * 1000 + PATCH) * 100 + respin.

  Play needs a higher version code for every upload. Chrome's own version code
  spends its last two digits on packages and ABIs that this single arm64
  bundle does not have, so they number the respins here.
  """
  _, _, build_number, patch = (int(part) for part in version.split('.'))
  return (build_number * 1000 + patch) * 100 + (respin or 0)


def gn_args(version, respin):
  with open(os.path.join(TOOLS, 'release.gn')) as f:
    args = f.read()
  return args + (f'\nbuilt_in_ai_version_code = '
                 f'"{version_code(version, respin)}"\n')


def build(version, respin):
  out = os.path.join(RELEASE_SRC, OUT_DIR)
  os.makedirs(out, exist_ok=True)
  with open(os.path.join(out, 'args.gn'), 'w') as f:
    f.write(gn_args(version, respin))
  # The LiteRT-LM AAR and Gson, which are not checked in. The patches add the
  # script.
  fetch = os.path.join(RELEASE_SRC, 'third_party', 'litert_lm', 'fetch.py')
  if os.path.exists(fetch):
    run('python3', fetch, cwd=RELEASE_SRC)
  run('gn', 'gen', OUT_DIR, cwd=RELEASE_SRC)
  run('autoninja', '-C', OUT_DIR, TARGET, cwd=RELEASE_SRC)
  keep_symbols(version, respin)


def keep_symbols(version, respin):
  """Keeps the unstripped libraries, which the next build overwrites."""
  source = os.path.join(RELEASE_SRC, OUT_DIR, 'lib.unstripped')
  target = os.path.join(SYMBOLS, tag_name(version, respin)[1:])
  if os.path.exists(target):
    shutil.rmtree(target)
  shutil.copytree(source, target)
  print(f'Kept the unstripped libraries in {target}.')


def tag_name(version, respin):
  return f'v{version}' + (f'.{respin}' if respin else '')


def upload_asset(tag, path, attempts=4):
  """Attaches `path` to the release `tag`, retrying GitHub's upload timeouts."""
  for attempt in range(1, attempts + 1):
    last = attempt == attempts
    if not run('gh', 'release', 'upload', tag, f'{path}#{ASSET}', '--clobber',
               cwd=REPO, check=last).returncode:
      return
    print(f'Upload failed, trying again ({attempt}/{attempts - 1}).', flush=True)
    time.sleep(30)


def upload(version, respin, internal_only=False):
  """Hands the bundle to the release workflow.

  With `internal_only`, the workflow uploads the bundle to Play's internal
  testing track and releases nothing, through a draft release of its own that
  it deletes afterwards.
  """
  tag = tag_name(version, respin)
  if internal_only:
    tag += '-internal'
  staged = os.path.join(RELEASE_SRC, OUT_DIR, ASSET)
  shutil.copy(BUNDLE, staged)

  # The workflow checks out the repository, so the patches go first.
  run('git', 'add', '--all', 'patches', cwd=REPO)
  if run('git', 'diff', '--cached', '--quiet', cwd=REPO, check=False).returncode:
    run('git', 'commit', '-m', f'Catch up the patches with Chrome {version}',
        cwd=REPO)
  # By URL and branch, since the checkout's `main` may track no remote.
  run('git', 'push', f'https://github.com/{GITHUB_REPO}.git', 'HEAD:main',
      cwd=REPO)

  title = f'Built-In AI Browser {tag[1:]}'
  if run('gh', 'release', 'view', tag, cwd=REPO, check=False,
         capture=True).returncode:
    run('gh', 'release', 'create', tag, '--draft', '--title', title,
        '--notes', f'Catches up with Chrome {version}.', cwd=REPO)
  upload_asset(tag, staged)
  os.remove(staged)
  run('gh', 'workflow', 'run', 'release.yml', '-f', f'chrome={version}',
      '-f', f'tag={tag}',
      *(['-f', 'track=internal-only'] if internal_only else []), cwd=REPO)


def main():
  parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
  parser.add_argument('--version', help='a Chrome version, by default the newest '
                      'Chrome Android Stable')
  parser.add_argument('--force', action='store_true',
                      help='run even if this version is already released')
  parser.add_argument('--no-release', action='store_true',
                      help='stop after the build')
  parser.add_argument('--respin', type=int, metavar='N',
                      help='release a rebuild of a released Chrome version as '
                      'its Nth respin, with a version code of its own (1 to '
                      '99, with --force)')
  parser.add_argument('--internal-only', action='store_true',
                      help='upload to Play\'s internal testing track and '
                      'release nothing, for example to try a fix on the '
                      'version already released (with --force)')
  parser.add_argument('--from', dest='start', choices=STAGES, default='sync',
                      help='skip the stages before this one')
  args = parser.parse_args()
  if args.respin is not None and not 1 <= args.respin <= 99:
    parser.error('--respin takes 1 to 99.')

  public_gitconfig()
  version = args.version or newest_chrome()
  last = released()
  print(f'Newest Chrome Android Stable: {version}. Last released: {last}.')
  if version_key(version) <= version_key(last) and not args.force:
    pending = play_pending()
    if pending and not args.no_release and not args.internal_only:
      # A bundle that waited for an earlier review gets another try on Play.
      print(f'Up to date on GitHub. Submitting Chrome {pending["chrome"]} to '
            'Google Play again.')
      run('gh', 'workflow', 'run', 'release.yml', '-f',
          f'chrome={pending["chrome"]}', '-f', f'tag={pending["tag"]}', '-f',
          'from=play', cwd=REPO)
      return
    print('Up to date.')
    return

  stages = STAGES[STAGES.index(args.start):]
  if args.no_release:
    stages = [s for s in stages if s != 'upload']
  # The build runs on RBE, which needs LOAS credentials. Checking them first
  # saves an hour of syncing before the build would fail.
  if 'build' in stages and shutil.which('gcertstatus') and run(
      'gcertstatus', '-check_remaining=3h', '-quiet', check=False).returncode:
    sys.exit('The build needs LOAS credentials for RBE that last at least 3 '
             'more hours. Run `gcert`, then run '
             '~/Documents/chromium/chromium-android-built-in-ai/android-tools/'
             'auto_release.sh')
  for stage in stages:
    print(f'\n== {stage}', flush=True)
    {'sync': sync, 'patch': apply_patches, 'polyfills': polyfills,
     'build': lambda v: build(v, args.respin),
     'upload': lambda v: upload(v, args.respin, args.internal_only),
     }[stage](version)
  if 'upload' in stages:
    print(f'\nStarted the release of Chrome {version}. Follow it with '
          '`gh run watch`.')
  else:
    print(f'\nBuilt {BUNDLE}.')


if __name__ == '__main__':
  main()
