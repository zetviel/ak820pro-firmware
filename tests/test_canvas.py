import datetime
import random
import sys
import unittest
from pathlib import Path
from PIL import Image, ImageDraw

root = Path(__file__).resolve().parents[1]
archive = str(root / 'dist' / 'Ak820Control')
if archive not in sys.path:
    sys.path.insert(0, archive)

import canvas


class McuDecoderSim:
    """Bit-exact simulator of firmware graphics/canvas.h (4 KiB ring queue + 6 opcodes)."""

    def __init__(self):
        self.gram = [0] * (128 * 128)
        self.q = bytearray()
        self.active = False
        self.overflow = False
        self.epoch = 1

    def feed_packet(self, pkt):
        assert len(pkt) <= 32
        assert pkt[0] == 0x7D
        hdr = pkt[1]
        ln = hdr & 0x1F
        reset = bool(hdr & 0x40)
        exit_mode = bool(hdr & 0x80)
        if exit_mode:
            self.q.clear()
            self.active = False
            self.epoch = (self.epoch + 1) & 0xFF
            return
        if reset:
            self.q.clear()
            self.overflow = False
            self.active = True
        elif not self.active:
            if ln == 0:
                return
            self.q.clear()
            self.active = True
        if ln > 0:
            if len(self.q) + ln > 4096:
                self.q.clear()
                self.overflow = True
                self.epoch = (self.epoch + 1) & 0xFF
                return
            self.q.extend(pkt[2:2 + ln])
            self.drain()

    def _blit(self, x, y, w, h, pixels):
        assert len(pixels) == w * h
        pos = 0
        for row in range(y, y + h):
            base = row * 128 + x
            self.gram[base:base + w] = pixels[pos:pos + w]
            pos += w

    def drain(self):
        while self.q:
            op = self.q[0]
            if len(self.q) < 5:
                return
            x, y, wm1, hm1 = self.q[1], self.q[2], self.q[3], self.q[4]
            w, h = wm1 + 1, hm1 + 1
            assert 0 <= x < 128 and 0 <= y < 128 and x + w <= 128 and y + h <= 128
            n = w * h

            if op == canvas.OP_SOLID:
                if len(self.q) < 7:
                    return
                c = (self.q[5] << 8) | self.q[6]
                del self.q[:7]
                self._blit(x, y, w, h, [c] * n)
            elif op == canvas.OP_PAL2:
                need = 9 + ((n + 7) >> 3)
                if len(self.q) < need:
                    return
                pal = [(self.q[5] << 8) | self.q[6], (self.q[7] << 8) | self.q[8]]
                data = self.q[9:need]
                del self.q[:need]
                px = []
                for b in data:
                    for k in range(8):
                        if len(px) == n:
                            break
                        px.append(pal[(b >> k) & 1])
                self._blit(x, y, w, h, px)
            elif op == canvas.OP_PAL4:
                need = 13 + ((n + 3) >> 2)
                if len(self.q) < need:
                    return
                pal = [(self.q[5 + 2 * i] << 8) | self.q[6 + 2 * i] for i in range(4)]
                data = self.q[13:need]
                del self.q[:need]
                px = []
                for b in data:
                    for k in range(4):
                        if len(px) == n:
                            break
                        px.append(pal[(b >> (2 * k)) & 3])
                self._blit(x, y, w, h, px)
            elif op == canvas.OP_PAL16:
                if len(self.q) < 6:
                    return
                cnt = self.q[5] + 1
                assert 1 <= cnt <= 16
                hdr_len = 6 + cnt * 2
                need = hdr_len + ((n + 1) >> 1)
                if len(self.q) < need:
                    return
                pal = [(self.q[6 + 2 * i] << 8) | self.q[7 + 2 * i] for i in range(cnt)]
                data = self.q[hdr_len:need]
                del self.q[:need]
                px = []
                for b in data:
                    px.append(pal[b & 0x0F])
                    if len(px) < n:
                        px.append(pal[(b >> 4) & 0x0F])
                self._blit(x, y, w, h, px)
            elif op == canvas.OP_RLE16:
                pos = 5
                px = []
                while len(px) < n:
                    if pos >= len(self.q):
                        return
                    ctrl = self.q[pos]
                    pos += 1
                    if ctrl < 128:
                        cnt = ctrl + 1
                        if pos + 2 > len(self.q):
                            return
                        c = (self.q[pos] << 8) | self.q[pos + 1]
                        pos += 2
                        px.extend([c] * cnt)
                    else:
                        cnt = ctrl - 127
                        if pos + cnt * 2 > len(self.q):
                            return
                        for _ in range(cnt):
                            px.append((self.q[pos] << 8) | self.q[pos + 1])
                            pos += 2
                assert len(px) == n
                del self.q[:pos]
                self._blit(x, y, w, h, px)
            elif op == canvas.OP_RAW16:
                need = 5 + n * 2
                if len(self.q) < need:
                    return
                px = [(self.q[5 + 2 * i] << 8) | self.q[6 + 2 * i] for i in range(n)]
                del self.q[:need]
                self._blit(x, y, w, h, px)
            else:
                raise AssertionError(f'Unknown opcode {op}')


