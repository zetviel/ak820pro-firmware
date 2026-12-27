"""Start the packaged GTK app with no physical devices and quit via GLib."""
import os
from pathlib import Path
import runpy
import sys
import tempfile
from unittest.mock import patch

app = os.getenv('AK_TEST_APP') or str(Path(__file__).resolve().parents[1]/'dist'/'Ak820Control')
sys.path.insert(0,app)
sys.argv = [app, '--tray']
with tempfile.TemporaryDirectory() as folder:
    os.environ['APPDATA' if os.name == 'nt' else 'XDG_CONFIG_HOME'] = folder
    import keyboard
    if os.name == 'nt':
        # A running desktop copy must not intercept this simulated launch.
        import winhost
        winhost.OPEN_EVENT += '.test.' + str(os.getpid())
    from gi.repository import GLib, Gio
    ready = []

    def check():
        instance = Gio.Application.get_default()
        if instance and instance.panel:
            ready.append(not instance.panel.get_visible())
            instance.panel.open_panel()
            ready.append(instance.panel.get_visible())
            instance.quit()
            return False
        return True

    GLib.timeout_add(200, check)
    with patch.object(keyboard, 'devices', return_value={}):
        try:
            runpy.run_path(app,run_name='__main__')
        except SystemExit as exc:
            assert exc.code == 0, exc.code
    assert ready == [True,True], ready