"""GTK integration test with a simulated keyboard. Requires a graphical session."""
import os
import tempfile
sandbox = tempfile.TemporaryDirectory()
os.environ['APPDATA' if os.name == 'nt' else 'XDG_CONFIG_HOME'] = sandbox.name
from unittest.mock import patch
from test_linux import ui, Simulator, kb

Gtk, Gdk, GLib = (ui[k] for k in ('Gtk','Gdk','GLib'))
port = Simulator()


class SimService:
    def __init__(self,status):
        from studio import Studio
        from pathlib import Path
        self.studio = Studio(Path(sandbox.name))

    def submit(self,action,callback):
        callback(action(port),None)


def respond(accept):
    for window in Gtk.Window.list_toplevels():
        if isinstance(window,Gtk.ColorChooserDialog):
            if window.get_property('show-editor'):
                color = Gdk.RGBA()
                color.parse('#00ff00')
                window.set_rgba(color)
                window.response(Gtk.ResponseType.OK if accept else Gtk.ResponseType.CANCEL)
            else:
                window.response(Gtk.ResponseType.CANCEL)
            break
    return False


app = Gtk.Application()
app.register(None)
Panel = ui['Panel']
with patch.dict(Panel.__init__.__globals__,Service=SimService),patch.object(Panel,'tray'):
    panel = Panel(app)
    panel.loaded(kb.read_profile(port))
    panel.enable(True)
    panel.show_all()
    panel.tabs.set_current_page(3)
    macro = panel.macros
    macro.text.set_text("test")
    macro.add_text()
    macro.mods[224].set_active(True)
    macro.tap.set_active_id('6')
    macro.add_keys()
    assert macro.parts[-1][0]=='Ctrl + C'
    macro.edit(-1)
    assert macro.parts[0][0]=='Ctrl + C'
    macro.bind()
    from types import SimpleNamespace
    scale,dx,dy = panel.board.geometry()
    panel.board.click(None,SimpleNamespace(x=dx+scale*175,y=dy+scale*360,button=1))
    assert panel.index==31
    panel.assign()
    assert panel.codes[31]==0x7700
    from tempfile import TemporaryDirectory
    from pathlib import Path
    with TemporaryDirectory() as folder:
        lib = panel.presets
        lib.folder = Path(folder)
        lib.name.set_text('Test')
        lib.save()
        assert lib.path().exists(),panel.message.get_text()
        macro.set_steps([])
        with patch.object(lib,'confirm',return_value=True):
            lib.load()
        assert macro.parts[0][0]=='Ctrl + C',panel.message.get_text()
    panel.tabs.set_current_page(1)
    for accept in (False,True):
        port.log.clear()
        GLib.timeout_add(200,respond,accept)
        panel.solid_button.clicked()
        if not accept:
            assert not port.log
        else:
            result = kb.read_rgb(port)
            assert result['RgbEffect']==1 and result['RgbHue']==85 and result['RgbBri']==result['RgbSat']==255,result
            assert bytes([9,3]) not in port.log
            print(panel.solid_button.get_label(),result)
    panel.destroy()

# Exercise the rendered photo in a real GTK window without writing to USB.
from types import SimpleNamespace
with patch.dict(Panel.__init__.__globals__,Service=SimService),patch.object(Panel,'tray'):
    panel = Panel(app)
    panel.loaded(kb.read_profile(port))
    panel.enable(True)
    panel.show_all()
    panel.status.set_text('USB  ·  2.4 ГГц')
    panel.tabs.set_current_page(4)
    board = panel.paint
    def finish():
        scale,dx,dy = board.transform()
        def event(x,y,button=1):
            return SimpleNamespace(x=x*scale+dx,y=y*scale+dy,button=button)
        board.press(None,event(249,356))
        board.motion(None,event(532,356))
        board.release(None,None)
        board.studio.supported = True
        board.studio.sent = board.studio.colors
        m = board.studio.mirror
        m.feed(bytes([3,0,0,0,3,32,0,2,2,78,2,0,0,0,255,0,5])+b'16/12'
               +bytes([2,26,37,1,0,0,255,0,5])+b'20:51'
               +bytes([2,18,77,0,140,45,235,0,13])+'-12  Снег'.encode()
               +bytes([2,26,104,0,0,0,175,0,8])+b'USB  95%',None)
        m.on = True
        m.frame = m.canvas.tobytes()
        board.refresh()
        print('Painted QWERTY',board.studio.colors[31:36])
        GLib.timeout_add(200,capture)
        return False
    def capture():
        assert panel.lights.translate_coordinates(panel,0,0)[0] > panel.get_allocated_width()*0.8
        import os
        if os.getenv('AK_TEST_RENDER'):
            import cairo
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32,panel.get_allocated_width(),panel.get_allocated_height())
            panel.check_resize()
            panel.draw(cairo.Context(surface))
            surface.write_to_png(os.environ['AK_TEST_RENDER'])
        panel.tabs.set_current_page(5)
        def close_test():
            close_btn = next(b for b in panel.lights.get_children() if b.get_style_context().has_class('close-dot'))
            close_btn.clicked()
            GLib.timeout_add(120,Gtk.main_quit)
            return False
        GLib.timeout_add(200,close_test)
        return False
    GLib.timeout_add(350,finish)
    Gtk.main()
    assert not panel.get_visible() and not board.studio.visible
    assert all(board.studio.colors[31:36])
    panel.destroy()
