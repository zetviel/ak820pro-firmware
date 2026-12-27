import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from test_linux import kb, Simulator, ui
from editors import BIND_BOXES, combo, decode
from presets import validate_extras, write_json
from studio import icon


class EditorTests(unittest.TestCase):
    def test_photo(self):
        self.assertEqual(len(BIND_BOXES),len(kb.KEYS))
        for index,(l,t,r,b) in enumerate(BIND_BOXES):
            x,y = (l+r)/2,(t+b)/2
            hits = [i for i,(a,c,d,e) in enumerate(BIND_BOXES) if a<=x<=d and c<=y<=e]
            self.assertEqual(hits,[index])
        self.assertEqual(kb.KEYS[14][2],'VOL')

    def test_qmk(self):
        shortcut = combo([224,225],6)
        self.assertEqual(shortcut.encode('latin1'),bytes([1,2,224,1,2,225,1,1,6,1,3,225,1,3,224]))
        for raw in [shortcut,'hello'+shortcut+'\1\4'+'150|'+combo([],40),'\1\2','\1\1\xff','\1\2\xe0hello','\1\4x|','abc\1']:
            self.assertEqual(''.join(part for _,part in decode(raw)),raw)
        self.assertEqual(decode(shortcut)[0][0],'Ctrl + Shift + C')

    def test_round_trip(self):
        port = Simulator()
        old,size,_ = kb.read_profile(port)
        data = dict(old,Macros=[combo([224],25)]+old['Macros'][1:],Colors=[None]*80+[[1,2,3]])
        with TemporaryDirectory() as folder:
            path = Path(folder)/'Работа.json'
            write_json(path,data)
            saved = json.loads(path.read_text())
            ui['validate'](saved,16)
            validate_extras(saved,size)
            kb.apply(port,old,saved,size)
            self.assertEqual(kb.read_profile(port)[0]['Macros'],data['Macros'])
        for invalid in [dict(data,Colors=[[256,0,0]]*81),dict(data,Macros=['x'*size]),dict(data,Macros=['Ж'])]:
            with self.assertRaises(ValueError):
                validate_extras(invalid,size)

    def test_fedora(self):
        self.assertEqual(icon(0).size,(24,24))
        self.assertGreater(icon(0).getpixel((6,6))[2],100)
