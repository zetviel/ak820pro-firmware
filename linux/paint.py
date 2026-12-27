"""Key hit regions in pixels of the original 1065 x 800 overhead photograph."""
import gi
gi.require_version('Gtk','3.0')
gi.require_version('Gdk','3.0')
from gi.repository import Gtk, Gdk, GdkPixbuf, GLib
from layout import KEYS
from theme import style
from studio import asset

NAMES = [name for r,c,name in KEYS if (r,c)!=(0,14)]


def regions():
    def strip(y,bottom,edges):
        for x,right in zip(edges,edges[1:]):
            yield x+2,y+2,right-2,bottom-2
    yield from strip(198,261,[49,113])
    for left,right in ((125,364),(377,612),(625,859)):
        yield from strip(199,263,[round(left+i*(right-left)/4) for i in range(5)])
    yield 873,205,932,264
    yield from strip(273,335,[50,111,172,232,292,351,410,470,527,583,640,697,754,814,933])
    yield 956,279,1015,334
    yield from strip(334,393,[52,143,203,261,320,378,436,494,552,610,668,726,784,841,931])
    yield 956,339,1013,392
    yield from strip(392,451,[52,158,217,275,334,393,451,509,567,625,683,741,797,930])
    yield 956,398,1011,451
    yield from strip(450,508,[52,186,246,304,362,421,479,537,595,653,711,768,871])
    yield 884,466,942,519
    yield from strip(508,568,[51,128,202,276,638,696,754,812])
    yield from strip(523,582,[825,883,942,1000])


BOXES = list(regions())
assert len(BOXES)==len(NAMES)==81


def hit(x,y):
    for i,(l,t,r,b) in enumerate(BOXES):
        if l<=x<=r and t<=y<=b:
            return i
    return None


def button(label,fn):
    b = Gtk.Button(label=label)
    b.connect('clicked',lambda *_:fn())
    return b


