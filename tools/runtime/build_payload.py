#!/usr/bin/env python3
"""
Fishbowl runtime payload builder.

Takes the runtime payload shipped in a previous Fishbowl APK (a Termux $PREFIX
snapshot), swaps in the current Termux builds of Jellyfin, jellyfin-ffmpeg and
the .NET runtime (plus every shared library they depend on), slims it down, and
writes the split asset parts that JellyfinBootstrapper extracts on first launch.

    python3 -I tools/runtime/build_payload.py \
        --baseline ../baseline/jellyfin-bootstrap-v1.4.6.tar.gz

Outputs (relative to the repo root):
    app/src/main/assets/jellyfin-bootstrap.tar.gz.part_*   (APK assets)
    runtime.properties                                    (versions -> BuildConfig)
    build/runtime/payload-manifest.txt                    (what changed)

Only Python's standard library is used, plus `readelf` (binutils) for the
optional shared-library check.
"""

import argparse
import gzip
import hashlib
import io
import lzma
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

TERMUX_ROOT = "data/data/com.termux/files/usr"
TERMUX_ABS = "/" + TERMUX_ROOT
DEFAULT_MIRROR = "https://packages-cf.termux.dev/apt/termux-main"
PART_SIZE = 50 * 1024 * 1024  # matches the original 50 MiB split
PART_PREFIX = "jellyfin-bootstrap.tar.gz.part_"

# What Fishbowl actually runs. Everything they depend on is pulled in too.
ROOT_PACKAGES = [
    "jellyfin-server",
    "jellyfin-ffmpeg",
    "dotnet-host",
    "dotnet-runtime-10.0",
    "aspnetcore-runtime-10.0",
    "libskiasharp",
    "libesqlite3",
]

# Hand-placed directories in the old payload that don't match dpkg's records.
# They are wiped and reinstalled from the packages above.
WIPE_DIRS = ["lib/jellyfin", "opt/jellyfin", "lib/dotnet"]

# Old packages Jellyfin 12.x never loads (.NET 9 SDK/runtime, ~45 MB).
DEFAULT_REMOVE = [
    "dotnet-sdk-9.0", "dotnet-runtime-9.0", "aspnetcore-runtime-9.0",
    "aspnetcore-targeting-pack-9.0", "dotnet-apphost-pack-9.0",
    "dotnet-hostfxr-9.0", "dotnet-targeting-pack-9.0", "dotnet-templates-9.0",
    "dotnet-host-9.0",
]

# Flags passed by JellyfinController.java when launching the server (keep in sync).
APP_LAUNCH_FLAGS = ["ffmpeg", "datadir", "configdir", "cachedir", "logdir"]

# Libraries the Android system provides (never shipped in the prefix).
ANDROID_SYSTEM_LIBS = {
    "libc.so", "libm.so", "libdl.so", "liblog.so", "libandroid.so", "libz.so",
    "libEGL.so", "libGLESv1_CM.so", "libGLESv2.so", "libGLESv3.so",
    "libvulkan.so", "libOpenSLES.so", "libjnigraphics.so", "libmediandk.so",
    "libnativewindow.so", "libaaudio.so", "libcamera2ndk.so", "libsync.so",
    "libbinder_ndk.so", "libstdc++.so", "libneuralnetworks.so", "libicu.so",
}


def log(msg):
    print(msg, flush=True)


# --------------------------------------------------------------------------- apt
def parse_stanzas(text):
    out = []
    for block in re.split(r"\n\s*\n", text.strip()):
        fields, key = {}, None
        for line in block.splitlines():
            if line[:1] in (" ", "\t") and key:
                fields[key] += "\n" + line
            elif ":" in line:
                key, _, val = line.partition(":")
                fields[key.strip()] = val.strip()
        if "Package" in fields:
            out.append(fields)
    return out


def format_stanza(fields):
    return "\n".join(f"{k}: {v}" for k, v in fields.items()) + "\n"


def dep_names(field):
    """'a (>= 1), b | c' -> [['a'], ['b', 'c']] (version constraints dropped)."""
    groups = []
    for group in (field or "").split(","):
        alts = [re.sub(r"\s*\(.*?\)|:any", "", a).strip() for a in group.split("|")]
        alts = [a for a in alts if a]
        if alts:
            groups.append(alts)
    return groups


