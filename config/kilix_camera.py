"""Local camera menu. Only the explicit preview action starts video capture."""

from __future__ import annotations

import curses
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time

from kilix_sdk import settings

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / 'src'
if (ROOT / 'PACKAGED').exists() or not (ENGINE / 'kitty/kilix_chrome/camera.py').is_file():
    ENGINE = Path(os.environ.get('KILIX_PACKAGED_ENGINE_HOME', '/usr/lib/kilix/engine')) / 'lib/kitty'
sys.path.insert(0, str(ENGINE))
try:
    from kitty.kilix_chrome import camera
    from kitty.kilix_chrome.settings import chrome_enabled, set_chrome_value
finally:
    sys.path.pop(0)


ACCESS_HELPER = Path('/usr/libexec/plebian-os/camera-access')


def request_access(action: str) -> bool:
    """Let sudo handle authentication on the controlling terminal."""
    if action not in ('enable', 'disable'):
        raise ValueError('Invalid camera access request.')
    try:
        info = ACCESS_HELPER.lstat()
    except OSError:
        raise ValueError('Install the Plebian-OS camera helper from plebian-os-tools.') from None
    if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022:
        raise ValueError('Check ownership and permissions of the Plebian-OS camera helper.')
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError('Open a terminal to authorize camera access.')
    curses.def_prog_mode()
    try:
        curses.flushinp()
        curses.endwin()
        print(f'{action.capitalize()} cameras for all apps and users on this computer?')
        print('This change also affects newly connected cameras and survives restart.')
        if action == 'disable':
            print('USB video will disconnect. Close existing streams from other cameras.')
        if input('Continue as administrator? [y/N] ').strip().lower() not in ('y', 'yes'):
            return False
        # No passwords, paths from settings or device names pass through Kilix.
        result = subprocess.run(['/usr/bin/sudo', '-k', '--', str(ACCESS_HELPER), action])
    except (KeyboardInterrupt, EOFError):
        return False
    finally:
        curses.reset_prog_mode()
        curses.flushinp()
    if result.returncode == 3 or camera.INCOMPLETE.is_file():
        raise ValueError('Camera change incomplete. Retry or restore access.')
    if result.returncode or camera.system_disabled() != (action == 'disable'):
        raise ValueError('Camera change cancelled or denied. Administrator access required.')
    return True


