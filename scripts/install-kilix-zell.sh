#!/usr/bin/env bash
# Install Zell (RPG Desktop) for this user on first use.
#
# Pins are full commit ids from the Kilix 0.2.4 integration. Nothing here is a
# branch name. The command fetches those commits, builds, and publishes into
# the same directory `make install` uses. A decline, a failure, or a killed
# build does not leave a runtime the search will accept.
#
# Search order, first match wins:
#   1. ZELL_NEURONTE_HOME                         explicit override
#   2. /usr/libexec/kilix-zell                    track 12e package
#   3. $GPU_TERMINAL_HOME/.../desktop-apps/kilix-zell
#                                                 this installer and make install
#   4. $GPU_TERMINAL_SOURCE_HOME/kilix-apps/kilix-zell
#                                                 a developer checkout
#   5. /usr/local/share/kilix-zell                the 0.1.1 provisioner runtime
# The package wins over a user build. The user directory counts only when it
# has a complete runtime.json. The other directories count when zell-neuronte
# is a regular executable.
set -euo pipefail
umask 022

KILIX_HOME="${KILIX_HOME:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
GPU_TERMINAL_HOME="${GPU_TERMINAL_HOME:-$HOME/.local/gpu_terminal}"
GPU_TERMINAL_SOURCE_HOME="${GPU_TERMINAL_SOURCE_HOME:-$HOME/.local/gpu_terminal/sources}"
KILIX_ZELL_PACKAGE_DIR="${KILIX_ZELL_PACKAGE_DIR:-/usr/libexec/kilix-zell}"
KILIX_ZELL_LEGACY_DIR="${KILIX_ZELL_LEGACY_DIR:-/usr/local/share/kilix-zell}"
KILIX_ZELL_CACHE="${KILIX_ZELL_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/kilix-zell}"
ZELL_BIN_DIR="${ZELL_BIN_DIR:-$HOME/.local/bin}"
USER_RUNTIME="$GPU_TERMINAL_HOME/kilix/data/desktop-apps/kilix-zell"
EMBED_DEST="$GPU_TERMINAL_HOME/kilix-modules/kilix-embed-pane"
GH=https://github.com/itsmygithubacct
RUNTIME_SCHEMA=kilix.zell.runtime/v1
# Download plus build space for the pinned sources, Neuronte weights, and Zig.
OFFER_SIZE="about 2 GiB of downloads and build space"

# name repo commit
PINS="
kilix-zell        kilix-zell        08cb53ecf1687059d76efd87a20beba4ac97a1b4
kitty-framebuffer kitty-framebuffer 0c7d36696b67a66789cbc64f42d5816e359adf1f
neuronte-sdk      neuronte-sdk      e459d80a78ee7114cbc2ddbcd1111ffb6ed52aef
neuronte-display  neuronte-display  ebb720ecf39c79e89f6ed8c6a562ec429eb9e283
kitty-input       kitty-input       0f009064f3f32c7ea972a3d90de1522eda409e89
soft-raster       soft-raster       2c3a1008b82456a6d96c1c65557e4e396ffcb61c
kilix-secrets     kilix-secrets     3fb45e725e09cb8b37b46f0a2e1d0f69e5544410
kilix-embed-pane  kilix-embed-pane  c907d027b590e34d00943e2dc2cc7496fad07ede
neuronte-v2       neuronte-v2       554049da95466bd7baf78bb380dd95b78d2542b3
neuroterm         neuroterm         0ff803ed2bb9cbbe28255ec7cb43569bac0ab818
"
GHOSTTY_REPO=https://github.com/ghostty-org/ghostty.git
GHOSTTY_REF=b0c421fcd2e290629d4285c181b52fe2f2095f06
ZIG_VERSION=0.16.0
ZIG_URL=https://ziglang.org/download/0.16.0/zig-x86_64-linux-0.16.0.tar.xz
ZIG_SHA256=70e49664a74374b48b51e6f3fdfbf437f6395d42509050588bd49abe52ba3d00

die() { printf 'kilix zell: %s\n' "$*" >&2; exit 1; }
log() { printf 'kilix zell: %s\n' "$*" >&2; }

usage() {
  cat <<'EOF'
usage: install-kilix-zell.sh [--ensure|--print-path|--print-ref|--offer|--reinstall|--remove]

  --ensure      use an installed runtime, or offer to install one
  --print-path  print the runtime directory the search accepts
  --print-ref   print the pinned Zell commit
  --offer       print the size and licences, and change nothing
  --reinstall   offer again, then replace the user runtime
  --remove      remove the user runtime, after a confirmation

A decline exits 10 and leaves no runtime. The track 12e package is never
removed or replaced by this command.
EOF
}

