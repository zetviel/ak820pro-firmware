import os
import select
import struct
import time
from pathlib import Path
from layout import KEYS

USB, RF = '8009', 'FDFD'
CONFIG = 'DebounceMs LcdSleepMin RgbSleepMin MediaRevS BtHoldDs TapTermMs KbFlags WeatherFx WeatherFxCount HomeMode'.split()
RGB = 'RgbBri RgbEffect RgbSpd RgbHue RgbSat'.split()

DEFAULT_LIMITER = {'enabled': True, 'pps': 200}
LIMITER_PRESETS = (
    ('Игровой 150/с', {'enabled': True, 'pps': 150}),
    ('Баланс 300/с', {'enabled': True, 'pps': 300}),
    ('Быстрый 600/с', {'enabled': True, 'pps': 600}),
    ('Макс 900/с', {'enabled': True, 'pps': 900}),
)


def normalize_limiter(cfg=None):
    data = dict(DEFAULT_LIMITER)
    if isinstance(cfg, dict):
        if 'enabled' in cfg:
            data['enabled'] = bool(cfg['enabled'])
        if 'pps' in cfg:
            try:
                data['pps'] = max(1, min(1000, int(cfg['pps'])))
            except (TypeError, ValueError):
                pass
        elif 'delay_ms' in cfg:
            # Backward compatibility with legacy delay_ms/burst config
            try:
                d = max(0, int(cfg['delay_ms']))
                b = max(1, int(cfg.get('burst', 1)))
                data['pps'] = 1000 if d == 0 else max(1, min(1000, round((b * 1000.0) / (b + d))))
            except (TypeError, ValueError):
                pass
    return data


def limiter_summary(cfg):
    lim = normalize_limiter(cfg)
    if not lim['enabled'] or lim['pps'] >= 1000:
        return 'Лимитер выключен — макс. скорость USB (~1000 пак/с; в играх возможны пропуски WASD)'
    pps = lim['pps']
    kb_s = (pps * 29.0) / 1024.0
    free_frames = max(0, 1000 - pps)
    free_pct = round(free_frames / 10.0)
    cover_s = 212.0 / pps
    return f'{pps} пак/с (~{kb_s:.1f} КБ/с) · свободно ~{free_pct}% ({free_frames} фр/с) · обложка ~{cover_s:.2f} с'


def devices():
    found = {}
    for node in Path('/sys/class/hidraw').glob('hidraw*'):
        try:
            device = node/'device'
            product = (device/'uevent').read_text().split('HID_ID=0003:00000C45:0000')[-1].splitlines()[0]
            if product in (USB, RF) and (device/'report_descriptor').read_bytes().startswith(b'\x06\x60\xff\x09\x61'):
                found[product] = '/dev/'+node.name
        except (OSError, IndexError):
            continue
    return found


class LinuxTransport:
    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)

    def close(self):
        os.close(self.fd)

    def send(self, data):
        if len(data)>32 or os.write(self.fd, b'\0'+data.ljust(32,b'\0')) != 33:
            raise IOError('Ошибка записи HID')

    def receive(self):
        if not select.select([self.fd], [], [], .6)[0]:
            raise TimeoutError('Нет ответа VIA')
        return os.read(self.fd, 33)


if os.name == 'nt':
    from winhost import Transport, devices
else:
    Transport = LinuxTransport


class Port(Transport):
    def ask(self, *args):
        self.send(bytes(args))
        reply = self.receive()
        size = {4:4,5:4,7:3,8:3,9:2,14:4,15:4,18:4}.get(args[0],1)
        if len(reply)!=32 or reply[:size]!=bytes(args[:size]):
            if reply[:1]==b'\xff':
                raise IOError(f'VIA отклонила команду {bytes(args[:size]).hex(" ")}')
            raise IOError(f'VIA · запрос {bytes(args[:size]).hex(" ")}, ответ {reply[:size].hex(" ")}')
        return reply


def frame(order, length, payload):
    data = bytes([order,length,0])+payload.ljust(28,b'\0')
    return data+bytes([sum(data)&255])