class CanvasTests(unittest.TestCase):
    def _send_and_verify(self, diff, mcu, img, reset=False):
        stream = diff.diff_image(img)
        pkts = canvas.pack_hid_stream(stream, reset=reset, eof=True)
        for p in pkts:
            mcu.feed_packet(p)
        self.assertEqual(len(mcu.q), 0, 'Decoder left unparsed trailing bytes')
        self.assertEqual(mcu.gram, diff.shadow, 'MCU GRAM does not match host shadow buffer')
        return diff.last_stats

    def test_all_codecs_roundtrip(self):
        # Verify SOLID, PAL2, PAL4, PAL16, RLE16, RAW16 directly
        mcu = McuDecoderSim()
        cases = [
            (0, 0, 16, 16, [0x1234] * 256, canvas.OP_SOLID),
            (10, 10, 9, 7, [0x0000 if (i % 3) else 0xFFFF for i in range(63)], canvas.OP_PAL2),
            (20, 20, 11, 9, [i % 4 for i in range(99)], canvas.OP_PAL4),
            (40, 40, 16, 16, [(i * 7) % 12 for i in range(256)], canvas.OP_PAL16),
            (60, 60, 20, 4, [0xF800] * 30 + [0x07E0] * 30 + [0x001F] * 20, None),
            (80, 80, 5, 5, [i * 257 for i in range(25)], canvas.OP_RAW16),
        ]
        for x, y, w, h, px, expected_op in cases:
            enc, emitted = canvas.encode_rect(x, y, w, h, px, allow_quant=False)
            if expected_op is not None:
                self.assertEqual(enc[0], expected_op)
            for pkt in canvas.pack_hid_stream(enc, reset=False):
                mcu.feed_packet(pkt)
            self.assertEqual(len(mcu.q), 0)
            got = []
            for row in range(y, y + h):
                got.extend(mcu.gram[row * 128 + x:row * 128 + x + w])
            self.assertEqual(got, emitted)

    def test_ui_scenarios_compression_and_exactness(self):
        diff = canvas.DiffEngine(allow_quant=True)
        mcu = McuDecoderSim()
        r = canvas.Renderer()
        r.clock = lambda: 10000.0
        kb = {'battery': 95, 'home_mode': 0, 'weather_fx': 0, 'weather_fx_count': 12,
              'mac_mode': False, 'caps_lock': False, 'no_gui': False, 'clock_seconds': False}
        wx = (-5, 71, 3, 'Снег')
        t0 = datetime.datetime(2026, 12, 25, 20, 25, 0)
        t1 = datetime.datetime(2026, 12, 25, 20, 26, 0)

        # 1. Full Clock+Weather keyframe
        img0 = r.render(kb, wx, None, True, None, now_dt=t0)
        st0 = self._send_and_verify(diff, mcu, img0, reset=True)
        self.assertLess(st0['bytes'], 2500, f'Clock keyframe too big: {st0}')

        # 2. Identical frame -> 0 bytes!
        st_same = self._send_and_verify(diff, mcu, img0)
        self.assertEqual(st_same['bytes'], 0)
        self.assertEqual(st_same['packets'], 0)

        # 3. Single minute change (20:25 -> 20:26): only the last digit changes!
        img1 = r.render(kb, wx, None, True, None, now_dt=t1)
        st1 = self._send_and_verify(diff, mcu, img1)
        self.assertLess(st1['bytes'], 250, f'1-digit clock diff too big: {st1}')
        self.assertLess(st1['packets'], 10)

        # 4. PC Monitor view + 1% CPU update
        kb_mon = dict(kb, home_mode=1)
        img_m1 = r.render(kb_mon, wx, None, True, (24, 55, 42, 0, 61, 13, 32), now_dt=t1)
        st_m1 = self._send_and_verify(diff, mcu, img_m1)
        self.assertLess(st_m1['bytes'], 2000)

        img_m2 = r.render(kb_mon, wx, None, True, (25, 55, 42, 0, 61, 13, 32), now_dt=t1)
        st_m2 = self._send_and_verify(diff, mcu, img_m2)
        self.assertLess(st_m2['bytes'], 200, f'1% CPU diff too big: {st_m2}')

        # 5. Now Playing with colorful gradient/photo cover + Cyrillic text
        rng = random.Random(42)
        cover = Image.new('RGB', (128, 96))
        px = cover.load()
        for y in range(96):
            for x in range(128):
                px[x, y] = (
                    (x * 2 + rng.randint(0, 15)) & 255,
                    (y * 2 + rng.randint(0, 15)) & 255,
                    ((x + y) + rng.randint(0, 20)) & 255,
                )
        r.set_cover_image('https://example.com/art.jpg', cover)
        song = ('Очень Длинное Название Трека', 'Артист', 200000, True, 40000, 'https://example.com/art.jpg')
        img_np1 = r.render(kb, wx, song, True, None, now_dt=t1)
        st_np1 = self._send_and_verify(diff, mcu, img_np1)
        # Full 128x96 raw is 24,576 B; compressed should be < 9,000 B!
        self.assertLess(st_np1['bytes'], 9500, f'Now Playing cover frame too big: {st_np1}')

        # 6. Progress bar advances slightly -> tiny delta!
        song2 = ('Очень Длинное Название Трека', 'Артист', 200000, True, 44000, 'https://example.com/art.jpg')
        img_np2 = r.render(kb, wx, song2, True, None, now_dt=t1)
        st_np2 = self._send_and_verify(diff, mcu, img_np2)
        self.assertLess(st_np2['bytes'], 80, f'Progress bar tick too big: {st_np2}')

        # 7. Volume OSD popup and dismiss
        r.last_vol_seen = (50, False)
        r.notify_volume((65, False))
        img_vol = r.render(kb, wx, song2, True, None, now_dt=t1)
        st_vol = self._send_and_verify(diff, mcu, img_vol)
        self.assertLess(st_vol['bytes'], 1800, f'Volume OSD popup too big: {st_vol}')

        r.notify_volume((70, False))
        img_vol2 = r.render(kb, wx, song2, True, None, now_dt=t1)
        st_vol2 = self._send_and_verify(diff, mcu, img_vol2)
        self.assertLess(st_vol2['bytes'], 250, f'Volume OSD step too big: {st_vol2}')

        # Dismiss OSD -> restores only behind box!
        r.vol_until = 0.0
        img_restored = r.render(kb, wx, song2, True, None, now_dt=t1)
        st_rest = self._send_and_verify(diff, mcu, img_restored)
        self.assertLess(st_rest['bytes'], 4500, f'Volume OSD restore too big: {st_rest}')

    def test_canvas_controller_limiter(self):
        ctrl = canvas.CanvasController({'enabled': True, 'delay_ms': 8, 'burst': 2})
        self.assertEqual(ctrl.pkt_burst, 2)
        self.assertAlmostEqual(ctrl.pkt_gap, 0.008)
        ctrl.set_limiter({'enabled': False, 'delay_ms': 0, 'burst': 1})
        self.assertEqual(ctrl.pkt_burst, 8)
        self.assertEqual(ctrl.pkt_gap, 0.0)
        ctrl.set_limiter({'enabled': True, 'delay_ms': 6, 'burst': 1})
        self.assertEqual(ctrl.pkt_burst, 1)
        self.assertAlmostEqual(ctrl.pkt_gap, 0.006)


if __name__ == '__main__':
    unittest.main()
