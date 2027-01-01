import colorsys
import os
import json
import sys
from pathlib import Path

if os.name == 'nt':
    os.environ.setdefault('GSETTINGS_BACKEND', 'memory')

import gi
gi.require_version('Gtk','3.0')
gi.require_version('Gdk','3.0')
from gi.repository import Gtk, Gio, GLib, Gdk
import keyboard as kb
from paint import Paint
from editors import Board, Macros, LAYERS
from presets import Presets, validate_extras
from theme import decorate, style
from layout import KEYS, CODES, EFFECTS
from service import Service, CITY, CONFIG, HOME, WINDOWS, load_limiter
if WINDOWS:
    import winhost

AUTOSTART = CONFIG/'autostart'/'ak820-control.desktop'
FIELDS = {
    'HomeMode': ('Главный экран', ['Часы и погода','Монитор ПК','Смена каждые 5 мин','Смена каждые 10 мин']),
    'WeatherFx': ('Осадки',['Авто','Выкл','Дождь','Снег']),
    'WeatherFxCount': ('Частицы',(1,30)),
    'LcdSleepMin': ('Сон экрана, мин',(0,60)),
    'RgbSleepMin': ('Сон RGB, мин',(0,60)),
    'MediaRevS': ('Выход из плеера, с',(0,240)),
    'DebounceMs': ('Подавление дребезга, мс',(0,25)),
    'BtHoldDs': ('Сопряжение BT, × 0,1 с',(5,30)),
    'TapTermMs': ('Порог удержания, мс',(50,500)),
    'KeymapRaw': ('Флаги QMK (0–255)',(0,255)),
    'RgbEffect': ('Эффект',EFFECTS),
    'RgbBri': ('Яркость',(0,255)),
    'RgbSpd': ('Скорость',(0,255)),
    'RgbHue': ('Оттенок',(0,255)),
    'RgbSat': ('Насыщенность',(0,255)),
}


def button(name,fn):
    widget = Gtk.Button(label=name)
    widget.connect('clicked',lambda *_:fn())
    return widget


def choice(items):
    widget = Gtk.ComboBoxText()
    for item in items:
        widget.append_text(item)
    widget.set_active(0)
    return widget


def row(*children):
    box = Gtk.Box(spacing=8)
    for child in children:
        box.add(child)
    return box


def validate(profile,count):
    for key,(_,options) in {**FIELDS,'KbFlags':('',(0,255))}.items():
        low,high = options if isinstance(options,tuple) else (0,len(options)-1)
        if type(profile[key])!=int or not low<=profile[key]<=high:
            raise ValueError(key)
    keys = profile['Keycodes']
    if not isinstance(keys,list) or len(keys)!=4*len(KEYS) or any(type(k)!=int or not 0<=k<=65535 for k in keys):
        raise ValueError('Раскладка')
    macros = profile['Macros']
    if not isinstance(macros,list) or len(macros)!=count or any(not isinstance(m,str) or '\0' in m for m in macros):
        raise ValueError('Макросы')