def http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "fishbowl-payload-builder"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def load_index(mirror, arch, cache_dir):
    cache = cache_dir / f"Packages.{arch}"
    if not cache.exists():
        log(f"Fetching package index for {arch} ...")
        cache.write_bytes(http_get(f"{mirror}/dists/stable/main/binary-{arch}/Packages"))
    index, provides = {}, {}
    for st in parse_stanzas(cache.read_text(errors="replace")):
        index[st["Package"]] = st
        for p in dep_names(st.get("Provides")):
            provides.setdefault(p[0], st["Package"])
    return index, provides


def resolve(roots, index, provides):
    want, todo = {}, list(roots)
    while todo:
        name = todo.pop()
        real = name if name in index else provides.get(name)
        if real is None:
            raise SystemExit(f"error: package '{name}' not found in Termux index")
        if real in want:
            continue
        want[real] = index[real]
        for group in dep_names(index[real].get("Depends")) + dep_names(index[real].get("Pre-Depends")):
            pick = next((a for a in group if a in index or a in provides), None)
            if pick is None:
                raise SystemExit(f"error: no candidate for dependency {group} of {real}")
            todo.append(pick)
    return want


# --------------------------------------------------------------------------- deb
def deb_data_tar(deb_bytes):
    if not deb_bytes.startswith(b"!<arch>\n"):
        raise ValueError("not a .deb (ar) archive")
    pos = 8
    while pos < len(deb_bytes):
        hdr = deb_bytes[pos:pos + 60]
        name = hdr[:16].decode().strip().rstrip("/")
        size = int(hdr[48:58].decode().strip())
        body = deb_bytes[pos + 60:pos + 60 + size]
        pos += 60 + size + (size & 1)
        if name.startswith("data.tar"):
            if name.endswith(".xz"):
                body = lzma.decompress(body)
            elif name.endswith(".gz"):
                body = gzip.decompress(body)
            elif name.endswith(".zst"):
                from compression import zstd  # Python 3.14+
                body = zstd.decompress(body)
            return tarfile.open(fileobj=io.BytesIO(body), mode="r:")
    raise ValueError("data.tar not found in .deb")


def relink(target, link_rel):
    """Rewrite an absolute /data/data/com.termux/files/usr/... link to a relative one."""
    if target.startswith(TERMUX_ABS + "/") or target == TERMUX_ABS:
        dest = target[len(TERMUX_ABS):].lstrip("/") or "."
        return os.path.relpath(dest, os.path.dirname(link_rel) or ".")
    return target


def install_deb(tf, stage):
    """Extract a deb's data.tar under stage/, stripping the Termux prefix. Returns file list."""
    installed = []
    for m in tf.getmembers():
        name = m.name.lstrip("./")
        if not name.startswith(TERMUX_ROOT):
            continue  # e.g. ./data/data/com.termux/files/home (not part of $PREFIX)
        rel = name[len(TERMUX_ROOT):].lstrip("/")
        if not rel:
            continue
        if ".." in Path(rel).parts:
            raise SystemExit(f"error: unsafe path in package: {m.name}")
        dst = stage / rel
        if m.isdir():
            dst.mkdir(parents=True, exist_ok=True)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink() or dst.exists():
            if dst.is_dir() and not dst.is_symlink():
                shutil.rmtree(dst)
            else:
                dst.unlink()
        if m.issym():
            os.symlink(relink(m.linkname, rel), dst)
        elif m.islnk():
            src = m.linkname.lstrip("./")[len(TERMUX_ROOT):].lstrip("/")
            shutil.copy2(stage / src, dst)
        elif m.isfile():
            with tf.extractfile(m) as f, open(dst, "wb") as out:
                shutil.copyfileobj(f, out)
            os.chmod(dst, m.mode & 0o7777 or 0o644)
        else:
            continue
        installed.append("/" + TERMUX_ROOT + "/" + rel)
    return installed


def remove_listed(stage, pkg):
    lst = stage / "var/lib/dpkg/info" / f"{pkg}.list"
    if not lst.exists():
        return 0
    n = 0
    for line in lst.read_text().splitlines():
        if not line.startswith(TERMUX_ABS + "/"):
            continue
        p = stage / line[len(TERMUX_ABS) + 1:]
        if (p.is_symlink() or p.is_file()) and not p.is_dir():
            p.unlink()
            n += 1
    for f in (stage / "var/lib/dpkg/info").glob(f"{pkg}.*"):
        f.unlink()
    return n