offer_text() {
  cat <<EOF
Zell (RPG Desktop) is not installed.

This install downloads pinned sources and builds them in this account.
Size: $OFFER_SIZE.

Licences:
- Zell: MIT
- Neuronte: MIT, plus the FFmpeg notice shipped with it (LGPL-2.1-or-later)
- libghostty-vt: MIT (Ghostty)
- kilix-secrets: MIT, plus its third-party notices (libsodium ISC, libsystemd LGPL-2.1+)

The full texts are installed with Zell. Zell is not put in a package or an ISO.
A decline installs nothing.
EOF
}

pin_of() {
  local name=$1 line repo commit
  while read -r line repo commit; do
    [ "$line" = "$name" ] || continue
    printf '%s\n' "$commit"
    return 0
  done <<<"$PINS"
  die "no pin for $name"
}

# 0 = accept, 1 = skip, 2 = unsafe
classify() {
  local dir=$1 strict=$2 binary
  [ -n "$dir" ] || return 1
  [ -e "$dir" ] || [ -L "$dir" ] || return 1
  if [ -L "$dir" ]; then
    log "refusing a symlink runtime: $dir"
    return 2
  fi
  [ -d "$dir" ] || return 1
  binary=$dir/zell-neuronte
  if [ -L "$binary" ]; then
    log "refusing a symlink executable: $binary"
    return 2
  fi
  [ -f "$binary" ] && [ -x "$binary" ] || return 1
  if [ "$strict" = strict ]; then
    # An explicit return: a failed check inside this function would otherwise
    # be ignored when the caller is itself a conditional.
    python3 - "$dir" "$RUNTIME_SCHEMA" <<'PY' || return 1
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
schema = sys.argv[2]
binary = root / "zell-neuronte"
version = root / "VERSION"
try:
    manifest = json.loads((root / "runtime.json").read_text())
    info = manifest.get("files", {}).get("zell-neuronte")
except (OSError, ValueError):
    raise SystemExit(1)
if not isinstance(manifest, dict) or manifest.get("schema") != schema:
    raise SystemExit(1)
arch = manifest.get("architecture")
if arch not in (None, "x86_64", "amd64"):
    raise SystemExit(1)
if not isinstance(info, dict) or info.get("bytes") != binary.stat().st_size:
    raise SystemExit(1)
if not version.is_file() or not version.read_text().strip():
    raise SystemExit(1)
PY
  fi
}

# Prints the accepted directory. Exit 0 found, 1 absent, 2 unsafe.
search() {
  local dir status
  if [ -n "${ZELL_NEURONTE_HOME:-}" ]; then
    classify "${ZELL_NEURONTE_HOME}" loose && { printf '%s\n' "${ZELL_NEURONTE_HOME}"; return 0; }
    status=$?
    [ "$status" -eq 1 ] || return 2
  fi
  classify "$KILIX_ZELL_PACKAGE_DIR" loose && { printf '%s\n' "$KILIX_ZELL_PACKAGE_DIR"; return 0; }
  status=$?
  [ "$status" -eq 1 ] || return 2
  classify "$USER_RUNTIME" strict && { printf '%s\n' "$USER_RUNTIME"; return 0; }
  status=$?
  [ "$status" -eq 1 ] || return 2
  for dir in "$GPU_TERMINAL_SOURCE_HOME/kilix-apps/kilix-zell" "$KILIX_ZELL_LEGACY_DIR"; do
    classify "$dir" loose && { printf '%s\n' "$dir"; return 0; }
    status=$?
    [ "$status" -eq 1 ] || return 2
  done
  return 1
}

confirm_yes() {
  local prompt=$1 answer
  case "${KILIX_ZELL_ASSUME_YES:-}" in
    1|yes|true|on) return 0 ;;
  esac
  case "${KILIX_ZELL_ASSUME_NO:-}" in
    1|yes|true|on) return 1 ;;
  esac
  printf '%s' "$prompt" >&2
  IFS= read -r answer || return 1
  case "$answer" in
    y|Y|yes|YES) return 0 ;;
  esac
  return 1
}

require_tools() {
  local tool
  for tool in git make cc python3 curl tar strip uname; do
    command -v "$tool" >/dev/null 2>&1 || die "$tool is required"
  done
}

