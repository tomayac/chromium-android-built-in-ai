#!/usr/bin/env node
// Copyright 2026 Google LLC
// SPDX-License-Identifier: Apache-2.0

// Drives Built-In AI Browser on a phone over the DevTools protocol, through
// `adb forward tcp:9333 localabstract:chrome_devtools_remote`.
//
//   android-tools/cdp.mjs [--port 9333] [--wait <seconds>] [--screenshot <png>]
//       [--eval <expression>] [<url>]
//
// Opens `url` in a new tab, waits
// until `--eval` returns something other than `undefined` (or `--wait`
// seconds pass), prints that, and saves a screenshot if asked. Without a URL
// it uses the first listed tab. Evaluations count as user gestures, so they can
// start model downloads. Console messages and exceptions go to stderr.

import { writeFileSync } from 'node:fs';
import { parseArgs } from 'node:util';

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    port: { type: 'string', default: '9333' },
    wait: { type: 'string', default: '60' },
    eval: { type: 'string' },
    screenshot: { type: 'string' },
  },
});
const url = positionals[0];

const base = `http://127.0.0.1:${values.port}`;
// A browser that has just started opens its DevTools socket a few seconds
// later, so the first connections may be refused.
async function listTargets() {
  for (let attempt = 1; ; attempt++) {
    try {
      return await (await fetch(`${base}/json`)).json();
    } catch (error) {
      if (attempt === 30) throw error;
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }
}
const targets = (await listTargets()).filter(
  (target) => target.type === 'page',
);
// A background tab is frozen and never answers, and the order of `/json` does
// not reliably put the tab in front first. So `url` opens in a new tab, which
// comes to the front. Without a URL, the first listed tab is the best guess.
const page = url ? await openTab(url) : targets[0];

// Chrome on Android refuses `/json/new`, but its browser target creates tabs.
async function openTab(url) {
  const { webSocketDebuggerUrl } = await (
    await fetch(`${base}/json/version`)
  ).json();
  const browser = new WebSocket(webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    browser.onopen = resolve;
    browser.onerror = reject;
  });
  const { targetId } = await new Promise((resolve, reject) => {
    const timer = setTimeout(
      () => reject(new Error('Target.createTarget timed out.')),
      30_000,
    );
    browser.onmessage = ({ data }) => {
      const message = JSON.parse(data);
      if (message.id !== 1) return;
      clearTimeout(timer);
      message.error
        ? reject(new Error(message.error.message))
        : resolve(message.result);
    };
    browser.send(
      JSON.stringify({ id: 1, method: 'Target.createTarget', params: { url } }),
    );
  });
  browser.close();
  const tab = (await listTargets()).find((target) => target.id === targetId);
  if (!tab) throw new Error(`New tab ${targetId} is not listed.`);
  return tab;
}
if (!page) {
  throw new Error('No page target.');
}
console.error(`Tab: ${page.url}`);

const socket = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.onopen = resolve;
  socket.onerror = reject;
});
let nextId = 1;
const pending = new Map();
socket.onmessage = ({ data }) => {
  const message = JSON.parse(data);
  if (message.id && pending.has(message.id)) {
    const { resolve, reject } = pending.get(message.id);
    pending.delete(message.id);
    message.error
      ? reject(new Error(message.error.message))
      : resolve(message.result);
  } else if (message.method === 'Runtime.exceptionThrown') {
    console.error(
      'Exception:',
      message.params.exceptionDetails.exception?.description,
    );
  } else if (message.method === 'Runtime.consoleAPICalled') {
    console.error(
      `console.${message.params.type}:`,
      message.params.args.map((arg) => arg.value ?? arg.description).join(' '),
    );
  }
};
// Every request gets a time limit, so a frozen tab ends the run with an
// error instead of hanging it.
const send = (method, params = {}, timeout = 30_000) =>
  new Promise((resolve, reject) => {
    const id = nextId++;
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(new Error(`${method} timed out.`));
    }, timeout);
    pending.set(id, {
      resolve: (result) => {
        clearTimeout(timer);
        resolve(result);
      },
      reject: (error) => {
        clearTimeout(timer);
        reject(error);
      },
    });
    socket.send(JSON.stringify({ id, method, params }));
  });

await send('Runtime.enable');
await send('Page.bringToFront');

// Many short evaluations: a long one returns nothing when the page reloads.
// A promise that the expression returns is awaited within the deadline.
const deadline = Date.now() + Number(values.wait) * 1000;
let result;
if (values.eval) {
  while (Date.now() < deadline) {
    try {
      const { result: value } = await send(
        'Runtime.evaluate',
        {
          expression: values.eval,
          awaitPromise: true,
          returnByValue: true,
          userGesture: true,
        },
        Math.max(1000, deadline - Date.now()),
      );
      if (value.type !== 'undefined') {
        result = value.value;
        break;
      }
    } catch (error) {
      if (Date.now() >= deadline) console.error(String(error));
    }
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  console.log(
    typeof result === 'string' ? result : JSON.stringify(result, null, 2),
  );
} else {
  await new Promise((resolve) =>
    setTimeout(resolve, Number(values.wait) * 1000),
  );
}

if (values.screenshot) {
  const { data } = await send('Page.captureScreenshot', { format: 'png' });
  writeFileSync(values.screenshot, Buffer.from(data, 'base64'));
}
socket.close();
