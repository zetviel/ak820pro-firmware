from pathlib import Path
import json
import re
import zipapp
import tempfile
import shutil

root = Path(__file__).resolve().parent
import runpy

layout = runpy.run_path(str(root/'linux'/'layout.py'))
keys,codes,effects = (layout[k] for k in ('KEYS','CODES','EFFECTS'))
assert len(keys)==82 and len(codes)>120 and len(effects)==11
target = root/'dist'/'Ak820Control'
target.parent.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory() as folder:
    app = Path(folder)
    for file in (root/'linux').glob('*.py'):
        compile(file.read_text(encoding='utf-8'), file.name, 'exec')
        shutil.copy(file, app)
    assets = app/'assets'
    assets.mkdir()
    shutil.copyfile(root/'LICENSES/Inter-OFL.txt',assets/'Inter-OFL.txt')
    shutil.copyfile(root/'LICENSE',assets/'LICENSE')
    photo = root/'linux'/'assets'/'board.jpg'
    if photo.is_file():
        shutil.copyfile(photo,assets/'board.jpg')
    board = root/'firmware'/'ak820pro'
    led_keys = [tuple(item['matrix']) for item in json.loads((board/'keyboard.json').read_text(encoding='utf-8'))['rgb_matrix']['layout']]
    assert led_keys == [(r,c) for r,c,_ in keys if (r,c)!=(0,14)]
    for file in (board/'graphics/res').glob('*.q?f.c'):
        if file.name.startswith(('sonix','arch','heart','windows')): continue
        data = bytes(int(v,16) for v in re.findall(r'0x([0-9a-fA-F]{2})',file.read_text(encoding='utf-8')))
        (assets/file.stem).write_bytes(data)
    zipapp.create_archive(app, target, interpreter='/usr/bin/python3', compressed=True)
target.chmod(0o755)
print(target)