machine_ok() {
  case "$(uname -m)" in
    x86_64|amd64) return 0 ;;
  esac
  die "Zell has no arm64 runtime"
}

fetch_commit() {
  local name=$1 url=$2 commit=$3 dir=$4
  mkdir -p "$dir"
  if [ ! -d "$dir/.git" ]; then
    git init -q "$dir"
    git -C "$dir" remote add origin "$url"
  fi
  if ! git -C "$dir" cat-file -e "$commit^{commit}" 2>/dev/null; then
    git -C "$dir" fetch -q --no-tags --depth=1 origin "$commit" \
      || die "could not fetch $name at $commit"
  fi
  git -C "$dir" checkout -q --force --detach "$commit"
  git -C "$dir" clean -q -fdx
  if [ -f "$dir/.gitmodules" ]; then
    git -C "$dir" submodule update -q --init --recursive --depth=1 \
      || die "could not fetch submodules of $name"
  fi
  [ "$(git -C "$dir" rev-parse HEAD)" = "$commit" ] || die "$name is not at $commit"
  log "$name ${commit:0:12}"
}

fetch_sources() {
  local name repo commit
  mkdir -p "$KILIX_ZELL_CACHE/src"
  while read -r name repo commit; do
    [ -n "${name:-}" ] || continue
    fetch_commit "$name" "$GH/$repo.git" "$commit" "$KILIX_ZELL_CACHE/src/$name"
  done <<<"$PINS"
  fetch_commit ghostty "$GHOSTTY_REPO" "$GHOSTTY_REF" "$KILIX_ZELL_CACHE/src/ghostty"
}