class Paint(Gtk.Box):
    def __init__(self,studio):
        super().__init__(orientation=Gtk.Orientation.VERTICAL,spacing=8,border_width=10)
        self.studio = studio
        self.history = []
        self.start = self.prev = self.hover = None
        self.pix = None
        self.raw = None
        try:
            data = asset('board.jpg')
        except (OSError,KeyError):
            self.photo = None
        else:
            loader = GdkPixbuf.PixbufLoader.new_with_type('jpeg')
            loader.write(data)
            loader.close()
            self.photo = loader.get_pixbuf()
        tools = Gtk.Box(spacing=6)
        self.add(tools)
        color = Gdk.RGBA()
        color.parse('#00caff')
        self.brush = Gtk.ColorButton.new_with_rgba(color)
        self.brush.set_use_alpha(False)
        self.brush.set_title('Цвет кисти')
        tools.add(Gtk.Label(label='Кисть'))
        tools.add(self.brush)
        self.erase = Gtk.ToggleButton(label='Ластик')
        self.brush.connect('color-set',lambda *_:self.erase.set_active(False))
        tools.add(self.erase)
        tools.add(button('Залить',lambda:self.replace((self.color(),)*81)))
        tools.add(button('Очистить',lambda:self.replace((None,)*81)))
        tools.add(button('Отменить',self.undo))
        tools.add(style(button('Сохранить рисунок',self.save),'primary'))
        self.name = Gtk.Label(xalign=1)
        tools.pack_end(self.name,False,False,4)
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_size_request(550,215)
        self.pack_start(self.canvas,True,True,0)
        self.canvas.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK |
                               Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.canvas.connect('draw',self.draw)
        self.canvas.connect('button-press-event',self.press)
        self.canvas.connect('button-release-event',self.release)
        self.canvas.connect('motion-notify-event',self.motion)
        self.canvas.connect('leave-notify-event',self.leave)
        self.notice = style(Gtk.Label(xalign=0),'connection')
        self.add(self.notice)
        self.add(Gtk.Label(label='Ведите мышью с зажатой ЛКМ. ПКМ возвращает клавише общий эффект. Чёрный гасит светодиод.',xalign=0))
        self.live = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=8,border_width=8)
        self.screen = Gtk.Image()
        self.live.pack_start(self.screen,True,True,0)
        self.caption = Gtk.Label()
        self.live.add(self.caption)
        self.saved = studio.colors
        self.map_timer = None
        for w in (self,self.live):
            w.connect('map',self.mapped)
            w.connect('unmap',self.unmapped)

    def mapped(self,*_):
        self.studio.visible = True
        if self.map_timer is None:
            self.map_timer = GLib.timeout_add(65,self.refresh)

    def unmapped(self,*_):
        self.studio.visible = False
        if self.map_timer is not None:
            GLib.source_remove(self.map_timer)
            self.map_timer = None

    def refresh(self):
        s = self.studio
        status = ''
        if s.supported is None:
            status = 'Подключите AK820 Pro по USB'
        elif not s.supported:
            status = 'Нужна прошивка AK820 Pro с поддержкой редактора и экрана'
        elif s.colors!=s.sent:
            status = 'Передаю цвета…'
        elif s.colors!=self.saved:
            status = 'На клавиатуре · рисунок ещё не сохранён'
        else:
            status = 'Сохранено на ПК · активных клавиш '+str(sum(c is not None for c in s.colors))
        self.notice.set_text(status)
        raw = s.mirror.frame
        self.caption.set_text(status if not s.supported else
            ('Экран выключен' if raw and not s.mirror.on else
             'USB  ·  128 × 128  ·  Прямой эфир' if raw else 'Ожидаю кадр…'))
        if raw!=self.raw:
            self.raw = raw
            if raw:
                self.pix = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(raw),
                    GdkPixbuf.Colorspace.RGB,False,8,128,128,384)
                self.screen.set_from_pixbuf(self.pix.scale_simple(320,320,GdkPixbuf.InterpType.NEAREST))
            else:
                self.screen.clear()
                self.pix = None
            self.canvas.queue_draw()
        return True

    def color(self):
        c = self.brush.get_rgba()
        return tuple(round(x*255) for x in (c.red,c.green,c.blue))

    def remember(self):
        self.history = self.history[-39:]+[self.studio.colors]

    def replace(self,colors):
        self.remember()
        self.studio.colors = colors
        self.canvas.queue_draw()

    def undo(self):
        if self.history:
            self.studio.colors = self.history.pop()
            self.canvas.queue_draw()

    def save(self):
        try:
            self.studio.save()
            self.saved = self.studio.colors
        except OSError as exc:
            dialog = Gtk.MessageDialog(transient_for=self.get_toplevel(),buttons=Gtk.ButtonsType.OK,text=str(exc))
            dialog.run()
            dialog.destroy()

    def transform(self):
        w,h = self.canvas.get_allocated_width(),self.canvas.get_allocated_height()
        scale = min(w/1024,h/440)
        return scale,(w-1024*scale)/2-24*scale,(h-440*scale)/2-170*scale

    def draw(self,widget,cr):
        scale,x,y = self.transform()
        cr.translate(x,y)
        cr.scale(scale,scale)
        cr.rectangle(24,170,1024,440)
        cr.clip()
        if self.photo:
            Gdk.cairo_set_source_pixbuf(cr,self.photo,0,0)
            cr.paint()
        else:
            for name,(l,t,r,b) in zip(NAMES,BOXES):
                cr.rectangle(l,t,r-l,b-t)
                cr.set_source_rgb(.21,.22,.25)
                cr.fill()
                cr.set_source_rgb(1,1,1)
                cr.set_font_size(13)
                cr.move_to((l+r-cr.text_extents(name)[2])/2,(t+b)/2+4)
                cr.show_text(name)
        for i,(l,t,r,b) in enumerate(BOXES):
            color = self.studio.colors[i]
            if color is not None:
                rgb = [v/255 for v in color]
                cr.rectangle(l,t,r-l,b-t)
                cr.set_source_rgba(*rgb,.61)
                cr.fill_preserve()
                cr.set_source_rgb(*rgb)
                cr.set_line_width(3)
                cr.stroke()
            if i==self.hover:
                cr.rectangle(l+2,t+2,r-l-4,b-t-4)
                cr.set_source_rgb(1,1,1)
                cr.set_line_width(3)
                cr.stroke()
        cr.rectangle(956,463,54,52)
        cr.set_source_rgb(0,0,0)
        cr.fill()
        if self.pix:
            cr.translate(957,463)
            cr.scale(52/128,52/128)
            Gdk.cairo_set_source_pixbuf(cr,self.pix,0,0)
            cr.paint()

    def pos(self,event):
        s,x,y = self.transform()
        return (event.x-x)/s,(event.y-y)/s

    def motion(self,widget,event):
        x,y = self.pos(event)
        self.hover = hit(x,y)
        self.name.set_text('' if self.hover is None else NAMES[self.hover])
        if self.start is not None:
            px,py = self.prev or (x,y)
            n = int(max(abs(px-x),abs(py-y))/9)+1
            colors = list(self.studio.colors)
            for j in range(1,n+1):
                i = hit(px+(x-px)*j/n,py+(y-py)*j/n)
                if i is not None:
                    colors[i] = self.stroke
            self.studio.colors = tuple(colors)
            self.prev = (x,y)
        self.canvas.queue_draw()

    def press(self,widget,event):
        if event.button not in (1,3):
            return
        self.remember()
        self.start = event.button
        self.stroke = None if self.erase.get_active() or event.button==3 else self.color()
        self.motion(widget,event)

    def release(self,widget,event):
        self.start = self.prev = None

    def leave(self,*_):
        self.hover = self.prev = None
        self.name.set_text('')
        self.canvas.queue_draw()
