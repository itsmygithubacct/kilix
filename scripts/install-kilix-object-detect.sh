#!/usr/bin/env bash
# Prepare the exact kilix-look image and video analyzer selected by this Kilix
# checkout.
set -euo pipefail
# Locate portable.sh without dirname(1): callers may run this on a bare PATH.
case "${BASH_SOURCE[0]}" in */*) . "${BASH_SOURCE[0]%/*}/portable.sh" ;; *) . ./portable.sh ;; esac
umask 077

KILIX_HOME="${KILIX_HOME:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
GPU_TERMINAL_SOURCE_HOME="${GPU_TERMINAL_SOURCE_HOME:-$HOME/.local/gpu_terminal/sources}"
KILIX_LOOK_DIR="${KILIX_LOOK_DIR:-$GPU_TERMINAL_SOURCE_HOME/kilix-modules/kilix-object-detect}"
KILIX_LOOK_REPO="${KILIX_LOOK_REPO:-https://github.com/itsmygithubacct/kilix-object-detect.git}"
KILIX_LOOK_AUTO_INSTALL="${KILIX_LOOK_AUTO_INSTALL:-1}"
KILIX_LOOK_TRUST_EXISTING_CHECKOUT="${KILIX_LOOK_TRUST_EXISTING_CHECKOUT:-0}"
KILIX_LOOK_KEEP_EXISTING_CHECKOUT="${KILIX_LOOK_KEEP_EXISTING_CHECKOUT:-0}"
KILIX_LOOK_ALLOW_MUTABLE_REF="${KILIX_LOOK_ALLOW_MUTABLE_REF:-0}"

# This full commit is part of Kilix's transitive source closure. Every run
# resolves it — a first-use download and an existing checkout alike — so a moved
# pin reaches machines that already have the component. Set
# KILIX_LOOK_KEEP_EXISTING_CHECKOUT=1 to work from a checkout as it is.
KILIX_LOOK_DEFAULT_REF=aea80723ff7cf667de567d833c306500d78ba735

die() { printf 'kilix look: %s\n' "$*" >&2; exit 1; }
log() { printf 'kilix look: %s\n' "$*" >&2; }

usage() {
  cat <<'EOF'
usage: install-kilix-object-detect.sh [--print-path|--print-ref]

  --print-path  clone/build as needed, then print the executable path
  --print-ref   print the immutable pinned commit without changing files

Environment:
  KILIX_LOOK_REF                    build this commit instead of the pin
  KILIX_LOOK_KEEP_EXISTING_CHECKOUT=1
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
    printf '%s\n' "${KILIX_LOOK_REF:-$KILIX_LOOK_DEFAULT_REF}"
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

case "$KILIX_LOOK_DIR" in
  /*) ;;
  *) die "KILIX_LOOK_DIR must be a normalized absolute path: $KILIX_LOOK_DIR" ;;
esac
look_dir="$(kilix_realpath_m "$KILIX_LOOK_DIR" 2>/dev/null)" \
  || die "could not normalize KILIX_LOOK_DIR=$KILIX_LOOK_DIR"
[ "$look_dir" = "$KILIX_LOOK_DIR" ] \
  || die "KILIX_LOOK_DIR must be normalized and contain no symlink components: $KILIX_LOOK_DIR"
case "$look_dir" in
  /|"$HOME"|"$GPU_TERMINAL_SOURCE_HOME")
    die "refusing broad kilix-object-detect checkout path: $look_dir" ;;
esac

for command in git "$(kilix_make_tool)" cc python3; do
  command -v "$command" >/dev/null 2>&1 \
    || die "$command is required (install git, make, a C compiler, and sqlite3 and zlib development headers)"
done

explicit_ref="${KILIX_LOOK_REF:-}"
install_ref="${explicit_ref:-$KILIX_LOOK_DEFAULT_REF}"
if ! [[ "$install_ref" =~ ^[0-9a-fA-F]{40}$ ]] \
     && [ "$KILIX_LOOK_ALLOW_MUTABLE_REF" != 1 ]; then
  die "KILIX_LOOK_REF must be a full 40-character commit SHA (set KILIX_LOOK_ALLOW_MUTABLE_REF=1 only to trust a mutable tag/branch)"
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
  carrier_parent="$(dirname "$look_dir")"
  mkdir -p -- "$carrier_parent" || die "could not create the source parent"
  [ -d "$carrier_parent" ] && [ ! -L "$carrier_parent" ] \
    || die "source parent must be a real directory"
  carrier_keep=0
  case "$KILIX_LOOK_KEEP_EXISTING_CHECKOUT" in 1|yes|true|on)
    [ ! -e "$look_dir/.git" ] || carrier_keep=1 ;;
  esac
  detector_carrier_prepare "$KILIX_HOME" "$KILIX_LOOK_REPO" "$install_ref" \
    "$carrier_parent" "$carrier_keep" || die "offline source carrier refused the request"
fi

build_checkout() {
  local directory="$1" binary
  binary="$directory/build/kilix-look"
  if [ ! -f "$directory/Makefile" ] || [ -L "$directory/Makefile" ]; then
    die "missing or unsafe kilix-object-detect Makefile: $directory/Makefile"
  fi
  # kilix-object-detect is a module over pinned modules - kilix-rtsp for
  # decoding, kilix-motion-detect for the gate, kilix-sound-detect for
  # --listen - and reaches the terminal stack through kilix-rtsp's own
  # closure. A plain clone leaves all of that empty and the build fails on a
  # missing source, so the closure is resolved before anything is compiled.
  # A trusted packaged tree is not a Git checkout and must already carry it.
  if git -C "$directory" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    git -C "$directory" submodule update --init --recursive >&2 \
      || die "could not prepare the pinned kilix-object-detect module closure"
  fi
  log "building $directory"
  kilix_make --no-print-directory -C "$directory" >&2 \
    || die "build failed (install a C toolchain and zlib development headers)"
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
  git -C "$directory" fetch --no-tags origin "$ref" >&2 \
    || die "could not fetch KILIX_LOOK_REF=$ref"
  target="$(git -C "$directory" rev-parse --verify 'FETCH_HEAD^{commit}' 2>/dev/null)" \
    || die "KILIX_LOOK_REF did not resolve to a commit"
  git -C "$directory" checkout --detach "$target" >&2 \
    || die "could not check out KILIX_LOOK_REF=$ref"
  [ "$(git -C "$directory" rev-parse --verify HEAD 2>/dev/null)" = "$target" ] \
    || die "kilix-object-detect checkout verification failed"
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
  case "$KILIX_LOOK_KEEP_EXISTING_CHECKOUT" in
    1|yes|true|on)
      log "keeping the existing checkout at ${head:0:12} as asked (KILIX_LOOK_KEEP_EXISTING_CHECKOUT=1)"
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

if git -C "$look_dir" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  checkout_root="$(git -C "$look_dir" rev-parse --show-toplevel 2>/dev/null)" \
    || die "could not resolve the kilix-object-detect checkout root"
  checkout_root="$(kilix_realpath_m "$checkout_root")"
  [ "$checkout_root" = "$look_dir" ] \
    || die "$look_dir is nested inside a different Git checkout: $checkout_root"
  if [ -n "${_detector_carrier_tmp:-}" ]; then
    # get-url expands the offline rewrite; compare the stored origin instead.
    origin="$(git -C "$look_dir" config --local --get remote.origin.url 2>/dev/null || true)"
  else
    origin="$(git -C "$look_dir" remote get-url origin 2>/dev/null || true)"
  fi
  if [ "$origin" != "$KILIX_LOOK_REPO" ] \
       && [ "$KILIX_LOOK_TRUST_EXISTING_CHECKOUT" != 1 ]; then
    die "$look_dir has origin '${origin:-missing}', expected '$KILIX_LOOK_REPO' (set KILIX_LOOK_TRUST_EXISTING_CHECKOUT=1 only for a trusted checkout)"
  fi
  update_built=0
  advance_existing_checkout "$look_dir"
  if [ "$update_built" != 1 ]; then build_checkout "$look_dir"; fi
  printf '%s\n' "$look_dir/build/kilix-look"
  exit 0
fi

if [ -e "$look_dir" ] || [ -L "$look_dir" ]; then
  if [ "$KILIX_LOOK_TRUST_EXISTING_CHECKOUT" != 1 ]; then
    die "$look_dir exists but is not a Git checkout"
  fi
  log "using trusted packaged source at $look_dir"
  build_checkout "$look_dir"
  printf '%s\n' "$look_dir/build/kilix-look"
  exit 0
fi

case "$KILIX_LOOK_AUTO_INSTALL" in
  1|yes|true|on) ;;
  *) die "kilix-object-detect is not installed at $look_dir; set KILIX_LOOK_AUTO_INSTALL=1 to download it" ;;
esac

parent="$(dirname "$look_dir")"
mkdir -p -- "$parent" || die "could not create checkout parent: $parent"
if [ ! -d "$parent" ] || [ -L "$parent" ]; then
  die "checkout parent must be a real directory: $parent"
fi

clone_tmp="$(mktemp -d "$parent/.kilix-object-detect.clone.XXXXXX")" \
  || die "could not allocate a temporary clone directory"
cleanup() {
  [ -z "${clone_tmp:-}" ] || rm -rf -- "$clone_tmp"
  if [ -n "${_detector_carrier_tmp:-}" ]; then detector_carrier_cleanup; fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

checkout="$clone_tmp/checkout"
log "downloading pinned kilix-object-detect $install_ref -> $look_dir"
git clone --no-checkout -- "$KILIX_LOOK_REPO" "$checkout" >&2 \
  || die "git clone failed ($KILIX_LOOK_REPO)"
checkout_ref "$checkout" "$install_ref" 0
build_checkout "$checkout"
if [ -e "$look_dir" ] || [ -L "$look_dir" ]; then
  die "checkout path appeared while kilix-object-detect was being prepared: $look_dir"
fi
mv -- "$checkout" "$look_dir" || die "could not publish the prepared checkout"
rm -rf -- "$clone_tmp"
clone_tmp=""

printf '%s\n' "$look_dir/build/kilix-look"
