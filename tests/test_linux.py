import datetime
import os
import json
import runpy
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
archive = os.getenv('AK_TEST_APP') or str(root/'dist'/'Ak820Control')
sys.path.insert(0,archive)
ui = runpy.run_path(archive,run_name='control')
import keyboard as kb
import service
from PIL import Image


class Recorder:
    def __init__(self):
        self.log = []

    def send(self,data):
        assert len(data)<=32
        self.log.append(data)

    def ask(self,*args):
        self.send(bytes(args))


class Simulator(Recorder):
    def __init__(self):
        super().__init__()
        self.config = struct.pack('<5BH4B',5,3,3,60,10,200,0,1,30,2)
        self.keys = {}
        self.macros = bytearray(512)
        self.rgb = {1:b'\xff',2:b'\x05',3:b'\x7f',4:b'\0\xff'}

    def ask(self,*args):
        super().ask(*args)
        p = bytearray(bytes(args).ljust(32,b'\0'))
        if args[:2]==(8,17):
            p[3:11],p[16:19] = self.config[:8],self.config[8:]
        elif args[:3]==(7,17,1):
            self.config = p[3:14]
        elif args[:2]==(8,3):
            value = self.rgb[p[2]]
            p[3:3+len(value)] = value
        elif args[:2]==(7,3):
            if p[2] not in (1,4) or self.rgb[2]!=bytes(1):
                self.rgb[p[2]] = bytes(args[3:])
        elif p[0]==18:
            off,n = p[1]*256+p[2],p[3]
            for i in range(0,n,2):
                layer,local = divmod((off+i)//2,90)
                p[4+i:6+i] = self.keys.get((layer,*divmod(local,15)),bytes(2))
        elif p[0]==12: p[1]=16
        elif p[0]==13: p[1]=2
        elif p[0] in (14,15):
            off,n = p[1]*256+p[2],p[3]
            if p[0]==14: p[4:4+n]=self.macros[off:off+n]
            else: self.macros[off:off+n]=p[4:4+n]
        elif p[0]==5: self.keys[args[1:4]]=p[4:6]
        elif p[0]==4: p[4:6]=self.keys.get(args[1:4],b'\0\0')
        return p


class Tests(unittest.TestCase):
    def test_rgb_from_disabled(self):
        port = Simulator()
        port.rgb[1] = port.rgb[2] = bytes(1)
        desired = dict(kb.read_rgb(port),RgbEffect=1,RgbBri=180,RgbSat=0)
        self.assertEqual(kb.write_rgb(port,desired),desired)
        changes = [p for p in port.log if p[0]!=8]
        self.assertEqual(changes,[bytes((7,3,2,1)),bytes((7,3,1,180)),bytes((7,3,4,0,0))])
        kb.write_rgb(port,desired,save=True)
        self.assertEqual(port.log[-1],bytes((9,3)))
        self.assertEqual(sum(p[0]==9 for p in port.log),1)

    def test_rgb_off_preset(self):
        port = Simulator()
        port.rgb[2] = bytes(1)
        desired = dict(kb.read_rgb(port),RgbHue=127,RgbBri=90)
        self.assertEqual(kb.write_rgb(port,desired,save=True),desired)
        self.assertEqual(port.rgb[2],bytes(1))

    def test_rgb_failed_verification(self):
        port = Simulator()
        before = kb.read_rgb(port)
        desired = dict(before,RgbEffect=1)
        with patch.object(kb,'read_rgb',return_value=before):
            with self.assertRaisesRegex(ValueError,'RgbEffect'):
                kb.write_rgb(port,desired,save=True)
        self.assertNotIn(bytes((9,3)),port.log)

    def test_rgb_save_preview(self):
        port = Simulator()
        desired,size,_ = kb.read_profile(port)
        desired['RgbHue'] = 42
        kb.write_rgb(port,desired)
        current,_,_ = kb.read_profile(port)
        port.log.clear()
        kb.apply(port,current,desired,size,save_preview=True)
        self.assertEqual([p for p in port.log if p[0]!=8],[bytes((9,3))])

    def test_windows_preset(self):
        p = json.loads((root/'tests/fixtures/windows.json').read_text())
        p['HomeMode']=2
        ui['validate'](p,16)
        port = Simulator()
        old,size,_ = kb.read_profile(port)
        kb.apply(port,old,p,size)
        self.assertEqual(port.keys[0,0,0],b'\0)')
        self.assertEqual(port.keys[0,5,10],b'R!')
        old,_,_ = kb.read_profile(port)
        p.update(RgbHue=120,HomeMode=3,TapTermMs=450)
        p['Macros'][0]='A'*60
        kb.apply(port,old,p,size)
        current,_,_ = kb.read_profile(port)
        self.assertEqual(current,{k:p[k] for k in current})
        port.log.clear()
        kb.apply(port,current,p,size)
        self.assertFalse(port.log)

    def test_pause(self):
        m,port = kb.Media(),Recorder()
        song = ('Я'*45,'Исполнитель',100000,True,456,'cover')
        data = bytes(range(256))*24
        with patch('time.monotonic') as tick:
            tick.return_value = 1
            m.update(port,song,data)
            self.assertEqual([p[2] for p in port.log],[2,2,2,3,1])
            for i in range(212):
                tick.return_value = 1.4+i*.006
                m.update(port,song,data)
                m.update(port,song,data)
                self.assertEqual(sum(p[0]==126 for p in port.log),i+1)
        art = [p for p in port.log if p[0]==126]
        self.assertEqual(len(art),212)
        self.assertEqual(b''.join(p[3:] for p in art),data)
        self.assertEqual(int.from_bytes(art[-1][1:3],'little'),211*29)
        port.log.clear()
        paused = song[:3]+(False,)+song[4:]
        for item in (paused,paused,song):
            m.update(port,item,data)
        self.assertEqual(port.log,[bytes([7,18,1,b])+struct.pack('<II',456,100000) for b in (0,1)])

    def test_cancel(self):
        m,port = kb.Media(),Recorder()
        song = ('A','X',5000,True,1,'url')
        with patch('time.monotonic') as tick:
            tick.return_value = 1
            m.update(port,song,bytes(6144))
            tick.return_value = 2
            m.update(port,song,bytes(6144))
            self.assertIsNotNone(m.pending)
            other = ('B',)+song[1:]
            tick.return_value = 2.1
            m.update(port,other)
            self.assertIsNone(m.pending)
            self.assertEqual(sum(p[0]==126 for p in port.log),1)
            self.assertEqual(port.log[-1][:3],bytes([7,18,1]))

    def test_setup(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(service,'HOME',Path(folder)):
            port = Simulator()
            (Path(folder)/'setup-music').touch()
            service.configure_music(port)
            service.configure_music(port)
            self.assertEqual(sum(p[:3]==bytes([7,17,1]) for p in port.log),1)
            config,_ = kb.read_config(port)
            self.assertEqual((config['LcdSleepMin'],config['MediaRevS'],config['RgbSleepMin']),(0,0,3))
            self.assertTrue((Path(folder)/'before-music.json').exists())

    def test_art(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'test.png'
            Image.new('RGB',(4,4),'red').save(path)
            self.assertEqual(service.artwork(path.as_uri()),b'\xf8\0'*3072)

    def test_clock_weather(self):
        port = Recorder()
        for wireless in (False,True):
            kb.clock(port,wireless,datetime.datetime(2026,12,13,17,8,55))
            kb.weather(port,wireless,-23,71,3,'Снег')
        usb,wx,rf,a,b = port.log
        self.assertEqual(usb,bytes([7,16,1,26,12,13,0,17,8,55]))
        self.assertEqual(wx[:7],bytes([7,19,1,1,233,71,3]))
        for data in (rf,a,b):
            self.assertEqual(len(data),32)
            self.assertEqual(data[31],sum(data[:31])%256)
        self.assertEqual(a[3:8],b'WX\x01\xe9\x03')
        self.assertEqual(a[30],sum(a[3:30])%256^165)

    def test_hid_report(self):
        port = kb.LinuxTransport.__new__(kb.LinuxTransport)
        port.fd = 100
        with patch('os.write',return_value=33) as write:
            port.send(b'\x07\x14\x02\x32\x01')
            write.assert_called_once_with(100,b'\0\x07\x14\x02\x32\x01'+bytes(27))

    def test_forecast(self):
        with patch.object(service,'download',side_effect=[b'{"results":[{"latitude":1,"longitude":2}]}',
                     b'{"current":{"temperature_2m":-3.1,"weather_code":71}}']):
            self.assertEqual(service.forecast('Иркутск'),(-3,71,3,'Снег'))

    def test_usb_limiter_media_and_persistence(self):
        m, port = kb.Media({'enabled': True, 'delay_ms': 10, 'burst': 2}), Recorder()
        song = ('Track', 'Artist', 100000, True, 0, 'cover')
        data = bytes(6144)
        with patch('time.monotonic') as tick:
            tick.return_value = 1.0
            m.update(port, song, data)
            tick.return_value = 1.4
            m.update(port, song, data)
            self.assertEqual(sum(p[0] == 126 for p in port.log), 2)
            # Within 10ms gap -> must NOT send more packets
            tick.return_value = 1.405
            m.update(port, song, data)
            self.assertEqual(sum(p[0] == 126 for p in port.log), 2)
            # After 10ms gap -> sends next burst of 2
            tick.return_value = 1.411
            m.update(port, song, data)
            self.assertEqual(sum(p[0] == 126 for p in port.log), 4)
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(service, 'HOME', Path(folder)), \
                 patch.object(service, 'LIMITER_FILE', Path(folder) / 'usb_limiter.json'):
                saved = service.save_limiter({'enabled': True, 'delay_ms': 12, 'burst': 3})
                self.assertEqual(saved, {'enabled': True, 'delay_ms': 12, 'burst': 3})
                self.assertEqual(service.load_limiter(), saved)
                clamped = service.save_limiter({'enabled': False, 'delay_ms': 999, 'burst': 0})
                self.assertEqual(clamped, {'enabled': False, 'delay_ms': 30, 'burst': 1})
                self.assertIn('выключен', kb.limiter_summary(clamped))
                self.assertIn('свободно', kb.limiter_summary(saved))


if __name__=='__main__':
    unittest.main()