class Panel(Gtk.ApplicationWindow):
    def __init__(self,app):
        super().__init__(application=app,title='AJAZZ  ·  AK820 Pro')
        HOME.mkdir(parents=True,exist_ok=True)
        self.lights = decorate(self)
        self.set_default_size(1010,720)
        self.set_icon_name('input-keyboard')
        self.connect('delete-event',lambda *_: self.hide_on_delete())
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=12,border_width=16)
        self.add(root)
        self.status = Gtk.Label(label='Поиск устройства…',xalign=0,ellipsize=3)
        self.message = Gtk.Label(xalign=0,wrap=True,selectable=True)
        style(self.status,"connection")
        style(self.message,"hint")
        self.message.set_hexpand(True)
        self.actions = row(button('Прочитать USB',self.read),button('Сверить часы',lambda:self.job('sync')),
                           button('Обновить экран',lambda:self.job('refresh')))
        self.start = Gtk.CheckButton(label='Автозапуск')
        self.start.set_active(winhost.autostart() if WINDOWS else AUTOSTART.exists())
        self.start.connect('toggled',self.autostart)
        self.actions.add(self.start)
        covers = Gtk.CheckButton(label='Обложки')
        covers.set_active(not (HOME/'text-only').exists())
        covers.connect('toggled',self.toggle_covers)
        self.actions.add(covers)
        self.actions.pack_end(self.status,True,True,4)
        self.status.set_xalign(1)
        root.add(self.actions)
        self.city = Gtk.Entry(placeholder_text='Город для Open-Meteo',hexpand=True)
        if CITY.exists():
            self.city.set_text(CITY.read_text().strip())

        self.tabs = Gtk.Notebook(scrollable=True)
        root.pack_start(self.tabs,True,True,0)
        self.inputs = {}
        self.rgb_timer = None
        self.preview = None
        self.rgb_ready = False
        self.loading = False
        for title,fields in [('Экран и клавиатура',list(FIELDS)[:10]),('RGB',kb.RGB)]:
            grid = Gtk.Grid(column_spacing=16,row_spacing=12,border_width=14)
            self.tabs.append_page(grid,Gtk.Label(label=title))
            for i,k in enumerate(fields):
                label,options = FIELDS[k]
                field = choice(options) if isinstance(options,list) else Gtk.SpinButton.new_with_range(*options,1)
                if title=='RGB':
                    if isinstance(options,tuple):
                        field = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,0,255,1)
                        if k=='RgbHue': style(field,'hue')
                        field.set_digits(0)
                        field.set_size_request(330,-1)
                        field.set_value_pos(Gtk.PositionType.RIGHT)
                        field.connect('value-changed',self.rgb_changed)
                    else:
                        field.connect('changed',self.rgb_changed)
                self.inputs[k] = field
                grid.attach(Gtk.Label(label=label,xalign=0),2*(i//5),i%5,1,1)
                grid.attach(field,2*(i//5)+1,i%5,1,1)
            if title!='RGB':
                self.flags = [Gtk.CheckButton(label=s) for s in ('Секунды','Индикатор зарядки','Погасить экран','Только часы')]
                grid.attach(row(*self.flags),0,5,4,1)
                city_row = row(self.city,button('Сохранить город',self.save_city))
                city_row.set_margin_top(10)
                grid.attach(city_row,0,6,4,1)
                grid.attach(row(button('Проверить осадки · 10 с',self.preview_fx),
                    Gtk.Label(label='«Авто» зависит от погоды в городе. Для теста выберите дождь или снег.')),0,7,4,1)
                lim = load_limiter()
                self._lim_sync = False
                sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
                sep.set_margin_top(6)
                grid.attach(sep,0,8,4,1)
                self.lim_enable = Gtk.CheckButton(label='USB лимитер канала (защита WASD в играх)')
                self.lim_enable.set_active(lim['enabled'])
                self.lim_enable.connect('toggled',self.limiter_changed)
                presets_box = row(self.lim_enable)
                for p_name, p_cfg in kb.LIMITER_PRESETS:
                    presets_box.add(button(p_name, lambda cfg=p_cfg: self.apply_limiter_preset(cfg)))
                grid.attach(presets_box,0,9,4,1)
                self.lim_pps = Gtk.SpinButton.new_with_range(1,1000,1)
                self.lim_pps.set_value(lim['pps'])
                self.lim_pps.connect('value-changed',self.limiter_changed)
                self.lim_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,1,1000,1)
                self.lim_scale.set_digits(0)
                self.lim_scale.set_draw_value(False)
                self.lim_scale.set_hexpand(True)
                self.lim_scale.set_value(lim['pps'])
                self.lim_scale.connect('value-changed',self.limiter_scale_changed)
                grid.attach(Gtk.Label(label='Лимит экранчика, пакетов/с',xalign=0),0,10,1,1)
                grid.attach(self.lim_scale,1,10,2,1)
                grid.attach(self.lim_pps,3,10,1,1)
                self.lim_hint = style(Gtk.Label(label=kb.limiter_summary(lim),xalign=0,wrap=True),'hint')
                grid.attach(self.lim_hint,0,11,4,1)
            else:
                self.white_button = button('Включить белый свет',self.white)
                self.save_rgb_button = button('Сохранить RGB',lambda:self.rgb_action(True))
                style(self.save_rgb_button,'primary')
                grid.attach(row(self.white_button,self.save_rgb_button,
                                button('Прочитать RGB',lambda:self.rgb_action(None))),0,5,2,1)
                grid.attach(Gtk.Label(label='Изменения видны сразу. Для постоянной записи нажмите «Сохранить RGB».',
                                      xalign=0,wrap=True),0,6,2,1)
                self.rgb_hint = style(Gtk.Label(xalign=0,wrap=True),'hint')
                grid.attach(self.rgb_hint,0,7,2,1)
                self.solid_button = button('Выбрать сплошной цвет',self.solid)
                grid.attach(self.solid_button,0,8,2,1)
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=10,border_width=12)
        self.tabs.append_page(page,Gtk.Label(label='Раскладка'))
        self.layer = choice(LAYERS)
        self.pending_macro = None
        self.code = Gtk.ComboBoxText.new_with_entry()
        self.code.set_entry_text_column(0)
        for key,name in CODES.items():
            self.code.append_text(f'{key:04X}  {name}')
        self.selected = Gtk.Label()
        page.add(row(self.layer,self.selected,self.code,button('Назначить',self.assign)))
        page.add(Gtk.Label(label='Нажмите на клавишу, выберите команду или введите HEX-код. Фиолетовым отмечены макросы.',xalign=0))
        self.index = 0
        self.service = Service(lambda text:GLib.idle_add(self.status.set_text,text))
        self.paint = Paint(self.service.studio)
        self.board = Board(self,self.paint.photo)
        page.pack_start(self.board,True,True,0)
        self.layer.connect('changed',lambda *_:self.render())
        self.macros = Macros(self)
        self.tabs.append_page(self.macros,Gtk.Label(label='Макросы'))
        self.footer = row(style(button('Сброс настроек',lambda:self.reset(5)),'subtle'),
                          style(button('Сброс клавиш',lambda:self.reset(6)),'subtle'))
        self.footer.pack_end(style(button('Записать изменения',self.write),'primary'),False,False,0)
        root.add(self.footer)
        root.add(row(self.message,style(button('Выйти',app.quit),'subtle')))
        self.original = None
        self.tabs.append_page(self.paint,Gtk.Label(label='Рисование'))
        self.tabs.append_page(self.paint.live,Gtk.Label(label='Экран · Live'))
        self.presets = Presets(self,HOME/'presets',validate)
        self.tabs.append_page(self.presets,Gtk.Label(label='Пресеты'))
        self.enable(False)
        self.tabs.connect('switch-page',self.switch_page)
        for page in self.tabs.get_children():
            self.tabs.child_set_property(page,'tab-expand',True)
        self.footer.show_all()
        self.footer.set_no_show_all(True)
        self.footer.set_visible(True)
        self.tabs.connect('switch-page',lambda _,page,i:self.footer.set_visible(i<4))
        self.tray()

    def open_panel(self):
        self.show_all()
        self.present()
        if self.original is None and self.actions.get_sensitive():
            self.read()

    def toggle_covers(self,toggle):
        enabled = toggle.get_active()
        flag = HOME/'text-only'
        if enabled:
            flag.unlink(missing_ok=True)
        else:
            flag.touch()
        self.service.covers = enabled
        self.service.cover_wake.set()
        self.job('media')

    def tray(self):
        menu = self.menu = Gtk.Menu()
        for title,fn in [('Открыть',self.open_panel),('Обновить экран',lambda:self.job('refresh')),
                         ('Сверить часы',lambda:self.job('sync')),('Автозапуск',lambda:self.start.set_active(not self.start.get_active())),
                         ('Выйти',self.get_application().quit)]:
            item = Gtk.MenuItem(label=title)
            item.connect('activate',lambda _,fn=fn:fn())
            menu.append(item)
        menu.show_all()
        try:
            gi.require_version('AyatanaAppIndicator3','0.1')
            from gi.repository import AyatanaAppIndicator3 as Indicator
            self.icon = Indicator.Indicator.new('ak820-control','input-keyboard',Indicator.IndicatorCategory.HARDWARE)
            self.icon.set_menu(menu)
            self.icon.set_status(Indicator.IndicatorStatus.ACTIVE)
        except (ImportError,ValueError):
            if os.getenv('XDG_SESSION_TYPE')=='wayland':
                # GtkStatusIcon needs the X11 notification area.
                return
            self.icon = Gtk.StatusIcon.new_from_icon_name('input-keyboard')
            self.icon.connect('activate',lambda *_:self.open_panel())
            self.icon.connect('popup-menu',lambda icon,b,t:menu.popup(None,None,None,None,b,t))

    def autostart(self,toggle):
        if WINDOWS:
            return winhost.autostart(toggle.get_active())
        if toggle.get_active():
            AUTOSTART.parent.mkdir(parents=True,exist_ok=True)
            exe = str(Path(sys.argv[0]).resolve()).replace('%','%%').replace('"','\\"')
            AUTOSTART.write_text(f'[Desktop Entry]\nType=Application\nName=AK820 Control\nExec="{exe}" --tray\n')
        else:
            AUTOSTART.unlink(missing_ok=True)

    def save_city(self):
        CITY.write_text(self.city.get_text().strip())
        self.service.refresh.set()
        self.message.set_text('Город сохранён')

    def apply_limiter_preset(self, cfg):
        lim = kb.normalize_limiter(cfg)
        self._lim_sync = True
        try:
            self.lim_enable.set_active(lim['enabled'])
            self.lim_pps.set_value(lim['pps'])
            self.lim_scale.set_value(lim['pps'])
        finally:
            self._lim_sync = False
        self.limiter_changed(None)

    def limiter_scale_changed(self, _widget):
        if getattr(self, '_lim_sync', False):
            return
        self._lim_sync = True
        try:
            self.lim_pps.set_value(round(self.lim_scale.get_value()))
        finally:
            self._lim_sync = False
        self.limiter_changed(None)

    def limiter_changed(self, _widget):
        if getattr(self, '_lim_sync', False):
            return
        pps = self.lim_pps.get_value_as_int()
        self._lim_sync = True
        try:
            self.lim_scale.set_value(pps)
        finally:
            self._lim_sync = False
        cfg = kb.normalize_limiter({
            'enabled': self.lim_enable.get_active(),
            'pps': pps,
        })
        if hasattr(self, 'service') and hasattr(self.service, 'set_limiter'):
            cfg = self.service.set_limiter(cfg)
        self.lim_hint.set_text(kb.limiter_summary(cfg))
        self.message.set_text('USB лимитер обновлён · ' + kb.limiter_summary(cfg))

    def rgb_enabled(self,enabled):
        self.rgb_ready = enabled
        for widget in [self.white_button,self.save_rgb_button,self.solid_button]+[self.inputs[k] for k in kb.RGB]:
            widget.set_sensitive(enabled)
        self.explain_rgb()

    def solid(self):
        dialog = Gtk.ColorChooserDialog(title='Цвет подсветки AK820 Pro',
                                        transient_for=self,modal=True)
        dialog.set_use_alpha(False)
        color = Gdk.RGBA()
        color.red,color.green,color.blue = colorsys.hsv_to_rgb(
            self.field_value('RgbHue')/255,
            self.field_value('RgbSat')/255,
            (self.field_value('RgbBri') or 200)/255)
        color.alpha = 1
        dialog.set_rgba(color)
        dialog.set_property('show-editor',True)
        try:
            if dialog.run()!=Gtk.ResponseType.OK:
                return
            color = dialog.get_rgba()
        finally:
            dialog.destroy()
        hue,sat,bri = colorsys.rgb_to_hsv(color.red,color.green,color.blue)
        self.loading = True
        try:
            self.inputs['RgbEffect'].set_active(1)
            self.inputs['RgbHue'].set_value(round(hue*255)%255)
            self.inputs['RgbSat'].set_value(round(sat*255))
            self.inputs['RgbBri'].set_value(round(bri*255))
        finally:
            self.loading = False
        self.cancel_preview()
        self.explain_rgb()
        self.rgb_action(False)

    def explain_rgb(self):
        mode = self.field_value('RgbEffect')
        automatic = mode in (4,5,6,8,9,10)
        self.inputs['RgbHue'].set_sensitive(self.rgb_ready and not automatic)
        if not mode:
            text = 'Подсветка выключена. Выберите эффект для включения.'
        elif not self.field_value('RgbBri'):
            text = 'Увеличьте яркость, чтобы увидеть подсветку.'
        elif automatic:
            text = 'Этот эффект задаёт цвет автоматически. Для ручного выбора нажмите «Выбрать сплошной цвет».'
        elif not self.field_value('RgbSat'):
            text = 'Увеличьте насыщенность, чтобы увидеть цвет.'
        else:
            text = 'Оттенок задаёт цвет, насыщенность регулирует его интенсивность.'
        self.rgb_hint.set_text(text)
        rgb = colorsys.hsv_to_rgb(self.field_value('RgbHue')/255,
                                   self.field_value('RgbSat')/255,
                                   self.field_value('RgbBri')/255)
        hex_code = '#' + ''.join(f'{round(c*255):02X}' for c in rgb)
        self.solid_button.set_label('Выбрать сплошной цвет…' + ('   '+hex_code if mode==1 else ''))

    def white(self):
        self.inputs['RgbEffect'].set_active(1)
        self.inputs['RgbSat'].set_value(0)
        self.inputs['RgbBri'].set_value(180)
        self.rgb_changed(None)

    def cancel_preview(self):
        if self.rgb_timer is not None:
            GLib.source_remove(self.rgb_timer)
            self.rgb_timer = None

    def rgb_changed(self,widget):
        if self.loading:
            return
        self.cancel_preview()
        self.explain_rgb()
        self.rgb_timer = GLib.timeout_add(140,self.run_preview)

    def run_preview(self):
        self.rgb_timer = None
        self.rgb_action(False)
        return False

    def rgb_action(self,save):
        self.cancel_preview()
        desired = {k:self.field_value(k) for k in kb.RGB}
        def action(port):
            if save is None:
                return kb.read_rgb(port)
            return kb.write_rgb(port,desired,save)
        def finish(result,error):
            if error:
                self.message.set_text('RGB · '+error)
                return
            if save is False:
                self.preview = result
                text = 'Предпросмотр RGB · изменения ещё не сохранены'
            elif save is True:
                self.preview = None
                if self.original is not None:
                    self.original.update(result)
                text = 'RGB · клавиатура подтвердила настройки и команду сохранения'
            else:
                if result['RgbEffect']>=len(EFFECTS):
                    self.message.set_text(f"Неизвестный эффект QMK {result['RgbEffect']}")
                    return
                self.rgb_enabled(True)
                self.loading = True
                for k,v in result.items():
                    self.set_field(k,v)
                self.loading = False
                self.explain_rgb()
                text = 'RGB · '+EFFECTS[result['RgbEffect']]+f" · яркость {result['RgbBri']}"
            self.message.set_text(text)
        self.service.submit(action,lambda r,e:GLib.idle_add(finish,r,e))

    def field_value(self,key):
        field = self.inputs[key]
        return field.get_active() if isinstance(field,Gtk.ComboBox) else round(field.get_value())

    def set_field(self,key,value):
        field = self.inputs[key]
        if isinstance(field,Gtk.ComboBox):
            field.set_active(value)
        else:
            field.set_value(value)

    def enable(self,on):
        for i in range(self.tabs.get_n_pages()):
            self.tabs.get_nth_page(i).set_sensitive(on or i in (1,4,5))
        self.tabs.set_sensitive(True)
        self.rgb_enabled(on or self.rgb_ready)
        self.footer.set_sensitive(on)

    def job(self,action,done=None):
        self.cancel_preview()
        self.actions.set_sensitive(False)
        self.tabs.set_sensitive(False)
        self.footer.set_sensitive(False)
        self.message.set_text('Выполняется…')
        def finish(result,error):
            self.actions.set_sensitive(True)
            if error and done:
                self.original = None
            try:
                if not error and done:
                    done(result)
                self.message.set_text(error or ('Готово' if not done else f'Прочитано · батарея {result[2]}%'))
            except Exception as exc:
                self.original = None
                self.message.set_text(str(exc))
            self.enable(self.original is not None)
        self.service.submit(action,lambda r,e:GLib.idle_add(finish,r,e))

    def read(self):
        self.job(kb.read_profile,self.loaded)

    def loaded(self,result):
        profile,self.size,_ = result
        self.original = profile
        if self.preview and any(profile[k]!=self.preview[k] for k in kb.RGB):
            self.preview = None
        self.populate(profile)

    def populate(self,p):
        validate(p,len(self.original['Macros']))
        self.cancel_preview()
        self.loading = True
        try:
            for key in self.inputs:
                self.set_field(key,p[key])
        finally:
            self.loading = False
        self.explain_rgb()
        for i,w in enumerate(self.flags):
            w.set_active(bool(p['KbFlags'] & (1<<i)))
        self.codes = p['Keycodes'].copy()
        self.pending_macro = None
        self.macros.load(p['Macros'])
        self.render()

    def switch_page(self,tabs,page,index):
        if index!=2:
            self.pending_macro = None
        if index==3:
            self.macros.bindings()

    def preview_fx(self):
        mode,count = self.field_value('WeatherFx'),self.field_value('WeatherFxCount')
        def preview(port):
            if port.ask(8,21,1)[7]!=1:
                raise ValueError('Для теста осадков нужна прошивка Studio с Fedora')
            port.ask(7,21,5,mode,count)
        self.job(preview)
        self.tabs.set_current_page(5)

    def profile(self):
        p = {k:self.field_value(k) for k in self.inputs}
        p['KbFlags'] = (self.original['KbFlags']&240) | sum(w.get_active()<<i for i,w in enumerate(self.flags))
        p['Keycodes'] = self.codes.copy()
        p['Macros'] = self.macros.values.copy()
        validate_extras(p,self.size)
        validate(p,len(self.original['Macros']))
        return p

    def offset(self):
        return self.layer.get_active()*len(KEYS)

    def select(self,i):
        self.index = i
        key = self.codes[self.offset()+i]
        self.selected.set_text(f'{KEYS[i][2]} → {CODES.get(key,f"{key:04X}")}')
        if self.pending_macro is not None:
            key = 0x7700+self.pending_macro
        self.code.get_child().set_text(f'{key:04X}  {CODES.get(key,"")}')
        self.board.queue_draw()

    def render(self):
        self.select(self.index)

    def assign(self):
        try:
            value = int(self.code.get_child().get_text().split()[0],16)
            if not 0<=value<=65535:
                raise ValueError()
            self.codes[self.offset()+self.index] = value
            self.pending_macro = None
            self.render()
            self.message.set_text('Назначено · для сохранения нажмите «Записать изменения»')
        except (ValueError,IndexError):
            self.message.set_text('Введите HEX-код от 0000 до FFFF')

    def write(self):
        try:
            desired = self.profile()
        except ValueError as exc:
            self.message.set_text(str(exc))
            return
        def save(port):
            current,size,_ = kb.read_profile(port)
            expected = dict(self.original)
            if self.preview:
                expected.update(self.preview)
            if current!=expected or size!=self.size:
                raise ValueError('Настройки изменились. Прочитайте USB заново.')
            kb.apply(port,current,desired,size,save_preview=self.preview is not None)
            result = kb.read_profile(port)
            mismatch = [k for k in desired if desired[k]!=result[0][k]]
            if mismatch:
                raise ValueError('Проверьте запись · '+', '.join(mismatch))
            return result
        def saved(result):
            self.preview = None
            self.loaded(result)
        self.job(save,saved)

    def reset(self,cmd):
        dialog = Gtk.MessageDialog(transient_for=self,modal=True,buttons=Gtk.ButtonsType.YES_NO,
                                   text='Сбросить настройки?' if cmd==5 else 'Сбросить все слои и макросы?')
        answer = dialog.run()
        dialog.destroy()
        if answer==Gtk.ResponseType.YES:
            def reset_port(port):
                port.ask(7,17,cmd)
                return kb.read_profile(port)
            self.job(reset_port,self.loaded)


class App(Gtk.Application):
    panel = None

    def do_shutdown(self):
        if self.panel is not None:
            self.panel.service.shutdown()
        Gtk.Application.do_shutdown(self)

    def do_command_line(self,cmd):
        if self.panel is None:
            self.panel = Panel(self)
        args = sys.argv if WINDOWS else cmd.get_arguments()
        if '--tray' not in args:
            self.panel.open_panel()
            if '--paint' in args:
                self.panel.tabs.set_current_page(4)
            elif '--macros' in args:
                self.panel.tabs.set_current_page(3)
            elif '--live' in args:
                self.panel.tabs.set_current_page(5)
        return 0


if __name__=='__main__':
    if '--rgb-check' in sys.argv:
        path = kb.devices().get(kb.USB)
        if not path:
            sys.exit('Подключите клавиатуру по USB.')
        try:
            port = kb.Port(path)
            try:
                print(json.dumps(kb.read_rgb(port)))
            finally:
                port.close()
        except OSError as exc:
            sys.exit(f'RGB · {exc}')
        sys.exit(0)
    if '--check' in sys.argv:
        paths = kb.devices()
        ok = False
        for pid,name in ((kb.USB,'USB'),(kb.RF,'2.4 ГГц')):
            path = paths.get(pid)
            if not path:
                print(name,'не найден')
                continue
            if WINDOWS:
                try:
                    kb.Port(path).close()
                    print(name,'доступен')
                    ok = True
                except OSError as exc:
                    print(name,exc)
            elif not os.path.exists(path):
                print(name,path,'есть в sysfs, узел устройства недоступен')
            elif os.access(path,os.R_OK|os.W_OK):
                print(name,path,'доступен')
                ok = True
            else:
                print(name,path,'нет доступа · переподключите устройство или запустите sh install-linux.sh')
        sys.exit(0 if ok else 1)
    if '--help' in sys.argv:
        print('Ak820Control [--tray | --paint | --macros | --live | --check | --rgb-check]\n--tray   Запуск без окна\n--check  Проверить права на HID без записи\n--rgb-check  Прочитать параметры RGB по USB')
        sys.exit(0)
    flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE
    if WINDOWS:
        flags |= Gio.ApplicationFlags.NON_UNIQUE
    app = App(application_id='io.ajazz.Ak820Control',flags=flags)
    if not WINDOWS or winhost.single_instance(app, GLib):
        sys.exit(app.run(sys.argv))
