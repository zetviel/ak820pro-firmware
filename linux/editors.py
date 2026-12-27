"""Photo key selection and QMK send-string editor."""
from gi.repository import Gtk, Gdk
from layout import KEYS, CODES
from paint import BOXES, button
from theme import style

BIND_BOXES = BOXES[:14]+[(950,199,1017,264)]+BOXES[14:]
LAYERS = ['Fedora / Windows','Fedora / Windows · Fn','Mac','Mac · Fn']


def row(*widgets):
    box = Gtk.Box(spacing=8)
    for w in widgets:
        box.add(w)
    return box


class Board(Gtk.DrawingArea):
    def __init__(self, panel, photo):
        super().__init__(hexpand=True,vexpand=True)
        self.panel = panel
        self.photo = photo
        self.set_size_request(550,230)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect('draw',self.draw)
        self.connect('button-press-event',self.click)
        self.set_has_tooltip(True)
        self.connect('query-tooltip',self.tip)

    def geometry(self):
        w,h = self.get_allocated_width(),self.get_allocated_height()
        s = min(w/1024,h/440)
        return s,w/2-536*s,h/2-390*s

    def locate(self,x,y):
        s,dx,dy = self.geometry()
        for i,(l,t,r,b) in enumerate(BIND_BOXES):
            if l<=(x-dx)/s<=r and t<=(y-dy)/s<=b:
                return i

    def click(self,_,event):
        i = self.locate(event.x,event.y)
        if i is not None and event.button==1:
            self.panel.select(i)

    def tip(self,_,x,y,keyboard,tooltip):
        i = self.locate(x,y)
        if i is None or not hasattr(self.panel,'codes'):
            return False
        code = self.panel.codes[self.panel.offset()+i]
        tooltip.set_text(f'{KEYS[i][2]}  →  {CODES.get(code,"")}   {code:04X}')
        return True

    def draw(self,_,cr):
        s,x,y = self.geometry()
        cr.translate(x,y)
        cr.scale(s,s)
        cr.rectangle(24,170,1024,440)
        cr.clip()
        if self.photo:
            Gdk.cairo_set_source_pixbuf(cr,self.photo,0,0)
            cr.paint()
        p = self.panel
        if not hasattr(p,'codes'):
            return
        for i,(l,t,r,b) in enumerate(BIND_BOXES):
            code = p.codes[p.offset()+i]
            name = CODES.get(code,f'{code:04X}')
            cr.rectangle(l,t,r-l,b-t)
            cr.set_source_rgba(*((.03,.39,.87,.94) if i==p.index else
                                 (.38,.17,.66,.93) if 0x7700<=code<0x7720 else ((.02,.025,.04,.72) if self.photo else (.21,.22,.25,1))))
            cr.fill()
            cr.set_source_rgb(1,1,1)
            cr.set_font_size(16)
            cr.set_font_size(min(16,16*(r-l-6)/max(1,cr.text_extents(name)[2])))
            cr.move_to((l+r-cr.text_extents(name)[2])/2,(t+b)/2+5)
            cr.show_text(name)


MODS = {224:'Ctrl',225:'Shift',226:'Alt',227:'Super'}
TAPS = {k:v for k,v in sorted(CODES.items()) if 4<=k<=115}


def combo(mods,key):
    return (''.join('\x01\x02'+chr(m) for m in mods)+'\x01\x01'+chr(key)
            +''.join('\x01\x03'+chr(m) for m in reversed(mods)))


def decode(raw):
    """Keep unsupported byte sequences intact, including unmatched modifiers."""
    steps = []
    while raw:
        end = 0
        while end<len(raw) and ' '<=raw[end]<='~':
            end += 1
        if end:
            steps.append(('Текст   '+raw[:end],raw[:end]))
        elif raw.startswith('\x01\x04') and '|' in raw:
            end = raw.index('|')+1
            ms = raw[2:end-1]
            if not ms.isascii() or not ms.isdecimal():
                end = 0
            else:
                steps.append((f'Пауза   {ms} мс',raw[:end]))
        else:
            mods = []
            while raw.startswith('\x01\x02',end) and len(raw)>end+2 and ord(raw[end+2]) in MODS:
                mods.append(ord(raw[end+2]))
                end += 3
            if raw.startswith('\x01\x01',end) and len(raw)>end+2 and ord(raw[end+2]) in TAPS:
                key = ord(raw[end+2])
                part = combo(mods,key)
                if raw.startswith(part):
                    steps.append((' + '.join([MODS[m] for m in mods]+[TAPS[key]]),part))
                    end = len(part)
                else:
                    end = 0
            else:
                end = 0
        if not end:
            steps.append(('Исходный код QMK   '+raw.encode('latin1').hex(' '),raw))
            break
        raw = raw[end:]
    return steps