install_zig() {
  local archive=$KILIX_ZELL_CACHE/zig.tar.xz root=$KILIX_ZELL_CACHE/zig
  local got
  if [ -x "$root/zig" ] && [ "$("$root/zig" version)" = "$ZIG_VERSION" ]; then
    return 0
  fi
  mkdir -p "$KILIX_ZELL_CACHE"
  curl -fsSL --retry 3 -o "$archive.partial" "$ZIG_URL" || die "could not download Zig $ZIG_VERSION"
  mv "$archive.partial" "$archive"
  got=$(python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$archive")
  [ "$got" = "$ZIG_SHA256" ] || die "Zig checksum did not match"
  rm -rf "$root.new"
  mkdir -p "$root.new"
  tar -xJf "$archive" -C "$root.new" --strip-components=1
  [ -x "$root.new/zig" ] || die "Zig archive has no zig executable"
  rm -rf "$root"
  mv "$root.new" "$root"
}

build_ghostty() {
  local prefix=$KILIX_ZELL_CACHE/ghostty zig=$KILIX_ZELL_CACHE/zig/zig
  local real
  if [ -e "$prefix/lib/libghostty-vt.so.0" ] && [ -f "$prefix/include/ghostty/vt.h" ] \
     && [ -f "$prefix/LICENSE" ]; then
    return 0
  fi
  rm -rf "$prefix.new"
  log "building libghostty-vt at ${GHOSTTY_REF:0:12}"
  (cd "$KILIX_ZELL_CACHE/src/ghostty" && "$zig" build -Demit-lib-vt -Doptimize=ReleaseFast --prefix "$prefix.new") \
    || die "libghostty-vt build failed"
  if [ ! -e "$prefix.new/lib/libghostty-vt.so.0" ]; then
    real=$(find "$prefix.new" -type f -name 'libghostty-vt.so*' -print -quit)
    [ -n "$real" ] || die "libghostty-vt build produced no shared library"
    mkdir -p "$prefix.new/lib"
    rm -f "$prefix.new/lib/libghostty-vt.so.0"
    cp -a "$real" "$prefix.new/lib/libghostty-vt.so.0"
  fi
  if [ ! -f "$prefix.new/include/ghostty/vt.h" ]; then
    mkdir -p "$prefix.new/include"
    cp -a "$KILIX_ZELL_CACHE/src/ghostty/include/ghostty" "$prefix.new/include/ghostty"
  fi
  [ -f "$prefix.new/include/ghostty/vt.h" ] || die "libghostty-vt build produced no headers"
  cp -a "$KILIX_ZELL_CACHE/src/ghostty/LICENSE" "$prefix.new/LICENSE"
  rm -rf "$prefix"
  mv "$prefix.new" "$prefix"
}

link_modules() {
  local modules=$KILIX_ZELL_CACHE/modules name
  rm -rf "$modules"
  mkdir -p "$modules"
  for name in kitty-framebuffer neuronte-sdk neuronte-display kitty-input soft-raster kilix-secrets kilix-embed-pane; do
    ln -s "$KILIX_ZELL_CACHE/src/$name" "$modules/$name"
  done
}

# The standalone build owns the service. On a packaged desktop, reuse the
# matching executables and keep the systemd units under package management.
unit_args=(--user-unit-dir "$HOME/.config/systemd/user")

prepare_secrets() {
  local source=$1 jobs=$2 prefix=$3 name info version verification
  if [ ! -f "$KILIX_HOME/PACKAGED" ] || [ "$(cat "$KILIX_HOME/PACKAGED")" != deb ]; then
    log "building kilix-secrets"
    make -s -C "$source" -j"$jobs"
    return
  fi

  # Bind the package source version to the same checkout as its notices.
  read -r name version _ < "$source/debian/changelog"
  [ "$name" = kilix-secrets ] && [[ "$version" =~ ^\([0-9A-Za-z.+:~-]+\)$ ]] \
    || die "cannot identify the pinned kilix-secrets version"
  version=${version:1:-1}
  for name in kilix-secrets libkilix-secrets0; do
    info=$(dpkg-query -W -f='${db:Status-Status} ${source:Version}' "$name" 2>/dev/null) \
      || die "package $name is missing. Repair the desktop packages before installing Zell."
    [ "$info" = "installed $version" ] \
      || die "Zell requires $name from kilix-secrets $version. Update the desktop packages together."
  done
  verification=$(dpkg --verify kilix-secrets libkilix-secrets0) && [ -z "$verification" ] \
    || die "the installed Kilix Secrets files failed verification"
  for name in kilix-secrets kilix-secretsd; do
    [ -f "$prefix/bin/$name" ] && [ -x "$prefix/bin/$name" ] && [ ! -L "$prefix/bin/$name" ] \
      || die "missing or unsafe packaged executable: $name"
  done
  log "using packaged Kilix Secrets $version"
  install -d "$source/build"
  install -m 755 "$prefix/bin/kilix-secrets" "$prefix/bin/kilix-secretsd" "$source/build/"
  unit_args=()
}

build_tree() {
  local src=$KILIX_ZELL_CACHE/src jobs
  jobs=$(nproc 2>/dev/null || echo 1)
  log "building Neuronte"
  make -s -C "$src/neuronte-v2" -j"$jobs" all
  [ -f "$src/neuronte-v2/weights/neuronte-split-v9.nrt" ] || die "Neuronte split-v9 weights are missing"
  [ -f "$src/neuronte-v2/build/libneuronte.so" ] || die "Neuronte build produced no library"
  prepare_secrets "$src/kilix-secrets" "$jobs" /usr
  log "building the embedded-pane module"
  make -s -C "$src/kilix-embed-pane" -j"$jobs" all
  link_modules
  log "building Zell"
  make -s -C "$src/kilix-zell" -j"$jobs" neuronte \
    MODULES="$KILIX_ZELL_CACHE/modules" \
    NEURONTE="$src/neuronte-v2" \
    NEUROTERM_DIR="$src/neuroterm" \
    FB_DIR="$src/kitty-framebuffer" \
    NSDK_DIR="$src/neuronte-sdk" \
    DISPLAY_DIR="$src/neuronte-display"
  [ -x "$src/kilix-zell/zell-neuronte" ] || die "Zell build produced no executable"
}

move_aside_partial() {
  local parent aside
  [ -e "$USER_RUNTIME" ] || [ -L "$USER_RUNTIME" ] || return 0
  if [ -L "$USER_RUNTIME" ]; then
    die "refusing to replace a symlink runtime: $USER_RUNTIME"
  fi
  if classify "$USER_RUNTIME" strict; then
    return 0
  fi
  parent=$(dirname "$USER_RUNTIME")
  mkdir -p "$parent"
  aside=$(mktemp -d "$parent/.zell-rejected.XXXXXX")
  mv "$USER_RUNTIME" "$aside/old" || die "could not move the incomplete runtime aside"
  log "moved an incomplete runtime out of the search path"
  printf '%s\n' "$aside"
}

publish_built() {
  local src=$KILIX_ZELL_CACHE/src aside=""
  aside=$(move_aside_partial) || die "could not prepare the install directory"
  # package_runtime also prints "Installed:" on stdout. The path is this
  # command's only stdout, so that line goes to the log.
  python3 "$src/kilix-zell/tools/package_runtime.py" \
    --modules "$KILIX_ZELL_CACHE/modules" \
    --neuronte "$src/neuronte-v2" \
    --ghostty "$KILIX_ZELL_CACHE/ghostty" \
    --neuronte-sdk "$src/neuronte-sdk" \
    --neuronte-display "$src/neuronte-display" \
    --framebuffer "$src/kitty-framebuffer" \
    --neuroterm "$src/neuroterm" \
    --install "$USER_RUNTIME" \
    --bin-dir "$ZELL_BIN_DIR" \
    "${unit_args[@]}" \
    >&2 || die "could not publish the Zell runtime"
  classify "$USER_RUNTIME" strict || die "published runtime did not pass the search"
  [ -z "$aside" ] || rm -rf "$aside"
  # package_runtime copies Neuronte's MIT licence and not the FFmpeg notice
  # that ships beside it. The offer names that notice, so it is installed too.
  notice=$src/neuronte-v2/LICENSES/FFmpeg-LGPL-2.1-or-later.txt
  [ -f "$notice" ] || die "Neuronte FFmpeg notice is missing"
  cp -a "$notice" "$USER_RUNTIME/licenses/neuronte-ffmpeg-lgpl.txt"
  chmod 644 "$USER_RUNTIME/licenses/neuronte-ffmpeg-lgpl.txt"
  # A missing module leaves the runtime in place. Pane rooms then use PTYs,
  # and a later start does not download again. --reinstall retries the module.
  if ! publish_embed "$src/kilix-embed-pane"; then
    log "the embedded-pane module was not published; Zell will use PTY panes"
  fi
}

publish_embed() {
  local source=$1 stage parent
  parent=$(dirname "$EMBED_DEST")
  mkdir -p "$parent" || return 1
  stage=$(mktemp -d "$parent/.embed-stage.XXXXXX") || return 1
  if [ -L "$EMBED_DEST" ]; then
    log "refusing to replace a symlink embedded-pane module: $EMBED_DEST"
    rm -rf "$stage"
    return 1
  fi
  cp -a "$source" "$stage/module" || { rm -rf "$stage"; return 1; }
  rm -rf "$stage/module/.git"
  pin_of kilix-embed-pane > "$stage/module/PIN"
  if [ -e "$EMBED_DEST" ]; then
    mv "$EMBED_DEST" "$stage/previous"
  fi
  if ! mv "$stage/module" "$EMBED_DEST"; then
    [ ! -d "$stage/previous" ] || mv "$stage/previous" "$EMBED_DEST"
    rm -rf "$stage"
    return 1
  fi
  rm -rf "$stage"
}

publish_fixture() {
  local src=${KILIX_ZELL_FIXTURE}/runtime parent stage aside=""
  [ "${KILIX_ZELL_ALLOW_FIXTURE:-}" = 1 ] || die "KILIX_ZELL_FIXTURE is only for tests"
  [ -d "$src" ] || die "fixture runtime is missing"
  case "${KILIX_ZELL_FAIL_POINT:-}" in
    partial-dest)
      mkdir -p "$USER_RUNTIME"
      printf '#!/bin/sh\nexit 0\n' > "$USER_RUNTIME/zell-neuronte"
      chmod 755 "$USER_RUNTIME/zell-neuronte"
      exit 1 ;;
    before-publish)
      parent=$(dirname "$USER_RUNTIME")
      mkdir -p "$parent"
      stage=$(mktemp -d "$parent/.zell-partial.XXXXXX")
      printf '#!/bin/sh\nexit 0\n' > "$stage/zell-neuronte"
      exit 1 ;;
  esac
  classify "$src" strict || die "fixture runtime is incomplete"
  parent=$(dirname "$USER_RUNTIME")
  mkdir -p "$parent"
  if [ -e "$USER_RUNTIME" ] || [ -L "$USER_RUNTIME" ]; then
    [ ! -L "$USER_RUNTIME" ] || die "refusing to replace a symlink runtime"
    aside=$(mktemp -d "$parent/.zell-previous.XXXXXX")
    mv "$USER_RUNTIME" "$aside/old"
  fi
  stage=$(mktemp -d "$parent/.zell-stage.XXXXXX")
  cp -a "$src" "$stage/app"
  if ! mv "$stage/app" "$USER_RUNTIME"; then
    [ -z "$aside" ] || mv "$aside/old" "$USER_RUNTIME" || true
    rm -rf "$stage"
    die "could not publish the fixture runtime"
  fi
  rm -rf "$stage"
  [ -z "$aside" ] || rm -rf "$aside"
  if [ -x "$USER_RUNTIME/bin/zell" ]; then
    mkdir -p "$ZELL_BIN_DIR"
    ln -sfn "$(realpath --relative-to="$ZELL_BIN_DIR" "$USER_RUNTIME/bin/zell")" "$ZELL_BIN_DIR/zell"
  fi
  if [ -d "${KILIX_ZELL_FIXTURE}/embed" ]; then
    publish_embed "${KILIX_ZELL_FIXTURE}/embed"
  fi
  classify "$USER_RUNTIME" strict || die "published runtime did not pass the search"
}

