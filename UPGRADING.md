# Upgrading the bundled Jellyfin / FFmpeg / .NET

Fishbowl's APK carries a runtime payload (`app/src/main/assets/jellyfin-bootstrap.tar.gz.part_*`).
It is a Termux `$PREFIX` snapshot holding Jellyfin, jellyfin-ffmpeg, the .NET runtime and the
shared libraries they need. The payload is **not** in git. v1.4.6 only shipped it inside the
release APK, which is why a plain `./gradlew assembleRelease` from source produced an empty app.

## One command

```bash
tools/build-apk.sh
```

This does the following:

1. Downloads the APK from this repo's latest GitHub release (through `gh`, using the `origin` remote) and extracts its runtime as the baseline. Pass a tag, `.apk` or `.tar.gz` as the first argument to use something else.
2. Reads the current Termux apt index and installs the newest builds of `jellyfin-server`,
   `jellyfin-ffmpeg`, `dotnet-host`, `dotnet-runtime-10.0`, `aspnetcore-runtime-10.0`,
   `libskiasharp` and `libesqlite3`, plus every library they depend on (SHA256-checked).
3. Removes dead weight: the .NET 9 SDK and runtime, .NET static `.a` libraries, man pages and docs.
4. Rewrites absolute `/data/data/com.termux/...` symlinks to relative ones, which work under
   `com.fishbowl.app`.
5. Verifies the result: required binaries are present, Jellyfin's target framework matches the
   bundled .NET, and every `NEEDED` shared library resolves.
6. Writes the asset parts plus `runtime.properties`. Gradle turns that file into `BuildConfig`
   fields, which drive the version strings in the UI and the install marker.
7. Builds `app/build/outputs/apk/release/Fishbowl-v<version>-release-universal.apk`.

Why Termux packages: Jellyfin's own releases are built for glibc Linux, but Android uses
Bionic. Termux builds `jellyfin-server` and `jellyfin-ffmpeg` straight from Jellyfin's source
tags (with jellyfin-web), and `.NET` from `dotnet/dotnet`, all for Bionic arm64. v1.4.6
already used these packages.

## Before each new release

- Bump `versionCode`/`versionName` in `app/build.gradle`. The `versionCode` must go up, or the APK
  won't install over the old one.
- After building, publish the APK as a GitHub release (`gh release create vX.Y.Z <apk>`). The next
  build starts from that release automatically.
- Options for `build_payload.py` go after the baseline argument, for example
  `tools/build-apk.sh latest --upgrade-all`:
  - `--upgrade-all`: also refresh every other Termux package in the payload.
  - `--extra pkg ...`: add packages.
  - `--keep pkg ...`: don't remove one of the default-removed packages.
  - `--no-slim`: skip the size reduction.

## Updating an installed phone

Install the new APK over the old one; both are signed with the same key. On launch the app
sees a new payload id (`.jellyfin_initialized_<payloadId>` marker), wipes `$PREFIX`
(`files/usr`) and extracts the new runtime. Libraries, users, the database and config live in
`files/home/...` and are **kept**. Jellyfin runs its own DB migrations on first start, so
back up first: Dashboard → Backups, or copy `files/home/.local/share/jellyfin`.

## .NET version policy

| Option | Verdict |
| --- | --- |
| .NET 10.0.x patch (e.g. 10.0.12 → 10.0.15) | **Do it.** Jellyfin 12.x targets `net10.0`. Patches are security and bug fixes. The builder picks up the latest Termux build. |
| .NET 11 | **Not worth it yet.** It's an STS release (18-month support, vs LTS for 10). Jellyfin 12.4 isn't built for it, so it would only run through roll-forward, which is untested. Switch when Jellyfin itself moves to `net11.0`; the builder's TFM check will tell you. |

## Upgrades applied in 1.4.7–1.4.8 (vs 1.4.6)

| Area | 1.4.6 | 1.4.7 |
| --- | --- | --- |
| Jellyfin server + web | 12.1.0 | 12.4 |
| FFmpeg | 7.1 (Termux jellyfin-ffmpeg 10.11.11-2: never upgraded) | 8.1.3 (jellyfin-ffmpeg 12.4-1) |
| .NET / ASP.NET Core | 10.0.12, plus unused 9.0.19 SDK/runtime | 10.0.15 only |
| Shared libs | — | ~40 security/bug-fix bumps (openssl 3.6.5, zlib 1.4, libpng, libxml2, sqlite, icu 79…) |
| Payload (compressed) | 217 MiB | 157 MiB |
| APK ABIs | arm64, arm, x86, x86_64 (only arm64 can run Jellyfin) | arm64 only (`-PfishbowlAbis=` to change) |
| Runtime update after APK upgrade | Never (fixed marker name, stale runtime kept) | Automatic (marker tied to payload id) |
| Version strings in UI | Hard-coded in ~20 places | From `runtime.properties` → `BuildConfig` |
| Launch flags | `--nonetchange` (rejected by Termux's Jellyfin 12.4: server won't start) | Removed; detection disabled via `JELLYFIN_DetectNetworkChange=false`. The builder now checks every flag the app passes. |
| Source build without payload | Silently produced an APK with no server | Fails with a clear message (`-PallowMissingPayload` to override) |

## Deliberately not changed

- `targetSdkVersion 28`: keep it. Android 10+ blocks executing binaries from app data for
  apps targeting API 29 or higher (W^X), and running `dotnet`/`ffmpeg` from `files/usr` depends on this.
- There is no release workflow. `release.yml` was removed because GitHub Actions can't get the baseline runtime. Releases are built locally with `tools/build-apk.sh` and uploaded with `gh release create`. `build.yml` still runs a payload-less debug build on each push to check that the code compiles.