class CameraMenu:
    def __init__(self) -> None:
        self.devices: tuple[camera.Camera, ...] = ()
        self.current: camera.Camera | None = None
        self.preview: subprocess.Popen | None = None
        self.next_scan = 0.0
        self.details = False
        self.status = 'Preview stopped'

    def close(self) -> None:
        child = self.preview
        if child is not None:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            self.preview = None
            self.status = 'Preview stopped'

    def refresh(self, force: bool = False) -> None:
        if self.preview is not None:
            code = self.preview.poll()
            if code is not None:
                self.preview = None
                self.status = ('Preview stopped' if code == 0 else
                               'Preview failed. Check the device, desktop and other camera apps.')
        now = time.monotonic()
        if force or now >= self.next_scan:
            self.devices = camera.cameras()
            self.next_scan = now + camera.REFRESH_SECONDS
        current = camera.selected(self.devices)
        if (current != self.current or not camera.preview_allowed() or
                camera.INCOMPLETE.is_file() or not chrome_enabled('KILIX_CHROME_CAMERA')):
            self.close()
        self.current = current

    def rows(self) -> tuple[list[str], list[tuple[str, str]]]:
        self.refresh()
        active = self.current
        incomplete = camera.INCOMPLETE.is_file()
        allowed = active is not None and active.accessible and camera.preview_allowed() and not incomplete
        visible = chrome_enabled('KILIX_CHROME_CAMERA')
        # Keep the actions on fixed rows even when a camera disappears.
        if active is None:
            notes = ['No local camera detected', 'Connect a camera or choose Refresh.', '']
        else:
            name, device, access = active.details()
            notes = [f'{self.devices.index(active) + 1} of {len(self.devices)}  ·  {name}']
            notes += ([device, access] if self.details else
                      [active.node, 'Details shows the driver, connection and device permissions.'])
        notes += [self.status, camera.access_label()]
        disabled = camera.system_disabled()
        start = 'Start preview' if allowed and visible else 'Preview unavailable'
        rows = [
            ('Hide details' if self.details else 'Details', 'details'),
            ('Enable cameras for all apps…', 'enable') if disabled else ('Disable cameras for all apps…', 'disable'),
            ('Stop preview', 'stop') if self.preview else (start, 'start'),
            ('Switch to next camera' if len(self.devices) > 1 else 'Switch camera (no other device)', 'switch'),
            ('Refresh', 'refresh'),
            ('Hide widget', 'hide') if visible else ('Show widget when connected', 'show'),
            ('Allow Kilix previews · on', 'deny-preview') if chrome_enabled('KILIX_CAMERA_PREVIEW') else
            ('Allow Kilix previews · off', 'allow-preview'),
        ]
        if incomplete:
            rows.append(('Retry system access change…', 'disable' if disabled else 'enable'))
        return notes, rows

    def activate(self, action: str) -> str:
        if action in ('hide', 'deny-preview', 'stop'):
            self.close()
        if action == 'details':
            self.details = not self.details
        elif action in ('enable', 'disable'):
            try:
                if not request_access(action):
                    return 'Camera access change cancelled.'
            finally:
                self.refresh(force=True)
            if action == 'disable':
                return 'Cameras disabled. Close any existing non-USB streams.'
            return 'Normal device permissions restored.'
        elif action in ('allow-preview', 'deny-preview'):
            settings.update({'KILIX_CAMERA_PREVIEW': action == 'allow-preview'})
        elif action in ('show', 'hide'):
            settings.update({'KILIX_CHROME_CAMERA': action == 'show'})
        elif action in ('switch', 'start'):
            # Recheck the device shown on the last frame. Never open a replacement
            # automatically, even if it has inherited the same videoN node.
            expected = self.current
            self.refresh(force=True)
            if not self.current:
                raise ValueError('No camera connected.')
            if self.current != expected:
                raise ValueError('Camera changed. Check the selected device and try again.')
            if action == 'switch':
                if len(self.devices) < 2:
                    raise ValueError('No other camera connected.')
                self.close()
                device = self.devices[(self.devices.index(self.current) + 1) % len(self.devices)]
                settings.ensure_file()
                set_chrome_value('KILIX_CAMERA_DEVICE', device.key)
            else:
                self.start()
        elif action not in ('stop', 'refresh'):
            raise ValueError('Unknown camera action.')
        self.refresh(force=True)
        return ''

    def start(self) -> None:
        if self.preview is not None:
            return
        if camera.INCOMPLETE.is_file():
            raise ValueError('Camera access change incomplete. Retry or restore access before previewing.')
        if camera.system_disabled():
            raise ValueError('Enable cameras for all apps first. Administrator access required.')
        if not camera.preview_allowed():
            raise ValueError('Turn on Allow Kilix previews first.')
        if not chrome_enabled('KILIX_CHROME_CAMERA'):
            raise ValueError('Show the camera widget first.')
        if not self.current or not self.current.accessible:
            raise ValueError('This session lacks camera access. Check device permissions.')
        if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
            raise ValueError('Open a desktop session to preview video.')
        player = shutil.which('ffplay', path=os.defpath)
        if not player:
            raise ValueError('Install ffmpeg with ffplay to preview video.')
        # util-linux sets a parent-death signal so a killed popup cannot leave
        # a capture process behind. No shell, microphone, output file or URL.
        command = ['/usr/bin/setpriv', '--pdeathsig', 'KILL', '--', player, '-hide_banner',
                   '-loglevel', 'error', '-an', '-window_title', 'Kilix camera preview',
                   '-f', 'v4l2', '-i', self.current.node]
        self.preview = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
        self.status = 'Preview active  ·  Stop preview or close this menu to end it'