install_now() {
  local found rc
  set +e
  found=$(search)
  rc=$?
  set -e
  [ "$rc" -ne 2 ] || exit 2
  if [ "$rc" -eq 0 ] && [ "${1:-}" != reinstall ]; then
    printf '%s\n' "$found"
    return 0
  fi
  if [ "$rc" -eq 0 ] && [ "$found" = "$KILIX_ZELL_PACKAGE_DIR" ]; then
    log "the kilix-zell package at $found provides Zell; apt owns updates to it"
    printf '%s\n' "$found"
    return 0
  fi
  offer_text >&2
  if ! confirm_yes "Install Zell (RPG Desktop)? [y/N] "; then
    log "Zell was not installed."
    exit 10
  fi
  [ "$(id -u)" -ne 0 ] || die "run this installer as the desktop user, not root"
  machine_ok
  if [ -n "${KILIX_ZELL_FIXTURE:-}" ]; then
    publish_fixture
  else
    require_tools
    export GIT_TERMINAL_PROMPT=0
    fetch_sources
    install_zig
    build_ghostty
    build_tree
    case "${KILIX_ZELL_FAIL_POINT:-}" in
      before-publish)
        [ "${KILIX_ZELL_ALLOW_FIXTURE:-}" = 1 ] || die "refusing the test fail point"
        exit 1 ;;
    esac
    publish_built
  fi
  log "installed $USER_RUNTIME"
  printf '%s\n' "$USER_RUNTIME"
}

