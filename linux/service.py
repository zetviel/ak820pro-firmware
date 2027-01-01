import datetime
import io
import json
import os
import queue
import shutil
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

WINDOWS = os.name == 'nt'
if WINDOWS:
    import winhost
else:
    import dbus
from PIL import Image
import keyboard as kb
from studio import Studio
from canvas import CanvasController

CONFIG = Path(os.environ['APPDATA']) if WINDOWS else Path(os.getenv('XDG_CONFIG_HOME') or Path.home()/'.config')
HOME = CONFIG/'ak820-control'
CITY = HOME/'weather_city.txt'
CACHE = HOME/'weather.json'
LIMITER_FILE = HOME/'usb_limiter.json'


def load_limiter():
    try:
        if LIMITER_FILE.exists():
            return kb.normalize_limiter(json.loads(LIMITER_FILE.read_text(encoding='utf-8')))
    except (OSError, ValueError, TypeError):
        pass
    return kb.normalize_limiter()


def save_limiter(cfg):
    lim = kb.normalize_limiter(cfg)
    try:
        HOME.mkdir(parents=True, exist_ok=True)
        LIMITER_FILE.write_text(json.dumps(lim, indent=2), encoding='utf-8')
    except OSError:
        pass
    return lim


def download(url, limit=1024*1024):
    with urllib.request.urlopen(url, timeout=5) as response:
        data = response.read(limit+1)
        if len(data)>limit:
            raise ValueError('Слишком большой файл')
        return data


def artwork_pil(url):
    if urllib.parse.urlsplit(url).scheme not in ('https','http','file'):
        return None
    with Image.open(io.BytesIO(download(url,10*1024**2))) as image:
        if image.width*image.height>20000000:
            return None
        return image.convert('RGB')


def artwork_from_pil(image):
    small = image.resize((64,48),Image.Resampling.LANCZOS)
    return b''.join(struct.pack('>H',(r>>3)<<11 | (g>>2)<<5 | b>>3)
                    for r,g,b in struct.iter_unpack('BBB',small.tobytes()))


def artwork(url):
    image = artwork_pil(url)
    return artwork_from_pil(image) if image is not None else None


def forecast(city):
    query = urllib.parse.urlencode(dict(name=city,count=1,language='ru'))
    places = json.loads(download('https://geocoding-api.open-meteo.com/v1/search?'+query))
    if not places.get('results'):
        raise ValueError('Город не найден')
    place = places['results'][0]
    query = urllib.parse.urlencode(dict(latitude=place['latitude'],longitude=place['longitude'],
                                        current='temperature_2m,weather_code'))
    current = json.loads(download('https://api.open-meteo.com/v1/forecast?'+query))['current']
    code = int(current['weather_code'])
    kind,label = 0,'Облачно'
    if code==0: kind,label = 0,'Ясно'
    elif code in (1,2): kind,label = 0,'Малообл'
    elif code in (45,48): kind,label = 1,'Туман'
    elif 51<=code<=67 or 80<=code<=82: kind,label = 2,'Дождь'
    elif 71<=code<=77 or code in (85,86): kind,label = 3,'Снег'
    elif code>=95: kind,label = 2,'Гроза'
    return round(current['temperature_2m']),code,kind,label


