# Plebian-OS 0.2.4 packages, updates and recovery

## Updates

Plebian-OS 0.2.4 uses apt as the updater. Both `pleb update` and `kilix update`
run apt. They do not ask the operator to pick a closure, and they do not write
a release-hop marker. A published package set reaches the machine through apt.
The two commands are wrappers over that updater rather than a second installer.
Release notes for earlier versions describe the flags those versions accepted.
Those older flags are not the update procedure for 0.2.4. When a machine is
already on 0.2.4, bringing its Plebian-OS, Pleb and Kilix packages forward
means running apt by way of `pleb update` or `kilix update`.

## Package ownership

dpkg owns every Plebian-OS, Pleb and Kilix file shipped for 0.2.4. The packages
leave nothing under /usr/local. `dpkg --verify` compares the files dpkg owns
with the packages that installed them, and a clean report is the expected
result on an unmodified installation. A program or document that a person keeps
in a home directory, a source checkout, or another private folder is not one of
those owned files. The verifier does not treat a private copy as a substitute
for the packaged file, and it does not move packaged files into /usr/local.

## Recovery

There is no rollback in Plebian-OS 0.2.4. Recovery from a package that should
not remain is apt remove, followed by a reinstall of the package that should be
present. An in-place upgrade from 0.2.3 to 0.2.4 is not a release requirement.
The conversion tool is best effort and never a gate. Trying that tool, or
stopping after it fails, does not decide whether the 0.2.4 packages themselves
are acceptable. The recovery that 0.2.4 provides is the apt remove and reinstall
pair above, not a return to a previous release image.
