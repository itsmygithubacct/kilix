#!/bin/bash
# make-source.sh OUTDIR : the Debian source tree for this checkout.
#
# Writes OUTDIR/kilix-VERSION/ holding the tracked files of this commit plus
# the submodules named in debian/bundled-submodules, each at the commit this
# checkout pins. Build with `dpkg-buildpackage -b` inside that directory.
#
# Release gate: the tree is written only when scripts/release-gate.py accepts
# the games launch smoke report for this exact source
# (release-artifacts/<version>/games-smoke.json; docs/development.md,
# "Release checklist"). A development build of an UNRELEASED +/~dev version
# may set KILIX_GAMES_GATE=skip; the tree then records that it was not gated.
set -euo pipefail
umask 022
top=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
out=$(mkdir -p "$1" && cd "$1" && pwd -P)
version=$(dpkg-parsechangelog -l "$top/debian/changelog" -S Version)
tree="$out/kilix-$version"
[ ! -e "$tree" ] || { echo "make-source: $tree already exists" >&2; exit 1; }
[ -z "$(git -C "$top" status --porcelain --untracked-files=no)" ] \
  || { echo "make-source: the checkout has uncommitted changes" >&2; exit 1; }
version_re='^[0-9]+([.][0-9]+)*(~rc[0-9]+)?$'
if [ "${KILIX_GAMES_GATE:-}" = skip ]; then
  distribution=$(dpkg-parsechangelog -l "$top/debian/changelog" -S Distribution)
  if [ "$distribution" != UNRELEASED ] || [[ $version =~ $version_re ]]; then
    echo "make-source: KILIX_GAMES_GATE=skip is refused for $version ($distribution)," \
      "a release or RC build" >&2
    exit 1
  fi
  echo "make-source: WARNING: games smoke gate skipped; $version is not a release build" >&2
  gate="skipped: KILIX_GAMES_GATE=skip (development build, not for release)"
else
  python3 "$top/scripts/release-gate.py" --source "$top" verify --committed >&2 \
    || { echo "make-source: refusing to build $version without a passing games smoke" \
              "run on this source (scripts/release-gate.py run)" >&2; exit 1; }
  report=$(python3 "$top/scripts/release-gate.py" --source "$top" path)
  gate="passed: ${report#"$top"/} $(sha256sum "$report" | cut -d' ' -f1)"
fi
mkdir "$tree"
git -C "$top" archive --format=tar HEAD | tar -xf - -C "$tree"
while read -r module; do
  [ -n "$module" ] || continue
  pinned=$(git -C "$top" ls-files -s -- "$module" | awk '$1 == "160000" {print $2}')
  actual=$(git -C "$top/$module" rev-parse HEAD 2>/dev/null || true)
  [ -n "$pinned" ] && [ "$actual" = "$pinned" ] \
    || { echo "make-source: $module is not checked out at its pinned commit" >&2; exit 1; }
  [ -z "$(git -C "$top/$module" status --porcelain --untracked-files=all)" ] \
    || { echo "make-source: $module has local changes" >&2; exit 1; }
  mkdir -p "$tree/$module"
  git -C "$top/$module" archive --format=tar "$pinned" | tar -xf - -C "$tree/$module"
  printf '%s %s\n' "$module" "$pinned" >> "$tree/debian/bundled-submodules.pins"
done < "$top/debian/bundled-submodules"
printf '%s\n' "$gate" > "$tree/debian/games-gate"
echo "$tree"