def player_state(bus):
    paused = None
    has_mpris = False
    for name in bus.list_names():
        if not name.startswith('org.mpris.MediaPlayer2.'):
            continue
        has_mpris = True
        try:
            obj = bus.get_object(name,'/org/mpris/MediaPlayer2',introspect=False)
            props = obj.GetAll('org.mpris.MediaPlayer2.Player',
                               dbus_interface='org.freedesktop.DBus.Properties',timeout=.5)
            state = props.get('PlaybackStatus')
            info = props.get('Metadata',{})
            if not info.get('xesam:title') or state not in ('Playing','Paused'):
                continue
            def ms(n):
                return min(0xffffffff,max(0,int(n)//1000))
            song = (str(info['xesam:title']),', '.join(info.get('xesam:artist',[])),
                    ms(info.get('mpris:length',0)),state=='Playing',
                    ms(props.get('Position',0)),str(info.get('mpris:artUrl','')))
            if song[3]:
                return song, has_mpris
            paused = paused or song
        except dbus.DBusException:
            continue
    return paused, has_mpris


def player(bus):
    return player_state(bus)[0]


def command(*args):
    return subprocess.check_output(args,stderr=subprocess.DEVNULL,timeout=1,text=True).strip()


def volume():
    if shutil.which('wpctl'):
        value = command('wpctl','get-volume','@DEFAULT_AUDIO_SINK@')
        return min(100,round(float(value.split()[1])*100)), 'MUTED' in value
    sink = json.loads(command('pactl','-f','json','list','sinks'))
    default = command('pactl','get-default-sink')
    item = next(s for s in sink if s['name']==default)
    return min(100,round(max(c['value'] for c in item['volume'].values())*100/65536)),item['mute']


def gpu():
    for card in Path('/sys/class/drm').glob('card*/device'):
        if (card/'gpu_busy_percent').exists():
            sensor = next(card.glob('hwmon/*/temp1_input'),None)
            return int((card/'gpu_busy_percent').read_text()), int(sensor.read_text())//1000 if sensor else 0
    if shutil.which('nvidia-smi'):
        line = command('nvidia-smi','--query-gpu=utilization.gpu,temperature.gpu',
                       '--format=csv,noheader,nounits').splitlines()[0]
        return tuple(map(int,line.split(',')))
    return 255,0


def cpu():
    fields = list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
    return sum(fields),sum(fields[3:5])


def stats_values(prev,cur,graphics):
    total = max(1,cur[0]-prev[0])
    busy = max(0,min(100,round(100*(1-(cur[1]-prev[1])/total))))
    mem = {k:int(v.split()[0]) for k,v in (line.split(':',1) for line in Path('/proc/meminfo').read_text().splitlines())}
    size = mem['MemTotal']
    used = size-mem['MemAvailable']
    return (busy,graphics[0],round(100*used/size),0,graphics[1],
            min(255,round(used/2**20)),min(255,round(size/2**20)))


def stats(prev,cur,graphics):
    return bytes([7,20,1,*stats_values(prev,cur,graphics)])


def configure_music(port):
    # Only requested by the installer. Never rewrite EEPROM on regular startup.
    request = HOME/'setup-music'
    if not request.exists():
        return
    current,_ = kb.read_config(port)
    desired = dict(current,LcdSleepMin=0,MediaRevS=0,KbFlags=current['KbFlags'] & ~12)
    if current!=desired:
        backup = HOME/'before-music.json'
        if not backup.exists():
            backup.write_text(json.dumps(current,indent=2))
        kb.write_config(port,desired)
        if kb.read_config(port)[0]!=desired:
            raise IOError('Настройки экрана не подтверждены')
    request.unlink(missing_ok=True)


class Service:
    def __init__(self, status):
        self.status = status
        self.limiter = load_limiter()
        self.studio = Studio(HOME)
        self.canvas = CanvasController(self.limiter)
        self.jobs = queue.Queue()
        self.refresh = threading.Event()
        self.usb = threading.Event()
        self.song = self.cover = self.cover_pil = self.volume = self.wx = None
        self.sys_stats = None
        self.covers = not (HOME/'text-only').exists()
        self.cover_wake = threading.Event()
        self.graphics = 255,0
        self.weather_status = ''
        self.helper = self.jpeg = None
        if WINDOWS:
            threading.Thread(target=winhost.sensors,args=(self,),daemon=True).start()
            tasks = (self.run,self.images,self.climate)
        else:
            tasks = (self.run,self.music,self.images,self.sound,self.graphics_loop,self.climate)
        for task in tasks:
            threading.Thread(target=task,daemon=True).start()

    def shutdown(self):
        done = threading.Event()
        self.submit('exit',lambda *_:done.set())
        done.wait(.4)
        helper = self.helper
        if helper is not None:
            helper.terminate()

    def music(self):
        bus = None
        seen = 0
        while True:
            self.usb.wait()
            try:
                bus = bus or dbus.SessionBus(private=True)
                song, has_mpris = player_state(bus)
                if song:
                    seen = time.monotonic()
                # Hold Now Playing for 6s if an MPRIS player is still open (buffering/track switch)
                # so the clock never flashes between tracks; revert in 1.5s if player closed.
                grace = 6.0 if has_mpris else 1.5
                if song or time.monotonic()-seen>grace:
                    old,self.song = self.song,song
                    if (old and old[-1])!=(song and song[-1]):
                        self.cover_wake.set()
            except dbus.DBusException:
                bus = None
            except (TypeError,ValueError,OverflowError):
                pass
            time.sleep(.2)

    def images(self):
        # Network timeouts must not block track changes or pause events.
        while True:
            self.cover_wake.wait()
            self.cover_wake.clear()
            song = self.song
            if not self.covers or not song or not song[-1]:
                self.cover = None
                self.cover_pil = None
                continue
            url = song[-1]
            if self.cover and self.cover[0]==url:
                continue
            if self.cover_wake.wait(.06):
                continue
            try:
                if WINDOWS:
                    key, data = self.jpeg
                    if key != url:
                        continue
                    with Image.open(io.BytesIO(data)) as image:
                        pil = image.convert('RGB')
                else:
                    pil = artwork_pil(url)
                data = artwork_from_pil(pil) if pil is not None else None
                if self.song and self.song[-1]==url and self.covers:
                    self.cover_pil = (url,pil) if pil is not None else None
                    self.cover = (url,data)
            except Exception:
                self.cover = None
                self.cover_pil = None
                if not self.cover_wake.wait(15):
                    self.cover_wake.set()

    def sound(self):
        while True:
            self.usb.wait()
            try:
                self.volume = volume()
                if not shutil.which('pactl'):
                    time.sleep(.12)
                    continue
                # PipeWire-Pulse sends events on volume / default output changes.
                with subprocess.Popen(['pactl','subscribe'],stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL,text=True,
                                      env=dict(os.environ,LC_ALL='C')) as proc:
                    try:
                        for line in proc.stdout:
                            if not self.usb.is_set():
                                break
                            if ' on sink ' in line or ' on server ' in line:
                                self.volume = volume()
                    finally:
                        proc.terminate()
                time.sleep(.2)
            except Exception:
                time.sleep(3)

    def graphics_loop(self):
        while True:
            self.usb.wait()
            try:
                self.graphics = gpu()
            except Exception:
                self.graphics = 255,0
            time.sleep(2)

    def climate(self):
        last_city = None
        while True:
            self.refresh.clear()
            delay = 900
            try:
                city = CITY.read_text().strip() if CITY.exists() else ''
                if city!=last_city:
                    last_city,self.wx = city,None
                    self.weather_status = ''
                if city:
                    if CACHE.exists():
                        try:
                            cached = json.loads(CACHE.read_text())
                            if cached[0]==city:
                                self.wx = tuple(cached[1])
                        except (ValueError,IndexError,TypeError):
                            pass
                    self.wx = forecast(city)
                    self.weather_status = f'{city} · {self.wx[0]} °C · {self.wx[3]}'
                    CACHE.write_text(json.dumps([city,self.wx]))
                else:
                    self.wx = None
                    self.weather_status = ''
            except Exception as exc:
                self.weather_status = f'Погода · {exc}'
                delay = 60
            self.refresh.wait(delay)

    def set_limiter(self, cfg):
        lim = save_limiter(cfg)
        self.limiter = lim
        self.canvas.set_limiter(lim)
        return lim

    def submit(self, action, callback):
        self.jobs.put((action,callback))

    def run(self):
        ports = {}
        media = kb.Media(self.limiter)
        check = sync = push = monitor = 0
        previous = None if WINDOWS else cpu()
        last_volume = last_weather = None
        errors = {}
        setup_error = None
        while True:
            now = time.monotonic()
            if now>=check:
                paths = kb.devices()
                for pid in (kb.USB,kb.RF):
                    if pid in ports and ports[pid].path!=paths.get(pid):
                        ports.pop(pid).close()
                    if pid not in ports and pid in paths:
                        try:
                            port = kb.Port(paths[pid])
                            try:
                                if pid==kb.USB:
                                    configure_music(port)
                                    setup_error = None
                            except OSError as exc:
                                setup_error = f'Настройка экрана · {exc}'
                            ports[pid] = port
                            errors.pop(pid,None)
                            sync = push = 0
                            if pid==kb.USB:
                                media = kb.Media(self.limiter)
                                last_volume = None
                                self.studio.disconnect()
                                self.canvas.disconnect()
                                try:
                                    self.canvas.media_revert_s = kb.read_config(port)[0]['MediaRevS']
                                except OSError:
                                    pass
                                self.usb.set()
                        except OSError as exc:
                            label = '2.4 ГГц' if pid==kb.RF else 'USB'
                            errors[pid] = f'{label} · {exc}'
                    if pid not in paths:
                        errors.pop(pid,None)
                if kb.USB not in ports:
                    if self.usb.is_set():
                        self.studio.disconnect()
                        self.canvas.disconnect()
                    self.usb.clear()
                names = [name for pid,name in ((kb.USB,'USB'),(kb.RF,'2.4 ГГц')) if pid in ports]
                if kb.USB in ports and setup_error:
                    names.append(setup_error)
                self.status(' · '.join(names+list(errors.values())+[self.weather_status]).strip(' ·') if names or errors else 'Клавиатура не подключена')
                check = now+2
            try:
                wait = self.canvas.timeout() if (kb.USB in ports and self.canvas.supported) else (media.timeout() if kb.USB in ports else .1)
                if self.studio.supported and kb.USB in ports:
                    if self.studio.visible and not self.canvas.active and media.pending is None:
                        wait = min(wait,max(0,self.studio.mirror.next_poll-time.monotonic()))
                    if self.studio.colors!=self.studio.sent:
                        wait = min(wait,.012)
                action,callback = self.jobs.get(timeout=wait)
            except queue.Empty:
                action = None
            if action:
                pid = None
                try:
                    if action=='exit':
                        if kb.USB in ports:
                            self.canvas.exit_cleanly(ports[kb.USB])
                        result = None
                    elif action=='media':
                        if kb.USB in ports:
                            pid = kb.USB
                            if self.canvas.supported:
                                self.canvas.force_refresh()
                            else:
                                ports[pid].ask(7,18,0)
                        media = kb.Media(self.limiter)
                        result = None
                    elif action in ('sync','refresh'):
                        if not ports:
                            raise IOError('Нет подключения')
                        for pid,port in list(ports.items()):
                            kb.clock(port,pid==kb.RF,datetime.datetime.now())
                        if action=='refresh':
                            self.refresh.set()
                            media = kb.Media(self.limiter)
                            self.canvas.force_refresh()
                            push = 0
                        result = None
                    else:
                        pid = kb.USB
                        if pid not in ports:
                            raise IOError('Для настройки подключите клавиатуру по USB')
                        result = action(ports[pid])
                        if self.canvas.supported:
                            try:
                                self.canvas.media_revert_s = kb.read_config(ports[pid])[0]['MediaRevS']
                            except OSError:
                                pass
                    callback(result,None)
                except Exception as exc:
                    if isinstance(exc,OSError) and pid in ports:
                        ports.pop(pid).close()
                    callback(None,str(exc))
            wx = self.wx
            for pid,port in list(ports.items()):
                try:
                    if now>=sync:
                        kb.clock(port,pid==kb.RF,datetime.datetime.now())
                    if wx and (wx!=last_weather or now>=push):
                        kb.weather(port,pid==kb.RF,*wx)
                    if pid!=kb.USB:
                        continue
                    vol = self.volume
                    self.canvas.renderer.notify_volume(vol)
                    if now>=monitor:
                        if not WINDOWS:
                            cur = cpu()
                            self.sys_stats = stats_values(previous,cur,self.graphics)
                            previous = cur
                        monitor = now+2
                        if self.sys_stats and not self.canvas.supported:
                            port.send(bytes([7,20,1,*self.sys_stats]))
                    song,cover,cpil = self.song,self.cover,self.cover_pil
                    if self.covers and cpil and song and cpil[0]==song[-1]:
                        self.canvas.renderer.set_cover_image(cpil[0],cpil[1])
                    else:
                        self.canvas.renderer.set_cover_image(None,None)
                    canvas_used = self.canvas.tick(port,wx,song,self.covers,self.sys_stats)
                    if not canvas_used:
                        media.set_limiter(self.limiter)
                        if vol and last_volume!=vol:
                            if last_volume is not None:
                                port.send(bytes([7,20,2,*vol]))
                            last_volume = vol
                        media.update(port,song,cover[1] if self.covers and cover and song and cover[0]==song[-1] else None)
                    else:
                        last_volume = vol
                    self.studio.tick(port,media,self.canvas if canvas_used else None)
                except Exception as exc:
                    errors[pid] = str(exc)
                    ports.pop(pid).close()
                    self.status(str(exc))
            if now>=sync:
                sync = now+600
            if wx!=last_weather or now>=push:
                push,last_weather = now+20,wx
