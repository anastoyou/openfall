# Contributing

Bug reports, ideas and pull requests are welcome. For a larger change, open an issue first
so we can agree on the direction.

## Set up

Install [uv](https://docs.astral.sh/uv/), then:

```
uv sync
uv run openfall                              # the app
uv run pytest -n auto --dist loadfile        # the tests
uv run ruff check openfall tests packaging
uv run python -m tests.try_interface         # the interface with a scripted AI
```

The tests use no AI and none of your data. On a real desktop some of them open a small
window and move the mouse for a moment. On Linux they need `python3-gi` and
`gir1.2-gtk-3.0`, and are skipped without them.

The permanent address with Tailscale is a small Go program in `helper`. You need
[Go](https://go.dev/dl/) to use it from the source code, to change it and to build a package.
The other tests replace it, so they run without:

```
cd helper
go vet ./...
go test ./...
```

[How OpenFall works](docs/architecture.md) shows where things are.

## Guidelines

- Keep it simple: no setting where a good default will do, and no new dependency for
  something small.
- Anything hard to undo needs `Risk.SENSITIVE`.
- Messages say what happened and what to do next, in plain words.
- A feature for one system needs a clear message on the others.
- A new text for people needs its translation in every `openfall/web/words-*.json`. Corrections
  by people who speak the language are very welcome. See
  [Languages](docs/architecture.md#languages).

## Builds and releases

Every push to `main` is tested and built for all systems. The results go to the
[nightly release](https://github.com/anastoyou/openfall/releases/tag/nightly). To publish a
new version, change the number in `openfall/__init__.py` and push.

Build a package for your own system with:

```
uv run --group package python packaging/build.py
```

Installed copies update themselves to the newest release, never to a nightly build. A broken
updater cannot repair itself, so every build lets its own packages do a complete update with
`packaging/check_update.py`. If you change how that works, keep reading the `plan.json` of
older versions: they write it, and the new version reads it.

### iPhone app

It is not a part of the releases, because Apple allows it only with a signature. On a Mac with
Xcode 16 and [XcodeGen](https://github.com/yonaskolb/XcodeGen):

```
export OPENFALL_VERSION=0.4.2
xcodegen --spec mobile/ios/project.yml
open mobile/ios/OpenFall.xcodeproj
```

Choose your own team for both targets under **Signing & Capabilities**, which works with a
free Apple account. If Xcode says that a name is taken, replace `com.openfall.app` everywhere
in `mobile/ios` with a name of your own. Then run it on your iPhone. With a free account it
works for 7 days, and then you run it again. The workflow `ios.yml` checks that it builds.

### Android key

**Optional.** Without a key of its own, each build of the phone app is signed
with a new test key, so phones have to uninstall the old one before an update. To avoid
that, create a key once and keep it safe:

```
keytool -genkeypair -keystore openfall.jks -alias openfall -keyalg RSA -validity 10000
```

Then add two repository secrets: `ANDROID_KEYSTORE_BASE64` with the file in Base64, and
`ANDROID_KEYSTORE_PASSWORD`.
