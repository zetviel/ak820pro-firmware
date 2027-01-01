"""GTK3 client-side window decorations and dark palette."""
import os
from gi.repository import Gtk, Gdk

CSS = b"""
window.ak { background-color:#09090b; color:#f6f6f8; font-family:"Segoe UI","Inter",sans-serif; font-size:13px; }
window.ak decoration { border-radius:14px; box-shadow:0 14px 42px rgba(0,0,0,.52),0 0 0 1px #38383c; }
window.ak.maximized decoration { border-radius:0; }
.ak headerbar {
  background-image:none; background-color:#141416; color:#f3f3f4;
  border:none; border-bottom:1px solid #29292d; box-shadow:none;
  min-height:44px; padding:0 16px; border-radius:14px 14px 0 0;
}
.ak.maximized headerbar { border-radius:0; }
.ak headerbar .title { font-size:14px; font-weight:700; }
.ak list { background:#0e0e11; color:#efeff4; }
.ak list row { border-radius:7px; margin:2px; background:#1b1b20; }
.ak list row:hover { background:#2b2b34; }
.ak list row:selected { background:#154b83; color:white; }
.ak label { text-shadow:none; }
.ak .hint { color:#a1a1aa; font-size:12px; }
.ak .connection { color:#a9c9ff; font-weight:600; }
.ak button, .ak button:backdrop {
  background-image:none; background-color:#242427; border:1px solid #38383e;
  border-radius:8px; color:#f5f5f7; box-shadow:none; text-shadow:none;
  min-height:26px; padding:3px 12px; font-weight:500;
}
.ak button:hover { background-color:#323237; border-color:#505058; }
.ak button:active, .ak button:checked { background-color:#15375d; border-color:#438de5; }
.ak button.primary { background-color:#1477e5; border-color:#288bfa; color:white; font-weight:600; }
.ak button.primary:hover { background-color:#288bfa; }
.ak button.subtle { background-color:transparent; border-color:transparent; color:#b5b5bf; }
.ak button.subtle:hover { color:#ff827d; background-color:#331d21; }
.ak button:disabled, .ak entry:disabled { color:#75757c; background-color:#18181b; border-color:#28282c; }
.ak entry, .ak spinbutton, .ak spinbutton entry {
  background-image:none; background-color:#0c0c0e; color:#f6f6f8;
  border:1px solid #37373d; border-radius:8px; min-height:30px; caret-color:#5eacff;
  box-shadow:none;
}
.ak entry:focus { border-color:#388ae8; }
.ak spinbutton entry { border:none; }
.ak spinbutton button { padding:0 5px; border:none; background-color:transparent; }
.ak check { border-radius:5px; border:1px solid #525258; background-image:none; background-color:#222225; }
.ak check:checked { color:white; background-color:#1477e5; border-color:#288bfa; }
.ak notebook { border-radius:12px; border:1px solid #29292d; background-color:#121214; }
.ak notebook stack, .ak viewport, .ak scrolledwindow { background-color:transparent; }
.ak notebook header { background-color:#19191c; border:none; border-radius:12px 12px 0 0; padding:6px; }
.ak notebook header tabs { padding:0; margin:0; }
.ak notebook header tab {
  min-height:30px; padding:1px 12px; border:0; margin:0 2px;
  color:#a9a9b1; background-color:transparent; box-shadow:none; border-radius:7px; font-weight:600;
}
.ak notebook header tab:hover { color:white; background-color:#242428; }
.ak notebook header tab:checked { color:white; background-color:#37373c; box-shadow:0 1px 3px rgba(0,0,0,.3); }
.ak scale trough { background:#34343a; min-height:5px; border:none; }
.ak scale highlight { background:#218aff; border:none; }
.ak scale slider { background:#f7f7fa; border:1px solid #171719; box-shadow:0 1px 3px rgba(0,0,0,.35); }
.ak scale.hue trough { background:linear-gradient(to right,#ff4444,#ffec35,#3ee255,#21e3f1,#4564ff,#f142ff,#ff4444); }
.ak scale.hue highlight { background:transparent; }
.ak scale value { color:#bebec7; }
.ak .keycap { padding:2px; min-height:42px; }
.ak headerbar button.light, .ak headerbar button.light:backdrop {
  padding:0; margin:0; border:0; border-radius:50%; min-width:14px; min-height:14px;
  box-shadow:none; outline:none; text-shadow:none; font-size:11px; font-weight:900;
}
.ak headerbar button.close-dot { background:#ff6058; }
.ak headerbar button.min-dot { background:#ffbd44; }
.ak headerbar button.max-dot { background:#28c841; }
.ak headerbar button.light label { color:transparent; }
.ak headerbar button.light:hover label, .ak headerbar button.light:focus label { color:rgba(0,0,0,.66); }
.ak headerbar button.light:active { opacity:.7; }
"""

_provider = None


def style(widget,cls):
    widget.get_style_context().add_class(cls)
    return widget


def decorate(window):
    global _provider
    if _provider is None:
        settings = Gtk.Settings.get_default()
        settings.set_property('gtk-application-prefer-dark-theme',True)
        try:
            settings.set_property('gtk-font-name', 'Segoe UI 10' if os.name == 'nt' else 'Inter 10')
        except TypeError:
            pass
        _provider = Gtk.CssProvider()
        _provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(),_provider,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    style(window,'ak')
    header = Gtk.HeaderBar(title='AK820 Pro',show_close_button=False,has_subtitle=False)
    lights = Gtk.Box(spacing=7,valign=Gtk.Align.CENTER)
    def zoom():
        if window.is_maximized():
            window.unmaximize()
        else:
            window.maximize()
    layout = (Gtk.Settings.get_default().get_property('gtk-decoration-layout') or ':minimize,maximize,close')
    left_side = 'close' in layout.split(':')[0]
    order = (
        ('close-dot','×','Скрыть окно и оставить синхронизацию',window.close),
        ('min-dot','−','Свернуть',window.iconify),
        ('max-dot','+','Развернуть или восстановить',zoom),
    ) if left_side else (
        ('min-dot','−','Свернуть',window.iconify),
        ('max-dot','+','Развернуть или восстановить',zoom),
        ('close-dot','×','Скрыть окно и оставить синхронизацию',window.close),
    )
    for name,symbol,tip,action in order:
        btn = style(style(Gtk.Button(label=symbol),'light'),name)
        btn.set_tooltip_text(tip)
        btn.get_accessible().set_name(tip)
        btn.set_focus_on_click(False)
        btn.connect('clicked',lambda _,fn=action:fn())
        lights.add(btn)
    if left_side:
        header.pack_start(lights)
    else:
        header.pack_end(lights)
    header.show_all()
    window.set_titlebar(header)
    return lights