# --------------------------------------------------------------------------- checks
def elf_needed(path):
    try:
        out = subprocess.run(["readelf", "-d", str(path)], capture_output=True, text=True, check=False).stdout
    except FileNotFoundError:
        return None
    return re.findall(r"\(NEEDED\)\s+Shared library: \[(.+?)\]", out)


def check_libs(stage):
    if shutil.which("readelf") is None:
        log("  (readelf not found, skipping shared-library check)")
        return []
    search = [stage / "lib", stage / "opt/jellyfin/lib"]
    targets = list((stage / "opt/jellyfin/bin").glob("*")) + list((stage / "opt/jellyfin/lib").glob("*.so*"))
    targets += list((stage / "lib/dotnet").rglob("*.so")) + [stage / "lib/dotnet/dotnet"]
    targets += [p for p in (stage / "lib").glob("lib*Sharp.so")] + list((stage / "lib").glob("libe_sqlite3.so"))
    missing = set()
    for t in targets:
        if t.is_symlink() or not t.is_file():
            continue
        for lib in elf_needed(t) or []:
            if lib in ANDROID_SYSTEM_LIBS:
                continue
            if any((d / lib).exists() for d in search + [t.parent]):
                continue
            missing.add(f"{t.relative_to(stage)} -> {lib}")
    return sorted(missing)


def detect_ffmpeg_version(stage):
    for lib in sorted((stage / "opt/jellyfin/lib").glob("libavutil.so*")):
        if lib.is_file() and not lib.is_symlink():
            m = re.search(rb"(\d+\.\d+(?:\.\d+)?)-Jellyfin", lib.read_bytes())
            if m:
                return m.group(1).decode()
    return None


def only_version_dir(path):
    vs = sorted(p.name for p in path.iterdir() if p.is_dir()) if path.exists() else []
    return vs[-1] if vs else "unknown"