def clock(port, wireless, now):
    date = bytes([now.year-2000,now.month,now.day])
    weekday = now.isoweekday()%7
    hms = bytes([now.hour,now.minute,now.second])
    if wireless:
        port.send(frame(12,16,b'\0\x01Z'+date+hms+bytes([0,weekday,0,0,0,170,85])))
    else:
        port.ask(7,16,1,*date,weekday,*hms)


def weather(port, wireless, temp, code, kind, label):
    text = label.encode()
    if wireless:
        payload = (b'WX'+bytes([1,temp&255,kind])+text[:22]).ljust(27,b'\0')
        payload += bytes([(sum(payload)&255)^165])
        port.send(frame(11,28,payload))
        time.sleep(.02)
        port.send(frame(7,28,payload))
    else:
        port.ask(7,19,1,1,temp&255,code,kind,*text[:24])


class Media:
    # Low-priority cover art transfer paced by the configurable USB rate limiter.
    GAP = .005
    SETTLE = .35

    def __init__(self, limiter=None):
        self.track = self.playing = self.art = self.pending = None
        self.last = self.next_packet = self.stable_at = 0
        self.offset = 0
        self.limiter_enabled = True
        self.pps = 200
        self.gap = 1.0 / self.pps
        if limiter is not None:
            self.set_limiter(limiter)

    def set_limiter(self, limiter):
        lim = normalize_limiter(limiter)
        self.limiter_enabled = lim['enabled']
        self.pps = lim['pps']
        self.gap = (1.0 / self.pps) if (self.limiter_enabled and self.pps < 1000) else 0.0

    def timeout(self):
        if self.pending is None:
            return .04
        return min(.04,max(0,self.next_packet-time.monotonic()))

    def update(self, port, song, cover=None):
        if not song:
            if self.track is not None:
                port.ask(7,18,0)
                self.__init__({'enabled': self.limiter_enabled, 'pps': self.pps})
            return
        title,artist,duration,playing,position,_ = song
        # Some players publish the duration a poll later.
        changed = (title,artist)!=self.track
        now = time.monotonic()
        if changed:
            self.pending = None
            self.stable_at = now+self.SETTLE
            if self.art is not None and self.art!=cover:
                port.ask(7,18,0)
                self.art = None
            for cmd, value in enumerate((title,artist),2):
                data = value.encode()[:80].decode(errors='ignore').encode()
                for off in range(0,max(1,len(data)),28):
                    port.send(bytes([7,18,cmd,off])+data[off:off+28])
        complete = False
        if cover is None:
            if self.pending is not None:
                self.pending = None
                changed = True  # finish an interrupted transfer with MC_STATE
        elif cover!=self.art and cover!=self.pending and now>=self.stable_at:
            self.pending,self.offset = cover,0
        if self.pending is not None and now>=self.next_packet and playing==self.playing:
            if self.gap >= 0.002:
                off = self.offset
                chunk = self.pending[off:off+29]
                port.send(struct.pack('<BH',126,off)+chunk)
                self.next_packet = time.monotonic() + self.gap
                self.offset += len(chunk)
                if self.offset==len(self.pending):
                    self.art,self.pending = self.pending,None
                    complete = True
            else:
                max_batch = 8 if self.gap <= 0.0 else 4
                sent = 0
                while self.pending is not None and sent < max_batch and (self.gap <= 0.0 or now >= self.next_packet):
                    off = self.offset
                    chunk = self.pending[off:off+29]
                    port.send(struct.pack('<BH',126,off)+chunk)
                    self.offset += len(chunk)
                    sent += 1
                    if self.offset==len(self.pending):
                        self.art,self.pending = self.pending,None
                        complete = True
                        break
                    if self.gap > 0.0:
                        t_now = time.monotonic()
                        if t_now - self.next_packet > self.gap * 2:
                            self.next_packet = t_now + self.gap
                        else:
                            self.next_packet += self.gap
                        now = t_now
                if self.gap <= 0.0:
                    self.next_packet = time.monotonic()
        if changed or complete or playing!=self.playing or (
                playing and self.pending is None and now-self.last>=2):
            port.ask(7,18,1,playing,*struct.pack('<II',position,duration))
            self.last = now
        self.track,self.playing = (title,artist),playing


