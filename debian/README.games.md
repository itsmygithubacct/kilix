# Offline games for Plebian-OS

Kilix Billiards and Kilix Pinball can be installed from the desktop media.
The games are independent packages. Each contains a complete terminal edition
for Linux amd64, the required game data and its own notices. The game's
compiled audio plays offline. The [ElevenLabs Sound Effects terms](https://elevenlabs.io/creative-terms)
apply to the generated material inside the games.

Use a checkout with its pinned Content submodule and a current passing games
report. On the connected preparation host, choose a fresh output directory
outside the source tree and build both packages.

```sh
out=$(mktemp -d)
python3 -I -B debian/game-releases.py build "$out/games" > "$out/games.sha256"
(cd "$out/games" && sha256sum --check ../games.sha256)
debian/make-source.sh "$out"
```

For an offline package build, add `--cache DIRECTORY` to the Python command.
The directory must contain the original terminal release archives. The
packager checks their lengths, SHA-256 digests, game revisions and file
manifests against the independently pinned Content checkout.

Inside the exported Kilix source directory, run the normal amd64 build with
the desktop media option.

```sh
KILIX_PREINSTALL_GAMES=1 dpkg-buildpackage -b -us -uc
```

Include both game packages with the matching Kilix packages in the signed
installer repository **and** the upgrade repository. Verify the resulting
`kilix-native` dependencies with `dpkg-deb -f FILE Depends`. The desktop
task already depends on Kilix. A build without this setting leaves games
on demand. Other architectures retain source installation.

On a fresh desktop with networking disconnected, launch each game from the
Games menu and check the sound. For setup-only checks run

```sh
kilix games play kilix-billiards --setup-only
kilix games play kilix-pinball --setup-only
```

Each selected executable should be under `/usr/lib/kilix/games`. Verify that
a second launch still works without fetching or compiling anything. Record
speaker, controller and display checks separately from the setup result.
