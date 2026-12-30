# Plebian-OS 0.2.4 packages, updates and recovery

## Updates

The commands `pleb update` (desktop) and `kilix update` (Kilix) both run apt on Plebian-OS 0.2.4.

Use `pleb update` to bring the installed desktop packages up to date.
Review the proposed changes before accepting them. Apt can also upgrade other
installed Debian packages. To upgrade just the installed Kilix components,
run `kilix update` and restart Kilix when it finishes. Older instructions
about choosing a release or a source checkout do not apply to packaged installs.

## Package ownership

dpkg owns all shipped Plebian-OS, Pleb and Kilix files, with nothing under `/usr/local`. Check these files with `dpkg --verify`.

For example, `dpkg-query -S /usr/bin/kilix` identifies the package that
provides the launcher. To check just that package, run `dpkg --verify kilix`.
An empty report means dpkg found no differences in the files it could check.
The check does not cover your personal settings or copies you keep in a
source checkout.

## Recovery

Plebian-OS 0.2.4 has no rollback. Use `apt remove` and reinstall for package recovery. An in-place upgrade from 0.2.3 is best effort and is not a release requirement.

Review the list of affected packages before confirming a removal. To replace
damaged files in an installed package, use `apt install --reinstall` with
the package name. If configuration stopped partway through, finish it with
`dpkg --configure -a`. Run these package management commands as root.
