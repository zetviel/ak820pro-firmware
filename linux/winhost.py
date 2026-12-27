"""Windows adapters for the shared GTK application."""
import base64
import ctypes as c
import ctypes.wintypes as wt
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import winreg

ROOT = Path(sys.argv[0]).resolve().parent
EXE = ROOT / 'Ak820Control.exe'
RUN = r'Software\Microsoft\Windows\CurrentVersion\Run'
NAME = 'Ak820Control'
OPEN_EVENT = r'Local\Ak820Control.Gtk.Open'


def autostart(enabled=None):
    if enabled is None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
                return winreg.QueryValueEx(key, NAME)[0] == f'"{EXE}" --tray'
        except FileNotFoundError:
            return False
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        if enabled:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, f'"{EXE}" --tray')
        elif autostart():
            winreg.DeleteValue(key, NAME)


def single_instance(app, glib):
    api = c.WinDLL('kernel32', use_last_error=True)
    api.CreateEventW.argtypes = [c.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
    api.CreateEventW.restype = wt.HANDLE
    api.SetEvent.argtypes = [wt.HANDLE]
    api.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    handle = api.CreateEventW(None, False, False, OPEN_EVENT)
    if not handle:
        raise c.WinError(c.get_last_error())
    if c.get_last_error() == 183:
        if '--tray' not in sys.argv:
            api.SetEvent(handle)
        return False

    def check():
        if app.panel and api.WaitForSingleObject(handle, 0) == 0:
            app.panel.open_panel()
        return True

    glib.timeout_add(200, check)
    return True


class Info(c.Structure):
    pass


Info._fields_ = [
    ('path', c.c_char_p), ('vendor', c.c_ushort), ('product', c.c_ushort),
    ('serial', c.c_wchar_p), ('release', c.c_ushort), ('maker', c.c_wchar_p),
    ('name', c.c_wchar_p), ('page', c.c_ushort), ('usage', c.c_ushort),
    ('interface', c.c_int), ('next', c.POINTER(Info)),
]


def load_hid():
    dll = next(Path(sys.executable).parent.glob('*hidapi*.dll'))
    lib = c.CDLL(str(dll))
    lib.hid_enumerate.argtypes = [c.c_ushort, c.c_ushort]
    lib.hid_enumerate.restype = c.POINTER(Info)
    lib.hid_free_enumeration.argtypes = [c.POINTER(Info)]
    lib.hid_open_path.argtypes = [c.c_char_p]
    lib.hid_open_path.restype = c.c_void_p
    lib.hid_close.argtypes = [c.c_void_p]
    lib.hid_write.argtypes = [c.c_void_p, c.c_char_p, c.c_size_t]
    lib.hid_read_timeout.argtypes = [c.c_void_p, c.c_void_p, c.c_size_t, c.c_int]
    return lib


hid = load_hid()


def devices():
    found = {}
    head = node = hid.hid_enumerate(0x0c45, 0)
    try:
        while node:
            item = node.contents
            if item.product in (0x8009, 0xfdfd) and (item.page, item.usage) == (0xff60, 0x61):
                found[f'{item.product:04X}'] = item.path
            node = item.next
    finally:
        hid.hid_free_enumeration(head)
    return found


class Transport:
    def __init__(self, path):
        self.path = path
        self.handle = hid.hid_open_path(path)
        if not self.handle:
            raise OSError('Не удалось открыть Raw HID')

    def close(self):
        hid.hid_close(self.handle)

    def send(self, data):
        packet = b'\0' + bytes(data).ljust(32, b'\0')
        if len(packet) != 33 or hid.hid_write(self.handle, packet, 33) != 33:
            raise OSError('Ошибка записи HID')

    def receive(self):
        buf = c.create_string_buffer(33)
        n = hid.hid_read_timeout(self.handle, buf, len(buf), 600)
        if not n:
            raise TimeoutError('Нет ответа VIA')
        if n < 0:
            raise OSError('Ошибка чтения HID')
        return buf.raw[1:] if n == 33 and buf[0] == b'\0' else buf.raw[:n]


def sensors(service):
    while True:
        service.usb.wait()
        try:
            with subprocess.Popen([str(EXE), '--sensors', str(os.getpid())], stdout=subprocess.PIPE,
                                  creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                service.helper = proc
                seen = 0
                try:
                    for line in proc.stdout:
                        if not service.usb.is_set():
                            break
                        data = json.loads(line)
                        if 'volume' in data:
                            service.volume = tuple(data['volume'])
                        elif 'stats' in data:
                            service.sys_stats = tuple(data['stats'])
                        elif 'cover' in data:
                            service.jpeg = data['cover'], base64.b64decode(data['jpeg'])
                        elif 'song' in data:
                            seen = time.monotonic()
                            song = tuple(data['song'])
                            old, service.song = service.song, song
                            if (old and old[-1]) != song[-1]:
                                service.cover_wake.set()
                        elif data.get('empty') and time.monotonic() - seen > 1.5:
                            service.song = None
                finally:
                    proc.terminate()
                    service.helper = None
        except (OSError, ValueError) as exc:
            service.status(str(exc))
        time.sleep(2)