def read_config(port):
    r = port.ask(8,17,1)
    return dict(zip(CONFIG,struct.unpack('<5BHB',r[3:11])+tuple(r[16:19]))),r


def write_config(port,profile):
    port.ask(7,17,1,*struct.pack('<5BH4B',*(profile[k] for k in CONFIG)))


def read_rgb(port):
    values = [port.ask(8,3,i)[3] for i in (1,2,3)]
    return dict(zip(RGB,values+list(port.ask(8,3,4)[3:5])))


def write_rgb(port,desired,save=False):
    current = read_rgb(port)
    effect = desired['RgbEffect']
    hsv = ('RgbBri','RgbHue','RgbSat')
    # QMK ignores HSV writes when disabled. Disable last, even for off presets.
    temporary = not effect and not current['RgbEffect'] and any(
        current[k]!=desired[k] for k in hsv)
    if temporary or (effect and effect!=current['RgbEffect']):
        port.ask(7,3,2,effect or 1)
    if current['RgbBri']!=desired['RgbBri']:
        port.ask(7,3,1,desired['RgbBri'])
    if current['RgbSpd']!=desired['RgbSpd']:
        port.ask(7,3,3,desired['RgbSpd'])
    if any(current[k]!=desired[k] for k in hsv[1:]):
        port.ask(7,3,4,desired['RgbHue'],desired['RgbSat'])
    if not effect and (temporary or current['RgbEffect']):
        port.ask(7,3,2,0)
    actual = read_rgb(port)
    diff = [f'{k}: {desired[k]} → {actual[k]}' for k in RGB if actual[k]!=desired[k]]
    if diff:
        raise ValueError('Клавиатура вернула другие значения · '+', '.join(diff))
    if save:
        port.ask(9,3)
    return actual


def read_profile(port):
    profile,r = read_config(port)
    profile['KeymapRaw'] = r[11]
    profile.update(read_rgb(port))
    count = port.ask(12)[1]
    size = int.from_bytes(port.ask(13)[1:3],'big')
    if not (0<count<=32 and count<=size<=4096):
        raise ValueError('Неверный размер памяти макросов')
    data = bytearray()
    for off in range(0,size,28):
        n = min(28,size-off)
        data.extend(port.ask(14,off>>8,off&255,n)[4:4+n])
    profile['Macros'] = [m.decode('latin1') for m in data.split(b'\0')[:count]]
    # QMK dynamic keymap is a big-endian 4 x 6 x 15 matrix.
    matrix = bytearray()
    for off in range(0,720,28):
        n = min(28,720-off)
        matrix.extend(port.ask(18,off>>8,off&255,n)[4:4+n])
    values = struct.unpack('>360H',matrix)
    profile['Keycodes'] = [values[layer*90+row*15+col]
                           for layer in range(4) for row,col,_ in KEYS]
    return profile,size,r[13]


def apply(port, old, profile, size, save_preview=False):
    macros = profile['Macros']
    if len(macros)!=len(old['Macros']) or any('\0' in m for m in macros):
        raise ValueError('Некорректные макросы')
    data = b''.join(m.encode('latin1')+b'\0' for m in macros)
    if len(data)>size:
        raise ValueError(f'Макросы занимают {len(data)} из {size} байт')
    if any(old[k]!=profile[k] for k in CONFIG):
        write_config(port,profile)
    if old['KeymapRaw']!=profile['KeymapRaw']:
        port.ask(7,17,2,profile['KeymapRaw'])
    if save_preview or any(old[k]!=profile[k] for k in RGB):
        write_rgb(port,profile,save=True)
    if macros!=old['Macros']:
        data = data.ljust(size,b'\0')
        for off in range(0,size,28):
            part = data[off:off+28]
            port.ask(15,off>>8,off&255,len(part),*part)
    for i,key in enumerate(profile['Keycodes']):
        if old['Keycodes'][i]!=key:
            r,c,_ = KEYS[i%len(KEYS)]
            port.ask(5,i//len(KEYS),r,c,key>>8,key&255)
