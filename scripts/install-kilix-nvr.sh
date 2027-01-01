#!/usr/bin/env bash
# Prepare the exact kilix-nvr camera recorder selected by this Kilix checkout.
set -euo pipefail
# Locate portable.sh without dirname(1): callers may run this on a bare PATH.
case "${BASH_SOURCE[0]}" in */*) . "${BASH_SOURCE[0]%/*}/portable.sh" ;; *) . ./portable.sh ;; esac
umask 077

KILIX_HOME="${KILIX_HOME:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
GPU_TERMINAL_SOURCE_HOME="${GPU_TERMINAL_SOURCE_HOME:-$HOME/.local/gpu_terminal/sources}"
KILIX_NVR_DIR="${KILIX_NVR_DIR:-$GPU_TERMINAL_SOURCE_HOME/kilix-apps/kilix-nvr}"
KILIX_NVR_REPO="${KILIX_NVR_REPO:-https://github.com/itsmygithubacct/kilix-nvr.git}"
KILIX_NVR_AUTO_INSTALL="${KILIX_NVR_AUTO_INSTALL:-1}"
KILIX_NVR_TRUST_EXISTING_CHECKOUT="${KILIX_NVR_TRUST_EXISTING_CHECKOUT:-0}"
KILIX_NVR_KEEP_EXISTING_CHECKOUT="${KILIX_NVR_KEEP_EXISTING_CHECKOUT:-0}"
KILIX_NVR_ALLOW_MUTABLE_REF="${KILIX_NVR_ALLOW_MUTABLE_REF:-0}"

# This full commit is part of Kilix's transitive source closure. Every run
# resolves it — a first-use download and an existing checkout alike — so a moved
# pin reaches machines that already have the component. Set
# KILIX_NVR_KEEP_EXISTING_CHECKOUT=1 to work from a checkout as it is.
KILIX_NVR_DEFAULT_REF=fa37a4f7f8863842955b995a08fa1fef819b4611

die() { printf 'kilix nvr: %s\n' "$*" >&2; exit 1; }
log() { printf 'kilix nvr: %s\n' "$*" >&2; }

usage() {
  cat <<'EOF'
usage: install-kilix-nvr.sh [--print-path|--print-ref]

  --print-path  clone/build as needed, then print the executable path
  --print-ref   print the immutable pinned commit without changing files

Environment:
  KILIX_NVR_REF                    build this commit instead of the pin
  KILIX_NVR_KEEP_EXISTING_CHECKOUT=1
                                   work from an existing checkout as it is; the
                                   resolved ref is not installed
EOF
}

action="${1:---print-path}"
[ $# -eq 0 ] || shift
case "$action" in
  --print-path) ;;
  --print-ref)
    [ $# -eq 0 ] || { usage >&2; exit 2; }
    printf '%s\n' "${KILIX_NVR_REF:-$KILIX_NVR_DEFAULT_REF}"
    exit 0 ;;
  -h|--help)
    usage
    exit 0 ;;
  *)
    usage >&2
    exit 2 ;;
esac
[ $# -eq 0 ] || { usage >&2; exit 2; }
[ "$(id -u)" -ne 0 ] || die "run this installer as the desktop user, not root"

case "$KILIX_NVR_DIR" in
  /*) ;;
  *) die "KILIX_NVR_DIR must be a normalized absolute path: $KILIX_NVR_DIR" ;;
esac
nvr_dir="$(kilix_realpath_m "$KILIX_NVR_DIR" 2>/dev/null)" \
  || die "could not normalize KILIX_NVR_DIR=$KILIX_NVR_DIR"
[ "$nvr_dir" = "$KILIX_NVR_DIR" ] \
  || die "KILIX_NVR_DIR must be normalized and contain no symlink components: $KILIX_NVR_DIR"
case "$nvr_dir" in
  /|"$HOME"|"$GPU_TERMINAL_SOURCE_HOME")
    die "refusing broad kilix-nvr checkout path: $nvr_dir" ;;
esac

for command in git "$(kilix_make_tool)" cc python3; do
  command -v "$command" >/dev/null 2>&1 \
    || die "$command is required (install git, make, a C compiler, and the SQLite, OpenSSL, libpng and zlib development headers)"
done

explicit_ref="${KILIX_NVR_REF:-}"
install_ref="${explicit_ref:-$KILIX_NVR_DEFAULT_REF}"
if ! [[ "$install_ref" =~ ^[0-9a-fA-F]{40}$ ]] \
     && [ "$KILIX_NVR_ALLOW_MUTABLE_REF" != 1 ]; then
  die "KILIX_NVR_REF must be a full 40-character commit SHA (set KILIX_NVR_ALLOW_MUTABLE_REF=1 only to trust a mutable tag/branch)"
fi


# A configured carrier is authoritative. Its helper verifies the selected
# source before any checkout, then rewrites Git to a file-only source pool.
if [ "${KILIX_SOURCE_CARRIER_MANIFEST+x}" = x ] || [ "${KILIX_SOURCE_CARRIER_SHA256+x}" = x ] \
     || [ -e /usr/share/plebian-os/source-carrier/manifest.json ] \
     || [ -L /usr/share/plebian-os/source-carrier/manifest.json ] \
     || [ -e /usr/share/plebian-os/source-carrier/manifest.sha256 ] \
     || [ -L /usr/share/plebian-os/source-carrier/manifest.sha256 ]; then
  carrier_adapter="$KILIX_HOME/scripts/detector-carrier.sh"
  [ -f "$carrier_adapter" ] && [ ! -L "$carrier_adapter" ] \
    || die "the detector source-carrier adapter is unavailable"
  . "$carrier_adapter"
  carrier_parent="$(dirname "$nvr_dir")"
  mkdir -p -- "$carrier_parent" || die "could not create the source parent"
  [ -d "$carrier_parent" ] && [ ! -L "$carrier_parent" ] \
    || die "source parent must be a real directory"
  carrier_keep=0
  case "$KILIX_NVR_KEEP_EXISTING_CHECKOUT" in 1|yes|true|on)
    [ ! -e "$nvr_dir/.git" ] || carrier_keep=1 ;;
  esac
  detector_carrier_prepare "$KILIX_HOME" "$KILIX_NVR_REPO" "$install_ref" \
    "$carrier_parent" "$carrier_keep" || die "offline source carrier refused the request"
fi

build_checkout() {
  local directory="$1" binary
  binary="$directory/build/kilix-nvr"
  if [ ! -f "$directory/Makefile" ] || [ -L "$directory/Makefile" ]; then
    die "missing or unsafe kilix-nvr Makefile: $directory/Makefile"
  fi
  # kilix-nvr is an application over pinned modules - kilix-rtsp for
  # acquisition, kilix-motion-detect for the gate, kilix-mask for zones -
  # and reaches the terminal stack through kilix-rtsp's own closure. A plain
  # clone leaves all of that empty and the build fails on a missing source,
  # so the closure is resolved before anything is compiled. A trusted
  # packaged tree is not a Git checkout and must already carry it.
  if git -C "$directory" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    # Walk every dependency pinned by this tree. Limit each fetch to its
    # own repository so a nested fetch also follows the selected tree.
    git -C "$directory" -c fetch.recurseSubmodules=false submodule update --init --recursive >&2 \
      || die "could not prepare the pinned kilix-nvr module closure"
  fi
  log "building $directory"
  kilix_make --no-print-directory -C "$directory" >&2 \
    || die "build failed (it needs a C toolchain and the SQLite, OpenSSL, libpng and zlib development files; on Debian: sudo apt install build-essential libsqlite3-dev libssl-dev libpng-dev zlib1g-dev)"
  if [ ! -f "$binary" ] || [ -L "$binary" ] || [ ! -x "$binary" ]; then
    die "build did not produce a regular executable: $binary"
  fi
}

checkout_ref() {
  local directory="$1" ref="$2" require_clean="${3:-1}" target
  if [ "$require_clean" = 1 ] \
       && [ -n "$(git -C "$directory" status --porcelain --untracked-files=normal 2>/dev/null)" ]; then
    die "ref checkout refused because $directory has local modifications"
  fi
  # Git can otherwise fetch obsolete submodule commits from intermediate
  # revisions during an upgrade. build_checkout resolves the selected pins.
  git -C "$directory" fetch --no-tags --no-recurse-submodules origin "$ref" >&2 \
    || die "could not fetch KILIX_NVR_REF=$ref"
  target="$(git -C "$directory" rev-parse --verify 'FETCH_HEAD^{commit}' 2>/dev/null)" \
    || die "KILIX_NVR_REF did not resolve to a commit"
  git -C "$directory" checkout --detach "$target" >&2 \
    || die "could not check out KILIX_NVR_REF=$ref"
  [ "$(git -C "$directory" rev-parse --verify HEAD 2>/dev/null)" = "$target" ] \
    || die "kilix-nvr checkout verification failed"
}

# An existing checkout is not exempt from the pin.
#
# Reinstalling from whatever a checkout happened to hold whenever no ref was
# given explicitly meant a moved default reached every fresh install and no
# update. The resolved ref is the one a first-use download would land on and it
# passed the immutable-SHA check above, so both paths now agree.
advance_existing_checkout() {
  local directory="$1" head
  head="$(git -C "$directory" rev-parse HEAD 2>/dev/null || true)"
  case "$KILIX_NVR_KEEP_EXISTING_CHECKOUT" in
    1|yes|true|on)
      log "keeping the existing checkout at ${head:0:12} as asked (KILIX_NVR_KEEP_EXISTING_CHECKOUT=1)"
      log "the resolved ref ${install_ref:0:12} was NOT installed"
      return 0 ;;
  esac
  if [ "${head,,}" = "${install_ref,,}" ]; then
    log "existing checkout is already at the resolved ref ${head:0:12}"
    return 0
  fi
  if [ -n "$(git -C "$directory" status --porcelain --untracked-files=normal 2>/dev/null)" ]; then
    # A tree someone is working in is kept, loudly. Refusing outright would
    # turn one uncommitted file into a failed stack update; moving it silently
    # would throw the work away.
    log "keeping the existing checkout at ${head:0:12}: it has local modifications"
    log "the resolved ref ${install_ref:0:12} was NOT installed; commit, stash or remove them"
    return 0
  fi
  # Keep the installed source and executable together if checkout or build
  # fails. Copy the entire repository so local refs/config and ignored user
  # files survive; only generated build output is discarded in the stage.
  [ -d "$directory/.git" ] && [ ! -L "$directory/.git" ] \
    || die "transactional update requires a standalone Git checkout"
  local update_tmp staged
  update_tmp="$(mktemp -d "$(dirname "$directory")/.kilix-update.XXXXXX")" \
    || die "could not allocate an update stage"
  (
    trap 'rm -rf -- "$update_tmp"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    staged="$update_tmp/checkout"
    cp -a -- "$directory" "$staged" || die "could not stage existing checkout"
    [ "$(git -C "$staged" rev-parse --show-toplevel)" = "$staged" ] \
      || die "staged Git checkout redirects outside its directory"
    checkout_ref "$staged" "$install_ref"
    rm -rf -- "$staged/build"
    build_checkout "$staged"
    # Another checkout/edit during compilation must not be overwritten.
    [ "$(git -C "$directory" rev-parse HEAD)" = "$head" ] \
      && [ -z "$(git -C "$directory" status --porcelain --untracked-files=normal)" ] \
      || die "installed checkout changed while preparing update"
    python3 - "$staged" "$directory" <<'EXCHANGE'
import ctypes
import os
import sys
import errno
import shlex
library = ctypes.CDLL(None, use_errno=True)
rename = getattr(library, "renameat2", None)
error = errno.ENOSYS
if rename is not None:
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                       ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    error = 0
    if rename(-100, os.fsencode(sys.argv[1]), -100, os.fsencode(sys.argv[2]), 2):
        error = ctypes.get_errno()
if error in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP) and not sys.platform.startswith("linux"):
    # FreeBSD has no RENAME_EXCHANGE; the installed checkout is never replaced non-atomically.
    print(f"cannot replace {sys.argv[2]} atomically: this host has no atomic directory "
          "exchange (RENAME_EXCHANGE; FreeBSD has none), and an installed checkout is never "
          "replaced non-atomically. Nothing was changed.\n"
          "To update it, move the installed checkout aside, then run the same install again:\n"
          f"  mv {shlex.quote(sys.argv[2])} {shlex.quote(sys.argv[2] + '.set-aside')}\n"
          "The old checkout is kept, not deleted.", file=sys.stderr)
    raise SystemExit(1)
if error:
    raise OSError(error, os.strerror(error))
EXCHANGE
  )
  update_built=1
  # Said after the checkout, because only then are both commits local enough to
  # compare. A pin that walks a machine backwards is legitimate and must still
  # be visible in the log.
  if [ -n "$head" ] \
       && git -C "$directory" merge-base --is-ancestor \
            "$install_ref" "$head" >/dev/null 2>&1; then
    log "existing checkout REWOUND ${head:0:12} -> ${install_ref:0:12} (the pinned ref is older)"
  else
    log "existing checkout advanced ${head:0:12} -> ${install_ref:0:12}"
  fi
}

if git -C "$nvr_dir" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  checkout_root="$(git -C "$nvr_dir" rev-parse --show-toplevel 2>/dev/null)" \
    || die "could not resolve the kilix-nvr checkout root"
  checkout_root="$(kilix_realpath_m "$checkout_root")"
  [ "$checkout_root" = "$nvr_dir" ] \
    || die "$nvr_dir is nested inside a different Git checkout: $checkout_root"
  if [ -n "${_detector_carrier_tmp:-}" ]; then
    # get-url expands the offline rewrite; compare the stored origin instead.
    origin="$(git -C "$nvr_dir" config --local --get remote.origin.url 2>/dev/null || true)"
  else
    origin="$(git -C "$nvr_dir" remote get-url origin 2>/dev/null || true)"
  fi
  if [ "$origin" != "$KILIX_NVR_REPO" ] \
       && [ "$KILIX_NVR_TRUST_EXISTING_CHECKOUT" != 1 ]; then
    die "$nvr_dir has origin '${origin:-missing}', expected '$KILIX_NVR_REPO' (set KILIX_NVR_TRUST_EXISTING_CHECKOUT=1 only for a trusted checkout)"
  fi
  update_built=0
  advance_existing_checkout "$nvr_dir"
  if [ "$update_built" != 1 ]; then build_checkout "$nvr_dir"; fi
  printf '%s\n' "$nvr_dir/build/kilix-nvr"
  exit 0
fi

if [ -e "$nvr_dir" ] || [ -L "$nvr_dir" ]; then
  if [ "$KILIX_NVR_TRUST_EXISTING_CHECKOUT" != 1 ]; then
    die "$nvr_dir exists but is not a Git checkout"
  fi
  log "using trusted packaged source at $nvr_dir"
  build_checkout "$nvr_dir"
  printf '%s\n' "$nvr_dir/build/kilix-nvr"
  exit 0
fi

case "$KILIX_NVR_AUTO_INSTALL" in
  1|yes|true|on) ;;
  *) die "kilix-nvr is not installed at $nvr_dir; set KILIX_NVR_AUTO_INSTALL=1 to download it" ;;
esac

parent="$(dirname "$nvr_dir")"
mkdir -p -- "$parent" || die "could not create checkout parent: $parent"
if [ ! -d "$parent" ] || [ -L "$parent" ]; then
  die "checkout parent must be a real directory: $parent"
fi

clone_tmp="$(mktemp -d "$parent/.kilix-nvr.clone.XXXXXX")" \
  || die "could not allocate a temporary clone directory"
cleanup() {
  [ -z "${clone_tmp:-}" ] || rm -rf -- "$clone_tmp"
  if [ -n "${_detector_carrier_tmp:-}" ]; then detector_carrier_cleanup; fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

checkout="$clone_tmp/checkout"
log "downloading pinned kilix-nvr $install_ref -> $nvr_dir"
git clone --no-checkout -- "$KILIX_NVR_REPO" "$checkout" >&2 \
  || die "git clone failed ($KILIX_NVR_REPO)"
checkout_ref "$checkout" "$install_ref" 0
build_checkout "$checkout"
if [ -e "$nvr_dir" ] || [ -L "$nvr_dir" ]; then
  die "checkout path appeared while kilix-nvr was being prepared: $nvr_dir"
fi
mv -- "$checkout" "$nvr_dir" || die "could not publish the prepared checkout"
rm -rf -- "$clone_tmp"
clone_tmp=""

printf '%s\n' "$nvr_dir/build/kilix-nvr"