# --------------------------------------------------------------------------- main
def main():
    repo = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baseline", required=True, type=Path,
                    help="jellyfin-bootstrap.tar.gz from a previous APK (parts concatenated)")
    ap.add_argument("--mirror", default=DEFAULT_MIRROR, help="Termux apt mirror (default: %(default)s)")
    ap.add_argument("--arch", default="aarch64")
    ap.add_argument("--work", type=Path, default=repo / "build/runtime", help="scratch dir")
    ap.add_argument("--assets", type=Path, default=repo / "app/src/main/assets")
    ap.add_argument("--extra", nargs="*", default=[], help="extra Termux packages to add")
    ap.add_argument("--keep", nargs="*", default=[], help="old packages NOT to remove")
    ap.add_argument("--upgrade-all", action="store_true",
                    help="also upgrade every other Termux package in the baseline")
    ap.add_argument("--no-slim", action="store_true", help="keep static libs, man pages, docs")
    ap.add_argument("--allow-missing-libs", action="store_true")
    args = ap.parse_args()

    work = args.work
    stage = work / "prefix"
    debs = work / "debs"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    debs.mkdir(parents=True, exist_ok=True)

    log(f"[1/7] Unpacking baseline {args.baseline} ...")
    subprocess.run(["tar", "-xzf", str(args.baseline), "-C", str(stage)], check=True)

    status_file = stage / "var/lib/dpkg/status"
    status = {s["Package"]: s for s in parse_stanzas(status_file.read_text(errors="replace"))}
    old_versions = {k: v.get("Version") for k, v in status.items()}

    log("[2/7] Resolving packages ...")
    index, provides = load_index(args.mirror, args.arch, work)
    roots = ROOT_PACKAGES + args.extra
    if args.upgrade_all:
        roots += [p for p in status if p in index]
    want = resolve(roots, index, provides)
    changes = [p for p in sorted(want) if old_versions.get(p) != want[p]["Version"]
               or p in ("jellyfin-server", "jellyfin-ffmpeg", "dotnet-host", "dotnet-host-10.0",
                        "dotnet-hostfxr-10.0", "dotnet-runtime-10.0", "aspnetcore-runtime-10.0")]

    log("[3/7] Removing replaced and unused components ...")
    for d in WIPE_DIRS:
        shutil.rmtree(stage / d, ignore_errors=True)
    removed = [p for p in DEFAULT_REMOVE if p in status and p not in args.keep and p not in want]
    for p in removed + changes:
        remove_listed(stage, p)
    for p in removed:
        status.pop(p, None)

    log(f"[4/7] Installing {len(changes)} package(s) ...")
    for p in changes:
        st = want[p]
        fn = debs / Path(st["Filename"]).name
        if not fn.exists() or hashlib.sha256(fn.read_bytes()).hexdigest() != st["SHA256"]:
            log(f"   download {st['Filename']}")
            data = http_get(f"{args.mirror}/{st['Filename']}")
            if hashlib.sha256(data).hexdigest() != st["SHA256"]:
                raise SystemExit(f"error: SHA256 mismatch for {st['Filename']}")
            fn.write_bytes(data)
        files = install_deb(deb_data_tar(fn.read_bytes()), stage)
        info = stage / "var/lib/dpkg/info"
        info.mkdir(parents=True, exist_ok=True)
        (info / f"{p}.list").write_text("\n".join(files) + "\n")
        new = {k: v for k, v in st.items() if k not in ("Filename", "Size", "SHA256", "MD5sum", "SHA1", "SHA512")}
        new = {"Package": p, "Status": "install ok installed", **{k: v for k, v in new.items() if k != "Package"}}
        status[p] = new
        log(f"   {p}: {old_versions.get(p, '-')} -> {st['Version']}")
    status_file.write_text("\n".join(format_stanza(s) for s in status.values()))

    log("[5/7] Fixing absolute symlinks and slimming ...")
    fixed = 0
    for root, dirs, files in os.walk(stage):
        for n in dirs + files:
            p = Path(root) / n
            if p.is_symlink():
                t = os.readlink(p)
                nt = relink(t, str(p.relative_to(stage)))
                if nt != t:
                    p.unlink()
                    os.symlink(nt, p)
                    fixed += 1
    slim_bytes = 0
    if not args.no_slim:
        junk = list((stage / "lib/dotnet").rglob("*.a")) + list((stage / "lib/dotnet").rglob("*.dbg"))
        junk += [stage / "share/man", stage / "share/doc", stage / "share/info", stage / "opt/jellyfin/include"]
        for j in junk:
            if j.is_dir() and not j.is_symlink():
                slim_bytes += sum(f.stat().st_size for f in j.rglob("*") if f.is_file() and not f.is_symlink())
                shutil.rmtree(j)
            elif j.exists():
                slim_bytes += j.stat().st_size
                j.unlink()
    for exe in ["lib/dotnet/dotnet", "opt/jellyfin/bin/ffmpeg", "opt/jellyfin/bin/ffprobe"]:
        if (stage / exe).exists():
            os.chmod(stage / exe, 0o755)

    log("[6/7] Verifying ...")
    required = ["lib/jellyfin/jellyfin.dll", "lib/dotnet/dotnet", "opt/jellyfin/bin/ffmpeg",
                "lib/dotnet/shared/Microsoft.NETCore.App", "lib/dotnet/shared/Microsoft.AspNetCore.App"]
    miss = [r for r in required if not (stage / r).exists()]
    if miss:
        raise SystemExit(f"error: payload is missing {miss}")
    dotnet_v = only_version_dir(stage / "lib/dotnet/shared/Microsoft.NETCore.App")
    aspnet_v = only_version_dir(stage / "lib/dotnet/shared/Microsoft.AspNetCore.App")
    rc = (stage / "lib/jellyfin/jellyfin.runtimeconfig.json").read_text(errors="replace")
    tfm = re.search(r'"tfm"\s*:\s*"net(\d+)', rc)
    if tfm and not dotnet_v.startswith(tfm.group(1) + "."):
        raise SystemExit(f"error: Jellyfin targets net{tfm.group(1)} but bundled runtime is {dotnet_v}")
    # Command-line flags JellyfinController passes; Termux patches can rename or drop some
    # (e.g. --nonetchange became --netchange), which makes the server refuse to start.
    dll = (stage / "lib/jellyfin/jellyfin.dll").read_bytes()
    bad_flags = [f for f in APP_LAUNCH_FLAGS if f.encode() not in dll]
    if bad_flags:
        raise SystemExit(f"error: bundled Jellyfin no longer accepts --{', --'.join(bad_flags)}; "
                         "update the ProcessBuilder args in JellyfinController.java and APP_LAUNCH_FLAGS")
    missing_libs = check_libs(stage)
    if missing_libs:
        log("   unresolved shared libraries:\n     " + "\n     ".join(missing_libs))
        if not args.allow_missing_libs:
            raise SystemExit("error: fix the above or pass --allow-missing-libs")

    jf_v = want["jellyfin-server"]["Version"].split("-")[0]
    ff_v = detect_ffmpeg_version(stage) or want["jellyfin-ffmpeg"]["Version"]
    # Short hash of every installed package version: any change (even a library-only update)
    # gives a new id, which makes the app re-extract the runtime after an APK update.
    pkg_digest = hashlib.sha256("\n".join(f"{k}={status[k].get('Version')}" for k in sorted(status)).encode()).hexdigest()[:8]
    payload_id = f"jf{want['jellyfin-server']['Version']}_ff{want['jellyfin-ffmpeg']['Version']}_dn{dotnet_v}_{pkg_digest}"
    (stage / "etc").mkdir(exist_ok=True)
    (stage / "etc/fishbowl-runtime.properties").write_text(
        f"payloadId={payload_id}\njellyfin={jf_v}\nffmpeg={ff_v}\ndotnet={dotnet_v}\naspnetcore={aspnet_v}\n")

    log("[7/7] Packing and splitting ...")
    tarball = work / "jellyfin-bootstrap.tar.gz"
    with open(tarball, "wb") as out:
        tar = subprocess.Popen(["tar", "-C", str(stage), "--numeric-owner", "--owner=0", "--group=0",
                                "--sort=name", "-cf", "-", "."], stdout=subprocess.PIPE)
        gz = subprocess.Popen(["pigz" if shutil.which("pigz") else "gzip", "-9n"], stdin=tar.stdout, stdout=out)
        tar.stdout.close()
        if gz.wait() or tar.wait():
            raise SystemExit("error: packing failed")
    args.assets.mkdir(parents=True, exist_ok=True)
    for old in args.assets.glob(PART_PREFIX + "*"):
        old.unlink()
    parts = []
    with open(tarball, "rb") as f:
        i = 0
        while chunk := f.read(PART_SIZE):
            name = PART_PREFIX + "a" + chr(ord("a") + i)
            (args.assets / name).write_bytes(chunk)
            parts.append(name)
            i += 1
    tsize = tarball.stat().st_size

    props = repo / "runtime.properties"
    props.write_text(
        "# Bundled runtime versions. Written by tools/runtime/build_payload.py.\n"
        "# Read by app/build.gradle -> BuildConfig (UI strings + install marker).\n"
        f"runtime.payloadId={payload_id}\n"
        f"runtime.jellyfinVersion={jf_v}\n"
        f"runtime.ffmpegVersion={ff_v}\n"
        f"runtime.dotnetVersion={dotnet_v}\n"
        f"runtime.aspnetcoreVersion={aspnet_v}\n"
        f"runtime.payloadSha256={hashlib.sha256(tarball.read_bytes()).hexdigest()}\n")

    manifest = work / "payload-manifest.txt"
    lines = [f"payloadId: {payload_id}", f"jellyfin: {jf_v}", f"ffmpeg: {ff_v}",
             f"dotnet: {dotnet_v}", f"aspnetcore: {aspnet_v}",
             f"compressed: {tsize / 1048576:.1f} MiB in {len(parts)} parts",
             f"slimmed: {slim_bytes / 1048576:.1f} MiB", f"symlinks fixed: {fixed}",
             "", "removed packages:"] + [f"  {p} {old_versions.get(p)}" for p in removed]
    lines += ["", "installed/upgraded packages:"]
    lines += [f"  {p}: {old_versions.get(p, '-')} -> {want[p]['Version']}" for p in changes]
    manifest.write_text("\n".join(lines) + "\n")
    log("\n" + "\n".join(lines[:8]))
    log(f"\nAssets written to {args.assets}\nVersions written to {props}\nManifest: {manifest}")


if __name__ == "__main__":
    main()