class Macros(Gtk.Box):
    def __init__(self,panel):
        super().__init__(orientation=Gtk.Orientation.VERTICAL,spacing=10,border_width=14)
        self.panel = panel
        self.slot = Gtk.ComboBoxText()
        self.slot.connect('changed',self.refresh)
        self.meter = Gtk.Label()
        self.add(row(Gtk.Label(label='Макрос'),self.slot,button('Назначить на клавишу →',self.bind),self.meter))
        self.bound = style(Gtk.Label(xalign=0,ellipsize=3),'connection')
        self.add(self.bound)
        self.text = Gtk.Entry(placeholder_text='Текст в английской раскладке (ASCII)',hexpand=True)
        self.text.connect('activate',lambda *_:self.add_text())
        self.add(row(self.text,button('Добавить текст',self.add_text)))
        self.mods = {m:Gtk.ToggleButton(label=name) for m,name in MODS.items()}
        self.tap = Gtk.ComboBoxText()
        for k,name in TAPS.items():
            self.tap.append(str(k),name)
        self.tap.set_active(0)
        self.ms = Gtk.SpinButton.new_with_range(1,5000,10)
        self.ms.set_value(100)
        self.add(row(*self.mods.values(),self.tap,button('+ Клавиши',self.add_keys),
                     self.ms,button('+ Пауза, мс',lambda:self.append(f'\x01\x04{self.ms.get_value_as_int()}|'))))
        self.add(row(Gtk.Label(label='Быстро добавить'),*[button(name,lambda k=k:self.append(combo([224],k)))
                     for name,k in [('Копировать',6),('Вставить',25),('Отменить ввод',29),('Сохранить',22)]],
                     button('Enter',lambda:self.append(combo([],40)))))
        self.steps = Gtk.ListBox()
        self.steps.connect('row-activated',self.edit_text)
        self.steps.set_placeholder(Gtk.Label(label='Добавьте текст, нажатие или паузу. Шаги выполняются сверху вниз.'))
        scroll = Gtk.ScrolledWindow(min_content_height=112)
        scroll.add(self.steps)
        self.pack_start(scroll,True,True,0)
        self.add(row(button('↑ Выше',lambda:self.edit(-1)),button('↓ Ниже',lambda:self.edit(1)),
                     button('Удалить шаг',lambda:self.edit(0)),button('Очистить',lambda:self.set_steps([])),
                     button('Вернуть с USB',self.revert)))

    def load(self,values):
        self.values = values.copy()
        idx = self.slot.get_active()
        self.slot.remove_all()
        for i in range(len(values)):
            self.slot.append_text(f'M{i}')
        self.slot.set_active(max(0,min(idx,len(values)-1)))

    def refresh(self,*_,selection=0):
        i = self.slot.get_active()
        if i<0:
            return
        self.parts = decode(self.values[i])
        for child in self.steps.get_children():
            child.destroy()
        for n,(label,_) in enumerate(self.parts,1):
            self.steps.add(Gtk.Label(label=f'  {n:02}    {label}',xalign=0,margin=7,ellipsize=3))
        self.steps.show_all()
        self.steps.select_row(self.steps.get_row_at_index(max(0,min(selection,len(self.parts)-1))))
        used = sum(len(v)+1 for v in self.values)
        self.meter.set_text(f'Память   {used} / {self.panel.size} Б')
        self.bindings()

    def bindings(self):
        i = self.slot.get_active()
        if i<0:
            return
        keys = [LAYERS[j//len(KEYS)]+' · '+KEYS[j%len(KEYS)][2]
                for j,k in enumerate(self.panel.codes) if k==0x7700+i]
        self.bound.set_text('Назначено   '+', '.join(keys) if keys else 'Свободный слот · выберите клавишу через «Назначить на клавишу»')

    def set_steps(self,parts,selection=0):
        i = self.slot.get_active()
        value = ''.join(parts)
        if sum(len(v)+1 for v in self.values)-len(self.values[i])+len(value)>self.panel.size:
            self.panel.message.set_text('Недостаточно памяти макросов. Удалите лишние шаги.')
            return False
        self.values[i] = value
        self.refresh(selection=selection)
        self.panel.message.set_text('Макрос изменён · нажмите «Записать изменения»')
        return True

    def append(self,data):
        return self.set_steps([self.values[self.slot.get_active()],data],len(self.parts))

    def add_text(self):
        text = self.text.get_text()
        if not text or not text.isascii() or not text.isprintable():
            self.panel.message.set_text('Введите текст латиницей, цифры или знаки ASCII')
        elif self.append(text):
            self.text.set_text('')

    def add_keys(self):
        if self.append(combo([m for m,b in self.mods.items() if b.get_active()],int(self.tap.get_active_id()))):
            for b in self.mods.values():
                b.set_active(False)

    def edit_text(self,_,item):
        index = item.get_index()
        parts = [raw for _,raw in self.parts]
        if not (parts[index].isascii() and parts[index].isprintable()):
            return
        dialog = Gtk.Dialog(title='Изменить текст',transient_for=self.panel,modal=True)
        dialog.add_buttons('Отмена',Gtk.ResponseType.CANCEL,'Применить',Gtk.ResponseType.OK)
        text = Gtk.Entry(text=parts[index],width_chars=40,margin=14,activates_default=True)
        dialog.set_default_response(Gtk.ResponseType.OK)
        dialog.get_content_area().add(text)
        dialog.show_all()
        try:
            if dialog.run()==Gtk.ResponseType.OK:
                value = text.get_text()
                if value.isascii() and value.isprintable():
                    parts[index] = value
                    self.set_steps(parts,index)
                else:
                    self.panel.message.set_text('Используйте печатные символы ASCII')
        finally:
            dialog.destroy()

    def edit(self,delta):
        selected = self.steps.get_selected_row()
        if selected:
            i = selected.get_index()
            parts = [raw for _,raw in self.parts]
            if not delta:
                parts.pop(i)
            elif 0<=i+delta<len(parts):
                parts.insert(i+delta,parts.pop(i))
            self.set_steps(parts,i+delta)

    def revert(self):
        self.set_steps([self.panel.original['Macros'][self.slot.get_active()]])

    def bind(self):
        p = self.panel
        p.tabs.set_current_page(2)
        p.pending_macro = self.slot.get_active()
        p.message.set_text('Выберите клавишу на схеме, затем нажмите «Назначить»')
        p.select(p.index)
