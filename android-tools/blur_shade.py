#!/usr/bin/env python3
# Copyright 2026 Google LLC
# SPDX-License-Identifier: Apache-2.0
"""Prepares a recording from `record_foreground_service.sh` for Google Play.

Blurs the notification shade while it is open, apart from the browser's own
notifications, trims the start, and crops the status bar:

  android-tools/blur_shade.py <dir with fgs-<mode>.mp4, events.txt, shade.xml>
      <out.mp4> [--start 4] [--lag 0.4]

`--lag` is how much later the recording started than the script's clock, so
event times shift by that much.
"""

import argparse
import os
import re
import subprocess
import xml.etree.ElementTree as ET

# Text that marks the browser's notifications and media controls.
MARKERS = ('Built-In AI', 'tomayac.github.io', 'Media playback demo',
           'gemma-4-E2B-it', 'Foreground services')
ROW_IDS = ('expandableNotificationRow', 'qs_media_controls', 'media_carousel',
           'player_container')
STATUS_BAR = 160


def bounds(node):
  x1, y1, x2, y2 = map(int, re.findall(r'\d+', node.get('bounds')))
  return x1, y1, x2, y2


def sharp_rects(shade):
  """Returns the bounds of the rows that show the browser."""
  root = ET.parse(shade).getroot()
  parents = {child: parent for parent in root.iter() for child in parent}
  rects = set()
  for node in root.iter('node'):
    text = (node.get('text') or '') + (node.get('content-desc') or '')
    if not any(marker in text for marker in MARKERS):
      continue
    row = node
    while row is not None and not any(
        row.get('resource-id', '').endswith(i) for i in ROW_IDS):
      row = parents.get(row)
    if row is None:
      # A list row, such as in the dialog of apps that run foreground
      # services: the first ancestor that spans most of the screen's width.
      row = node
      while row is not None and row.tag == 'node':
        x1, y1, x2, y2 = bounds(row)
        if x2 - x1 >= 700:
          break
        row = parents.get(row)
      if row is None or row.tag != 'node' or bounds(row)[3] - bounds(row)[1] > 400:
        continue
    rects.add(bounds(row))
  return sorted(rects)


def main():
  parser = argparse.ArgumentParser()
  parser.add_argument('dir')
  parser.add_argument('out')
  parser.add_argument('--start', type=float, default=4)
  parser.add_argument('--lag', type=float, default=0.4)
  args = parser.parse_args()

  events = {}
  with open(os.path.join(args.dir, 'events.txt')) as f:
    for line in f:
      name, time = line.split()
      events[name] = float(time) - args.lag
  video = next(os.path.join(args.dir, name) for name in os.listdir(args.dir)
               if name.endswith('.mp4'))
  rects = sharp_rects(os.path.join(args.dir, 'shade.xml'))
  if not rects:
    raise SystemExit('The shade shows nothing of the browser, so the video '
                     'would only show other notifications.')
  print('Sharp:', rects)

  # The shade starts to open at `shade_expand`, scrolls to the browser's
  # notification, holds still from `shade_open`, and has closed at
  # `shade_closed`.
  blur_from = events['shade_expand'] - 0.6
  blur_to = events['shade_closed'] + 0.6
  sharp_from = events['shade_open'] + 0.4
  sharp_to = events['shade_closing'] - 0.2
  parts = ['[0:v]split=3[orig][full][src]',
           '[full]boxblur=luma_radius=40:luma_power=3,split=2[blur1][blur2]']
  composite = 'blur2'
  parts.append(f'[src]split={len(rects)}' +
               ''.join(f'[s{i}]' for i in range(len(rects))))
  for i, (x1, y1, x2, y2) in enumerate(rects):
    parts.append(f'[s{i}]crop={x2 - x1}:{y2 - y1}:{x1}:{y1}[r{i}]')
    parts.append(f'[{composite}][r{i}]overlay={x1}:{y1}[c{i}]')
    composite = f'c{i}'
  parts.append(f"[orig][blur1]overlay=0:0:enable='between(t,{blur_from:.2f},"
               f"{blur_to:.2f})'[b]")
  parts.append(f"[b][{composite}]overlay=0:0:enable='between(t,"
               f"{sharp_from:.2f},{sharp_to:.2f})'[m]")
  parts.append(f'[m]trim=start={args.start},setpts=PTS-STARTPTS,'
               f'crop=iw:ih-{STATUS_BAR}:0:{STATUS_BAR},format=yuv420p[v]')
  subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', video,
                  '-filter_complex', ';'.join(parts), '-map', '[v]', '-an', '-fps_mode', 'cfr', '-r', '30',
                  '-c:v', 'libx264', '-crf', '20', '-preset', 'slow',
                  '-movflags', '+faststart', args.out], check=True)


if __name__ == '__main__':
  main()
