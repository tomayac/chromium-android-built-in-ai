# Built-in AI APIs for Chromium on Android

Chromium for Android with the
[built-in AI APIs](https://developer.chrome.com/docs/ai/built-in-apis):
`LanguageModel` (the Prompt API), `Summarizer`, `Writer`, `Rewriter`,
`Proofreader`, `Translator`, `LanguageDetector`, and
[`SemanticEmbedder`](https://github.com/explainers-by-googlers/semantic-embedder-api).
Every page gets them, and inference happens on the device:

- **Gemini Nano** through Android's AICore where the device has it.
- **Gemma 4 E2B** through
  [LiteRT-LM](https://github.com/google-ai-edge/LiteRT-LM) everywhere else. The
  app downloads the model from
  [Hugging Face](https://huggingface.co/litert-community/gemma-4-E2B-it-litert-lm)
  the first time a page asks for it, once for all origins.
- **EmbeddingGemma 300M** for `SemanticEmbedder`, through Chrome's AI
  Embeddings component, so vectors are in desktop Chrome's embedding space.
- Chrome's own **language detection model** for `LanguageDetector`, bundled in
  the app.

The browser is called Built-In AI Browser, and follows every Chrome Stable
release. It's the Android sibling of
[Chromium for iOS with built-in AI](https://github.com/tomayac/chromium-ios-built-in-ai).

## Installing

Install Built-In AI Browser from Google Play, or install the universal APK of
the [latest release](https://github.com/tomayac/chromium-android-built-in-ai/releases/latest).
The two are signed with different keys, so one can't update the other. The app
needs a 64-bit Android 10 or later.

The [test page](https://tomayac.github.io/chromium-ios-built-in-ai/apis.html)
exercises the APIs.

## Architecture

The patches in [`patches/`](patches/) apply onto a Chrome Stable tag, one change
each:

1. Name and number builds: the app's name, icon, and a version code per upload.
2. Skip the First Run Experience, which offers sign-in and usage reporting.
3. Keep the browser running when an AICore backend fails.
4. Expose the built-in AI APIs on Android.
5. Built-in configs for the Prompt, Writer, Rewriter, and Proofreader APIs,
   which desktop Chrome gets from its model component.
6. Run the APIs on Gemma through LiteRT-LM where AICore isn't available.
7. Bundle the language detection model, which Chrome downloads only with its
   own API key.
8. Expose `SemanticEmbedder` on Android.
9. Serve `Translator` from the on-device language model, since Chrome's
   TranslateKit library has no Android build.
10. Add the menu item to report AI content, which Google Play requires.
11. Drop the camera, microphone, and media projection foreground service
    types, which Chromium uses on desktop Android only and which Google Play
    would otherwise ask to declare.

Everything else looks and works as in Chromium.

## Repository layout

- `patches/`: the Chromium patches.
- `android-tools/`: the scripts that build, release, and test the browser.
- `site/`: the GitHub Pages site, with the privacy policy and the report form.
- `play/`: the Play Store screenshots.

## Building

The build needs a Chromium checkout for Android (`target_os = ["android"]` in
`.gclient`). [`catch_up.py`](android-tools/catch_up.py) makes a release
checkout of its own, as a git worktree of the main one, applies the patches,
and builds the bundle:

```sh
android-tools/catch_up.py --no-release
```

It uses the GN args of [`release.gn`](android-tools/release.gn), which build
with Chromium's remote build service. Without it, set `use_remoteexec = false`.

## Testing on a device

Install and start the build, forward the DevTools port, and drive pages with
[`cdp.mjs`](android-tools/cdp.mjs):

```sh
out/release/bin/chrome_public_bundle install -d <serial>
out/release/bin/chrome_public_bundle launch -d <serial>
adb -s <serial> forward tcp:9333 localabstract:chrome_devtools_remote
android-tools/cdp.mjs --wait 400 \
  --eval "document.title.endsWith('done') ? document.body.innerText : undefined" \
  https://tomayac.github.io/chromium-ios-built-in-ai/apis.html
```

## Catching up with Chrome

`catch_up.py` asks Chromium Dash for the newest Chrome Android Stable, and when
that's newer than [`released.json`](android-tools/released.json), syncs the
release checkout to it, applies the patches and writes them back, builds, and
hands the bundle to the release workflow. Every stage can run again with
`--from sync|patch|polyfills|build|upload`.

If a patch no longer applies, it stops in the middle of `git am`. Resolve the
conflict, run `git am --continue`, and then `catch_up.py --from patch`.

`--force --respin N` rebuilds a released Chrome version with a version code of
its own. `--internal-only` uploads to Play's internal testing track and
releases nothing else.

## Weekly releases

[`install_weekly_release.sh`](android-tools/install_weekly_release.sh)
installs a systemd user timer that runs
[`auto_release.sh`](android-tools/auto_release.sh) every Monday at 09:00 UTC.
When that run fails, the release watchdog workflow opens an issue with the end
of the log and the command to run by hand. Runs by hand open no issues.

The watchdog also runs every Tuesday. When a Chrome Stable came out before the
last Monday run but isn't released, it opens a reminder, and once the release
is out, it closes its issues again. Start it by hand with `test` checked to
open a test reminder.

## Releasing

The [release workflow](.github/workflows/release.yml) runs
[`ci_release.py`](android-tools/ci_release.py), which signs the bundle with the
upload key, publishes the GitHub release with a universal APK, and submits the
bundle to Google Play with [`play.py`](android-tools/play.py). The two
channels release independently. Play never gets a second submission while it
still reviews one, but a review that has waited a week gives way to the newer
Chrome.

[`ci_secrets.sh`](android-tools/ci_secrets.sh) creates the upload key and sets
the workflow's secrets. The store listing, release notes, screenshots, and
review notes come from `android-tools/play.json`, which stays out of git. See
[`play.example.json`](android-tools/play.example.json) for its fields.

## License

The scripts are licensed under the [Apache License 2.0](LICENSE). The patches
are under Chromium's license.
