"""Live QMK drawing command replay and sparse per-LED overrides."""
import colorsys
import json
import os
import time
from functools import lru_cache
from PIL import Image, ImageDraw


def asset(name):
    return __loader__.get_data(os.path.join(os.path.dirname(__file__), 'assets', name))


def unpack(data, size):
    out = bytearray()
    i = 0
    while len(out)<size:
        n = data[i]
        i += 1
        if n<128:
            out.extend(data[i:i+1]*n)
            i += 1
        else:
            n -= 127
            out.extend(data[i:i+n])
            i += n
    return out[:size]


def rgb565(data,w,h):
    raw = bytearray(w*h*3)
    for i in range(w*h):
        v = data[2*i]*256+data[2*i+1]
        raw[i*3] = v>>8 & 248
        raw[i*3+1] = v>>3 & 252
        raw[i*3+2] = (v & 31)<<3
    return Image.frombytes('RGB',(w,h),bytes(raw))


@lru_cache(None)
def icon(i):
    name = ['fedora','apple','cable','bluetooth','2_4_g'][i]
    data = asset(name+'_icon_24x24.qgf')
    raw = unpack(data[48:],1152) if data[39] else data[48:]
    return rgb565(raw,24,24)


@lru_cache(None)
def font(big):
    f = asset('Iosevka-Regular-30.qff' if big else 'Iosevka-Medium-20.qff')
    chars = {}
    pos = 25
    if f[18]:
        pos += 5
        for cp in range(32,127):
            chars[chr(cp)] = int.from_bytes(f[pos:pos+3],'little')
            pos += 3
    count = int.from_bytes(f[19:21],'little')
    if count:
        pos += 5
        for _ in range(count):
            chars[chr(int.from_bytes(f[pos:pos+3],'little'))] = int.from_bytes(f[pos+3:pos+6],'little')
            pos += 6
    height,bpp = f[17],1<<f[21]
    mask = (1<<bpp)-1
    for ch,val in chars.items():
        width = val&63
        n = width*height
        data = unpack(f[pos+5+(val>>6):],(n*bpp+7)//8)
        pixels = bytes(((data[i*bpp//8]>>(i*bpp%8))&mask)*255//mask for i in range(n))
        chars[ch] = Image.frombytes('L',(width,height),pixels)
    return chars


def hsv(h,s,v):
    return tuple(round(x*255) for x in colorsys.hsv_to_rgb(h/255,s/255,v/255))


class Mirror:
    def __init__(self):
        self.canvas = Image.new('RGB',(128,128))
        self.pending = bytearray()
        self.cover = None
        self.art = Image.new('RGB',(128,96))
        self.drops = []
        self.on = False
        self.need_reset = True
        self.next_poll = self.next_fx = 0
        self.frame = None

    def draw(self,cmd,art):
        painter = ImageDraw.Draw(self.canvas)
        op,x,y = cmd[:3]
        if op==1:
            box = (x,y,cmd[3],cmd[4])
            color = hsv(*cmd[5:8])
            if box==(0,0,127,127):
                self.drops = []
            if box[0]<=box[2] and box[1]<=box[3]:
                painter.rectangle(box,fill=color if cmd[8] else None,outline=color)
        elif op==2:
            face = cmd[3]
            fg = tuple(cmd[4:7]) if face==2 else hsv(*cmd[4:7])
            glyphs = font(face==1)
            for ch in cmd[9:].decode('utf8','replace'):
                mask = glyphs.get(ch)
                if mask is None:
                    continue
                box = (x,y,x+mask.width,y+mask.height)
                if face!=2:
                    self.canvas.paste((cmd[7],)*3,box)
                self.canvas.paste(fg,box,mask)
                x += mask.width
        elif op==3:
            self.canvas.paste(icon(cmd[3]),(x,y))
        elif op==4:
            if art is not None and self.cover!=art:
                self.cover = art
                src = rgb565(art,64,48)
                self.art = src.transform((128,96),Image.Transform.AFFINE,
                    (.5,0,.25,0,.5,.25),Image.Resampling.BILINEAR)
            self.canvas.paste(self.art.crop((0,x-32,128,y-31)),(0,x))
        elif op==5:
            bg = self.art.crop((4,87,125,90)).point(lambda v:min(255,v+36))
            self.canvas.paste(bg,(4,119))
            if x:
                painter.rectangle((4,119,4+x,121),fill=(30,215,96) if y else (120,120,120))

    def feed(self,data,art):
        self.pending.extend(data)
        while self.pending:
            code = self.pending[0]
            if code not in (1,2,3,4,5):
                self.need_reset = True
                self.pending.clear()
                return
            length = (0,9,9,4,3,3)[code]
            if len(self.pending)<length:
                break
            if code==2:
                length += self.pending[8]
            if len(self.pending)<length:
                break
            self.draw(self.pending[:length],art)
            del self.pending[:length]

    def poll(self,port,art):
        now = time.monotonic()
        if now<self.next_poll:
            return
        p = port.ask(8,21,3,int(self.need_reset))
        self.need_reset = False
        self.on = bool(p[3]&1)
        if p[3]&2:
            self.pending.clear()
            self.drops = []
        count = p[4]&127
        self.next_poll = now + (.006 if p[4]&128 else .085)
        self.feed(p[5:5+count],art)
        if self.on and now>=self.next_fx and not p[4]&128:
            self.next_fx = now+.12
            drops = []
            for i in range(0,30,13):
                q = port.ask(8,21,4,i)
                for j in range(min(13,q[3]-i)):
                    x,y = q[5+2*j:7+2*j]
                    if q[4]==1:
                        drops.append(((x,y,x,y+2),(48,160,224)))
                    else:
                        d = int((i+j)%3==0)
                        drops.append(((x,y,x+d,y+d),(192,216,224)))
                if q[3]<=i+13:
                    break
            self.drops = drops
        frame = self.canvas.copy() if self.on else Image.new('RGB',(128,128))
        if self.on:
            painter = ImageDraw.Draw(frame)
            for box,color in self.drops:
                painter.rectangle(box,fill=color)
        self.frame = frame.tobytes()


class Studio:
    def __init__(self,home):
        self.path = home/'per-key.json'
        self.colors = (None,)*81
        if self.path.exists():
            try:
                values = json.loads(self.path.read_text())
                if len(values)==81 and all(v is None or (len(v)==3 and all(type(c)==int and 0<=c<256 for c in v)) for v in values):
                    self.colors = tuple(tuple(v) if v is not None else None for v in values)
            except (ValueError,TypeError,OSError):
                pass
        self.visible = False
        self.disconnect()

    def disconnect(self):
        self.supported = None
        self.sent = None
        self.next_led = 0
        self.mirror = Mirror()

    def save(self):
        tmp = self.path.with_suffix('.new')
        tmp.write_text(json.dumps(self.colors))
        tmp.replace(self.path)

    def tick(self,port,media,canvas=None):
        if self.supported is None:
            try:
                self.supported = port.ask(8,21,1)[3:7]==b'AK\x01Q'
            except OSError as exc:
                if 'отклонила' not in str(exc):
                    raise
                self.supported = False
        if not self.supported:
            return
        now = time.monotonic()
        if self.sent is None:
            port.ask(7,21,2,0)
            self.sent = (None,)*81
        colors = self.colors
        if colors!=self.sent and now>=self.next_led:
            changes = [i for i,c in enumerate(colors) if c!=self.sent[i]][:7]
            items = []
            updated = list(self.sent)
            for i in changes:
                items.extend((i if colors[i] else i|128,*(colors[i] or (0,0,0))))
                updated[i] = colors[i]
            port.ask(7,21,2,len(changes),*items)
            self.sent = tuple(updated)
            self.next_led = now+.012
        if canvas is not None and canvas.active:
            if self.visible:
                self.mirror.on = canvas.display_on
                frame = canvas.diff.shadow_image() if canvas.display_on else Image.new('RGB',(128,128))
                self.mirror.frame = frame.tobytes()
            return
        if self.visible and media.pending is None:
            self.mirror.poll(port,media.art)
        elif not self.visible:
            self.mirror.need_reset = True
