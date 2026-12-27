from pathlib import Path
from unittest.mock import patch
from tempfile import TemporaryDirectory
import unittest
from test_linux import Recorder,kb
from studio import Studio,Mirror,font,icon
from paint import BOXES,hit


class PanelPort(Recorder):
    def ask(self,*args):
        super().ask(*args)
        data = bytearray(bytes(args).ljust(32,b'\0'))
        if args[:3]==(8,21,1):
            data[3:7]=b'AK\x01Q'
        return data


class StudioTests(unittest.TestCase):
    def test_coordinates(self):
        self.assertEqual(len(BOXES),81)
        for i,(l,t,r,b) in enumerate(BOXES):
            self.assertEqual(hit((l+r)/2,(t+b)/2),i)
        self.assertIsNone(hit(997,232)) # volume knob
        self.assertIsNone(hit(980,490)) # display
        self.assertEqual(hit(455,540),74) # space

    def test_full_board_and_erase(self):
        with TemporaryDirectory() as d,patch('time.monotonic') as clock:
            board=Studio(Path(d))
            port=PanelPort()
            media=kb.Media()
            board.colors=((0,0,0),)*81
            for n in range(12):
                clock.return_value=n*.03
                board.tick(port,media)
            self.assertEqual(board.colors,board.sent)
            self.assertEqual(len(port.log),14)
            self.assertEqual(len(port.log[2]),32)
            self.assertEqual(port.log[-1][-4:],bytes([80,0,0,0]))
            board.colors=board.colors[:-1]+(None,)
            clock.return_value=1
            board.tick(port,media)
            self.assertEqual(port.log[-1],bytes([7,21,2,1,208,0,0,0]))
            board.save()
            self.assertEqual(Studio(Path(d)).colors,board.colors)

    def test_pause_mirror_during_art(self):
        with TemporaryDirectory() as d:
            board=Studio(Path(d))
            port=PanelPort()
            media=kb.Media()
            board.tick(port,media)
            port.log.clear()
            board.tick(port,media)
            self.assertFalse(port.log)
            board.visible=True
            media.pending=bytes(6144)
            board.tick(port,media)
            self.assertFalse(port.log)
            media.pending=None
            board.tick(port,media)
            self.assertEqual(port.log[0],bytes([8,21,3,1]))

    def test_partial_stream(self):
        commands = bytes([1,0,0,127,127,0,0,0,1,3,0,0,0,2,1,40,0,0,0,255,0,6])+'Снег'.encode()[:6]
        a,b=Mirror(),Mirror()
        a.feed(commands,None)
        for c in commands:
            b.feed(bytes([c]),None)
        self.assertEqual(a.canvas.tobytes(),b.canvas.tobytes())
        self.assertTrue(b.canvas.crop((0,40,100,70)).getbbox())
        self.assertFalse(b.pending)
        for i in range(5):
            self.assertTrue(icon(i).getbbox())
        self.assertIn('Ю',font(False))

    def test_cover_and_progress(self):
        m=Mirror()
        m.feed(bytes([4,32,127,5,50,1]),bytes([248,0])*3072)
        self.assertEqual(m.canvas.getpixel((50,50)),(248,0,0))
        self.assertEqual(m.canvas.getpixel((12,119)),(30,215,96))


if __name__=='__main__':
    unittest.main()