remove_user() {
  local target unit
  if ! confirm_yes "Remove the user-installed Zell runtime? [y/N] "; then
    log "Zell was not removed."
    exit 0
  fi
  if [ -L "$ZELL_BIN_DIR/zell" ]; then
    target=$(readlink -f "$ZELL_BIN_DIR/zell" 2>/dev/null || true)
    case "$target" in
      "$USER_RUNTIME"/*) rm -f "$ZELL_BIN_DIR/zell" ;;
    esac
  fi
  if [ -e "$USER_RUNTIME" ] || [ -L "$USER_RUNTIME" ]; then
    [ ! -L "$USER_RUNTIME" ] || die "refusing to remove a symlink runtime"
    rm -rf "$USER_RUNTIME"
  fi
  if [ -e "$EMBED_DEST" ] || [ -L "$EMBED_DEST" ]; then
    [ ! -L "$EMBED_DEST" ] || die "refusing to remove a symlink module"
    rm -rf "$EMBED_DEST"
  fi
  for unit in "$HOME/.config/systemd/user/kilix-secrets.service" \
              "$HOME/.config/systemd/user/kilix-secrets.socket"; do
    [ -f "$unit" ] && [ ! -L "$unit" ] || continue
    if grep -F -q "$USER_RUNTIME" "$unit"; then
      rm -f "$unit"
    fi
  done
  if [ -x "$KILIX_ZELL_PACKAGE_DIR/zell-neuronte" ]; then
    log "the packaged runtime at $KILIX_ZELL_PACKAGE_DIR is unchanged"
  fi
  log "removed the user-installed Zell runtime"
}

# Allow the build helpers to be exercised without running first use.
if [[ ${BASH_SOURCE[0]} != "$0" ]]; then
  return 0
fi

action=${1:---ensure}
[ $# -eq 0 ] || shift
[ $# -eq 0 ] || { usage >&2; exit 2; }
case "$action" in
  --ensure) install_now ;;
  --reinstall) install_now reinstall ;;
  --print-path)
    found=$(search) || exit $?
    printf '%s\n' "$found" ;;
  --print-ref)
    pin_of kilix-zell ;;
  --offer)
    offer_text
    exit 0 ;;
  --remove)
    remove_user ;;
  -h|--help)
    usage
    exit 0 ;;
  *)
    usage >&2
    exit 2 ;;
esac
