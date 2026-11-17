# OldFish

A fork of **[Fishbowl](https://github.com/Suz41/Fishbowl)** v1.4.6 that runs the Jellyfin Media Server natively on Android (ARM64). This fork adds tooling to swap in newer Jellyfin, FFmpeg and .NET releases and package a new APK.

[![Base](https://img.shields.io/badge/Based%20on-Fishbowl%20v1.4.6-blue.svg)](https://github.com/Suz41/Fishbowl/tree/v1.4.6)
[![Jellyfin](https://img.shields.io/badge/Jellyfin-12.4-purple.svg)](https://jellyfin.org)
[![FFmpeg](https://img.shields.io/badge/jellyfin--ffmpeg-8.1.3-green.svg)](https://github.com/jellyfin/jellyfin-ffmpeg)
[![.NET](https://img.shields.io/badge/.NET-10.0.15-512BD4.svg)](https://dotnet.microsoft.com)
[![Platform](https://img.shields.io/badge/Android-5.0%2B%20(ARM64)-3DDC84.svg)](https://android.com)
[![License](https://img.shields.io/badge/License-GPLv3-yellow.svg)](LICENSE.md)

---

## Credits

All of the app itself (UI, server lifecycle, bootstrapper, storage handling, diagnostics) is the work of **[Suz41](https://github.com/Suz41)**, the author of [Fishbowl](https://github.com/Suz41/Fishbowl). OldFish only adds the update/repackaging tooling and the fixes listed below. Thank you for building and open-sourcing it.

Fishbowl itself builds on:
- **[Termux](https://github.com/termux/termux-app)**: the app framework, plus the [termux-packages](https://github.com/termux/termux-packages) Android builds of Jellyfin, jellyfin-ffmpeg, .NET and every native library in the runtime.
- **[Jellyfin](https://github.com/jellyfin)**: the server, the web client and the FFmpeg fork.
- **[.NET](https://github.com/dotnet/dotnet)** by Microsoft and the .NET Foundation.

> [!IMPORTANT]
> OldFish and Fishbowl are unofficial community projects, **not affiliated with or endorsed by Jellyfin, Termux or Microsoft**. Please don't report problems with this build to the Jellyfin developers, the Termux developers or the original Fishbowl author. Open an issue in this repository instead.

---

## What's different from Fishbowl v1.4.6

| | Fishbowl v1.4.6 | OldFish v1.4.8 |
|---|---|---|
| Jellyfin server + web | 12.1.0 | **12.4** |
| FFmpeg | 7.1 (never upgraded with Jellyfin 12) | **8.1.3** (jellyfin-ffmpeg) |
| .NET / ASP.NET Core | 10.0.12, plus an unused .NET 9 SDK and runtime | **10.0.15** only |
| Native libraries | — | about 40 security and bug-fix updates (OpenSSL, zlib, SQLite, libxml2, ICU…) |
| APK size | 338 MB | **197 MB** (ARM64 only, dead weight removed) |
| After installing a new APK | Old runtime kept (install marker had the version hardcoded) | Runtime is **replaced automatically**; your data is kept |
| Version strings in the app | Hardcoded in about 20 places | Generated from `runtime.properties` |
| Building from source | Silently produced an APK with no server inside | Stops with a clear error |
| Symlinks pointing to `/data/data/com.termux/...` | Broken on device | Rewritten as relative links |

---

## Using the app

1. Install `Fishbowl-v1.4.8-release-universal.apk` on an ARM64 Android device (Android 5.0+, 2 GB RAM minimum, 4 GB+ recommended). It installs over Fishbowl 1.4.x because it uses the same signing key.
2. Open the app. On first launch, or after an update, it unpacks the runtime (about 1 GB of free space needed), then starts the server. Wait for **SERVER RUNNING**.
3. Tap **OPEN JELLYFIN** and run the setup wizard, or connect any Jellyfin client to the **LAN Address** shown on the home screen (for example `http://192.168.1.xxx:8096`).

**Before upgrading an existing install, back up your data.** Jellyfin 12.4 updates its database the first time it starts. Use Dashboard → Backups, or copy `files/home/.local/share/jellyfin`.

**Media folders:**
- Internal storage works directly once you grant *All-Files Access*: `/storage/emulated/0/Movies`, `/Music`, `/Download`.
- On USB OTG or SD cards, Android 11+ blocks access outside the app's own folder. Put media in `/storage/<UUID>/Android/data/com.fishbowl.app/files` and use **Settings → Manage Media Storage & Folders → COPY PATH FOR JELLYFIN**.

**Keeping it running:** set battery optimisation to *Unrestricted* (`Apps → Fishbowl → Battery`). OEM skins like MIUI, OneUI and OriginOS kill background apps aggressively otherwise. For 24/7 use, prefer Direct Play over transcoding and keep the device ventilated.

**Privacy:** no trackers, analytics or telemetry. Everything runs locally.

The original [Fishbowl README](https://github.com/Suz41/Fishbowl/blob/v1.4.6/README.md) has full feature, architecture and troubleshooting details. All of it still applies.

---

## Building the APK

### 1. Set up the build machine (Linux x86_64)

These steps were tested on Ubuntu-style Linux. You need about 6 GB of disk space: roughly 2.5 GB for the SDK and NDK, the rest for build files.

**System packages:**
```bash
sudo apt install git curl unzip python3 binutils
```
`binutils` provides `readelf`, which checks that the bundled native libraries resolve. Python must be 3.10 or newer; 3.14+ can also unpack `.zst`-compressed packages.

**JDK 17** (installed under your home directory, no root needed):
```bash
mkdir -p ~/Android && cd ~/Android
curl -L -o jdk.tar.gz "https://api.adoptium.net/v3/binary/latest/17/ga/linux/x64/jdk/hotspot/normal/eclipse"
tar -xzf jdk.tar.gz && rm jdk.tar.gz && mv jdk-17* jdk17
```

**Android command-line tools.** Get the current zip name from <https://developer.android.com/studio#command-line-tools-only>:
```bash
cd ~/Android
curl -L -o clt.zip https://dl.google.com/android/repository/commandlinetools-linux-<VERSION>_latest.zip
mkdir -p sdk/cmdline-tools && unzip -q clt.zip -d sdk/cmdline-tools
mv sdk/cmdline-tools/cmdline-tools sdk/cmdline-tools/latest && rm clt.zip
```

**SDK packages.** `sdkmanager --licenses` shows Google's Android SDK license; read it and accept it yourself:
```bash
export JAVA_HOME=~/Android/jdk17 ANDROID_HOME=~/Android/sdk
~/Android/sdk/cmdline-tools/latest/bin/sdkmanager --licenses
```
```bash
~/Android/sdk/cmdline-tools/latest/bin/sdkmanager "platforms;android-36" "build-tools;36.0.0" "platform-tools" "ndk;29.0.14206865"
```

`tools/build-apk.sh` uses `~/Android/jdk17` and `~/Android/sdk` by default. Set `JAVA_HOME` and `ANDROID_HOME` to use other locations.

### 2. Get the code

```bash
mkdir -p ~/OldFish && cd ~/OldFish
git clone https://github.com/ankitsagwekar/OldFish.git Fishbowl
gh auth login
```

The Jellyfin/.NET/FFmpeg runtime is too large for git, so each build starts from the runtime inside the **APK on this repo's latest GitHub release** and upgrades it. The script downloads that APK for you with the GitHub CLI ([`gh`](https://cli.github.com)), which needs to be logged in because the repo is private. You don't need anything from the original Fishbowl project.

### 3. Build

```bash
cd ~/OldFish/Fishbowl
tools/build-apk.sh
```

The script takes about 3 minutes on the first run. It:
1. Downloads the APK from the latest OldFish release and extracts its runtime as the starting point. This is cached in `build/baseline/`.
2. Pulls the newest Termux Android builds of `jellyfin-server`, `jellyfin-ffmpeg`, `.NET 10` and their dependencies, and checks every download's SHA-256.
3. Removes unused parts of the runtime, fixes broken symlinks, and checks that every native library resolves.
4. Writes the runtime into `app/src/main/assets/` and the bundled versions into `runtime.properties`.
5. Runs `./gradlew assembleRelease`.

To start from something else, pass it as the first argument: a release tag (`tools/build-apk.sh v1.4.8`), a local `.apk`, or an extracted `.tar.gz` payload.

The output is `app/build/outputs/apk/release/Fishbowl-v<version>-release-universal.apk`. A summary of what changed is in `build/runtime/payload-manifest.txt`.

### 4. Releasing a newer version later

When Termux publishes newer Jellyfin, FFmpeg or .NET builds:
1. Bump `versionCode` (it must increase) and `versionName` in `app/build.gradle`.
2. Run `tools/build-apk.sh` again.
3. Commit and push, including the updated `runtime.properties`.
4. Publish a GitHub release with the new APK attached. That APK becomes the starting point for the next build:
   ```bash
   gh release create vX.Y.Z app/build/outputs/apk/release/Fishbowl-vX.Y.Z-release-universal.apk --title "OldFish vX.Y.Z" --notes "..."
   ```

See **[UPGRADING.md](UPGRADING.md)** for builder options (`--upgrade-all`, `--extra`, `--keep`, `--no-slim`), the .NET version policy, and what was deliberately left unchanged. In short: `.NET 10.x` patches are worth taking, `.NET 11` isn't until Jellyfin targets it, and `targetSdkVersion` must stay at 28.

### Other builds

```bash
./gradlew assembleDebug -PallowMissingPayload
```
This is a UI-only debug build with no server inside, used by CI. Add `-PfishbowlAbis=arm64-v8a,armeabi-v7a` to include more CPU architectures.

---

## Directory layout on the device

| Path | Contents |
|---|---|
| `/data/data/com.fishbowl.app/files/usr` | Runtime: Jellyfin, .NET, FFmpeg, native libraries. Replaced on update. |
| `.../files/home/.local/share/jellyfin` | Database, users, watch history. **Kept across updates.** |
| `.../files/home/.config/jellyfin` | Server configuration. **Kept across updates.** |
| `.../files/home/.cache/jellyfin` | Thumbnails and transcode cache |

---

## License

GPLv3, the same as upstream Fishbowl. See [LICENSE.md](LICENSE.md) for the bundled components' licenses. If you share an APK built from this repository, the GPL requires you to make the matching source available.

Original project © [Suz41](https://github.com/Suz41) and Fishbowl contributors. Termux, Jellyfin and .NET belong to their respective authors.
