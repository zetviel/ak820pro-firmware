"""Smart 128x128 shadow-framebuffer compositor and compressed dirty-rect encoder.

Protocol (bypass VIA echo via 0x7D Raw HID reports):
  Byte 0: 0x7D
  Byte 1: flags_len
          bits 0..4: payload length (0..30)
          bit 5 (0x20): END_OF_FRAME
          bit 6 (0x40): RESET_STREAM (clear MCU queue & resync decoder)
          bit 7 (0x80): EXIT_CANVAS  (yield LCD back to native QMK UI)
  Bytes 2..31: packed stream of drawing opcodes:
    0x01 SOLID : [1, x, y, w-1, h-1, hi, lo]
    0x02 PAL2  : [2, x, y, w-1, h-1, c0(2), c1(2), 1bpp LSB-first...]
    0x03 PAL4  : [3, x, y, w-1, h-1, c0..c3(8), 2bpp LSB-first...]
    0x04 PAL16 : [4, x, y, w-1, h-1, pal_cnt-1, pal(cnt*2), 4bpp low-nibble-first...]
    0x05 RLE16 : [5, x, y, w-1, h-1, PackBits16 stream...]
    0x06 RAW16 : [6, x, y, w-1, h-1, raw RGB565_BE...]
"""
import datetime
import random
import struct
import os
import time
from functools import lru_cache
from PIL import Image, ImageDraw

WIDTH = 128
HEIGHT = 128
TILE = 8
GRID = WIDTH // TILE  # 16x16 tiles of 8x8 pixels

OP_SOLID = 0x01
OP_PAL2 = 0x02
OP_PAL4 = 0x03
OP_PAL16 = 0x04
OP_RLE16 = 0x05
OP_RAW16 = 0x06

FLAG_EOF = 0x20
FLAG_RESET = 0x40
FLAG_EXIT = 0x80

# Precomputed RGB888 -> RGB565_BE helpers for fast pure-Python conversion.
_R5 = [((r & 0xF8) << 8) for r in range(256)]
_G6 = [((g & 0xFC) << 3) for g in range(256)]
_B5 = [(b >> 3) for b in range(256)]
_U16_BE = [struct.pack('>H', v) for v in range(65536)]


def rgb_bytes_to_565(rgb_bytes):
    """Convert raw RGB888 bytes to a list of big-endian uint16 ints (0..65535)."""
    r5, g6, b5 = _R5, _G6, _B5
    # struct.iter_unpack is C-accelerated and very fast on small rects / full 128x128
    return [r5[r] | g6[g] | b5[b] for r, g, b in struct.iter_unpack('BBB', rgb_bytes)]


def u16_list_to_be_bytes(pixels):
    pack = _U16_BE
    return b''.join(pack[v] for v in pixels)


def encode_rle16(pixels):
    """PackBits-16 RLE encoder matching canvas.h CDEC_RLE_* decoder."""
    out = bytearray()
    n = len(pixels)
    i = 0
    pack = _U16_BE
    while i < n:
        # Check for a repeat run of length >= 2
        v = pixels[i]
        run = 1
        limit = min(n, i + 128)
        while i + run < limit and pixels[i + run] == v:
            run += 1
        if run >= 2:
            out.append(run - 1)  # 0..127 -> repeat (ctrl+1) times
            out.extend(pack[v])
            i += run
        else:
            # Literal run until we see a repeat of length >= 3 (or 2 at end)
            start = i
            i += 1
            lit_limit = min(n, start + 128)
            while i < lit_limit:
                if i + 2 < n and pixels[i] == pixels[i + 1] == pixels[i + 2]:
                    break
                i += 1
            lit_len = i - start
            out.append(127 + lit_len)  # 128..255 -> (ctrl-127) literals
            for j in range(start, i):
                out.extend(pack[pixels[j]])
    return bytes(out)


def _quantize_rect_16(pixels):
    """Fast perceptual RGB565 quantization to <=16 colors using median-cut on 5/6/5 channels.

    Returns (palette_u16_list, mapped_pixels_u16_list, indices_list).
    """
    counts = {}
    for p in pixels:
        counts[p] = counts.get(p, 0) + 1
    if len(counts) <= 16:
        pal = list(counts.keys())
        idx_map = {c: i for i, c in enumerate(pal)}
        return pal, pixels, [idx_map[p] for p in pixels]

    # Build weighted RGB565 boxes: (r5, g6, b5, u16, count)
    items = [((c >> 11) & 31, (c >> 5) & 63, c & 31, c, cnt) for c, cnt in counts.items()]
    boxes = [items]

    while len(boxes) < 16:
        # Pick box with largest weighted color spread
        best_i = -1
        best_score = -1
        best_axis = 0
        for bi, box in enumerate(boxes):
            if len(box) <= 1:
                continue
            r_vals = [t[0] for t in box]
            g_vals = [t[1] for t in box]
            b_vals = [t[2] for t in box]
            # Perceptual weights: green > red > blue (in 5/6/5 scale)
            dr = (max(r_vals) - min(r_vals)) * 2
            dg = (max(g_vals) - min(g_vals))
            db = (max(b_vals) - min(b_vals)) * 2
            span = max(dr, dg, db)
            if span == 0:
                continue
            weight = sum(t[4] for t in box)
            score = span * weight
            if score > best_score:
                best_score = score
                best_i = bi
                best_axis = 1 if dg >= dr and dg >= db else (0 if dr >= db else 2)
        if best_i < 0:
            break
        box = sorted(boxes.pop(best_i), key=lambda t: t[best_axis])
        half = sum(t[4] for t in box) // 2
        acc = 0
        split = 1
        for k, t in enumerate(box):
            acc += t[4]
            if acc >= half and k + 1 < len(box):
                split = k + 1
                break
        boxes.append(box[:split])
        boxes.append(box[split:])

    pal = []
    color_to_idx = {}
    for bi, box in enumerate(boxes):
        tot = sum(t[4] for t in box)
        r = round(sum(t[0] * t[4] for t in box) / tot)
        g = round(sum(t[1] * t[4] for t in box) / tot)
        b = round(sum(t[2] * t[4] for t in box) / tot)
        rep = (r << 11) | (g << 5) | b
        pal.append(rep)
        for t in box:
            color_to_idx[t[3]] = bi

    indices = [color_to_idx[p] for p in pixels]
    mapped = [pal[i] for i in indices]
    return pal, mapped, indices


def _pack_pal2(x, y, w, h, pal, indices):
    out = bytearray((OP_PAL2, x, y, w - 1, h - 1))
    out.extend(_U16_BE[pal[0]])
    out.extend(_U16_BE[pal[1] if len(pal) > 1 else pal[0]])
    b = 0
    bit = 0
    for idx in indices:
        if idx:
            b |= (1 << bit)
        bit += 1
        if bit == 8:
            out.append(b)
            b = 0
            bit = 0
    if bit:
        out.append(b)
    return bytes(out)


def _pack_pal4(x, y, w, h, pal, indices):
    out = bytearray((OP_PAL4, x, y, w - 1, h - 1))
    for k in range(4):
        out.extend(_U16_BE[pal[k] if k < len(pal) else 0])
    b = 0
    shift = 0
    for idx in indices:
        b |= (idx << shift)
        shift += 2
        if shift == 8:
            out.append(b)
            b = 0
            shift = 0
    if shift:
        out.append(b)
    return bytes(out)


def _pack_pal16(x, y, w, h, pal, indices):
    out = bytearray((OP_PAL16, x, y, w - 1, h - 1, len(pal) - 1))
    for c in pal:
        out.extend(_U16_BE[c])
    n = len(indices)
    for i in range(0, n, 2):
        lo = indices[i]
        hi = indices[i + 1] if i + 1 < n else 0
        out.append(lo | (hi << 4))
    return bytes(out)


def encode_rect(x, y, w, h, pixels, allow_quant=True):
    """Choose the smallest codec among SOLID, PAL2, PAL4, PAL16, RLE16, RAW16.

    Returns (encoded_bytes, emitted_pixels_u16) where emitted_pixels_u16 matches
    the exact RGB565 pixels decoded by the MCU so the shadow buffer stays bit-exact.
    """
    n = w * h
    # Collect unique colors (short-circuit above 16)
    uniq = {}
    many = False
    for p in pixels:
        if p not in uniq:
            if len(uniq) == 16:
                many = True
                break
            uniq[p] = len(uniq)

    if not many and len(uniq) == 1:
        c = pixels[0]
        return bytes((OP_SOLID, x, y, w - 1, h - 1)) + _U16_BE[c], pixels

    # Baseline lossless candidates
    raw_len = 5 + n * 2
    rle_body = encode_rle16(pixels)
    rle_len = 5 + len(rle_body)

    best_len = raw_len
    best_kind = OP_RAW16
    best_payload = None
    best_pixels = pixels

    if rle_len < best_len:
        best_len = rle_len
        best_kind = OP_RLE16
        best_payload = bytes((OP_RLE16, x, y, w - 1, h - 1)) + rle_body

    if not many:
        k = len(uniq)
        if k <= 2:
            cand_len = 9 + ((n + 7) >> 3)
            if cand_len < best_len:
                pal = list(uniq.keys())
                indices = [uniq[p] for p in pixels]
                best_len = cand_len
                best_kind = OP_PAL2
                best_payload = _pack_pal2(x, y, w, h, pal, indices)
        elif k <= 4:
            cand_len = 13 + ((n + 3) >> 2)
            if cand_len < best_len:
                pal = list(uniq.keys())
                indices = [uniq[p] for p in pixels]
                best_len = cand_len
                best_kind = OP_PAL4
                best_payload = _pack_pal4(x, y, w, h, pal, indices)
        else:
            cand_len = 6 + k * 2 + ((n + 1) >> 1)
            if cand_len < best_len:
                pal = list(uniq.keys())
                indices = [uniq[p] for p in pixels]
                best_len = cand_len
                best_kind = OP_PAL16
                best_payload = _pack_pal16(x, y, w, h, pal, indices)
    elif allow_quant and n >= 32:
        # High-color photo tile: try perceptual 16-color PAL16 if it saves >= 25% over best lossless
        q_len = 6 + 32 + ((n + 1) >> 1)
        if q_len * 4 <= best_len * 3:
            pal, mapped, indices = _quantize_rect_16(pixels)
            q_actual = 6 + len(pal) * 2 + ((n + 1) >> 1)
            if q_actual * 4 <= best_len * 3:
                best_len = q_actual
                best_kind = OP_PAL16
                best_payload = _pack_pal16(x, y, w, h, pal, indices)
                best_pixels = mapped

    if best_kind == OP_RAW16:
        best_payload = bytes((OP_RAW16, x, y, w - 1, h - 1)) + u16_list_to_be_bytes(pixels)
    return best_payload, best_pixels


class DiffEngine:
    """Maintains exact 128x128 RGB565 shadow buffer and emits optimal dirty-rect streams."""

    def __init__(self, allow_quant=True):
        self.allow_quant = allow_quant
        self.shadow = None  # list of 16384 uint16 RGB565 values currently on LCD
        self.prev_rgb = None
        self.last_stats = {'rects': 0, 'bytes': 0, 'packets': 0, 'pixels': 0, 'codecs': {}}

    def invalidate(self):
        self.shadow = None
        self.prev_rgb = None

    def _extract_rect(self, buf, x, y, w, h):
        if x == 0 and w == WIDTH:
            return buf[y * WIDTH:(y + h) * WIDTH]
        out = []
        for row in range(y, y + h):
            base = row * WIDTH + x
            out.extend(buf[base:base + w])
        return out

    def _write_shadow_rect(self, x, y, w, h, pixels):
        sh = self.shadow
        if x == 0 and w == WIDTH:
            sh[y * WIDTH:(y + h) * WIDTH] = pixels
            return
        pos = 0
        for row in range(y, y + h):
            base = row * WIDTH + x
            sh[base:base + w] = pixels[pos:pos + w]
            pos += w

    def _tight_crop(self, new_buf, x0, y0, x1, y1):
        """Shrink rectangle [x0..x1, y0..y1] (inclusive) to exact changed pixels."""
        sh = self.shadow
        if sh is None:
            return x0, y0, x1, y1
        min_x, min_y = x1 + 1, y1 + 1
        max_x, max_y = x0 - 1, y0 - 1
        for y in range(y0, y1 + 1):
            base = y * WIDTH
            if new_buf[base + x0:base + x1 + 1] == sh[base + x0:base + x1 + 1]:
                continue
            if y < min_y:
                min_y = y
            if y > max_y:
                max_y = y
            for x in range(x0, x1 + 1):
                if new_buf[base + x] != sh[base + x]:
                    if x < min_x:
                        min_x = x
                    if x > max_x:
                        max_x = x
        if max_x < min_x:
            return None
        return min_x, min_y, max_x, max_y

    def diff_image(self, img):
        """Compare PIL 128x128 RGB Image against shadow buffer and return packed opcode bytes."""
        rgb = img.tobytes()
        if self.shadow is not None and rgb == self.prev_rgb:
            self.last_stats = {'rects': 0, 'bytes': 0, 'packets': 0, 'pixels': 0, 'codecs': {}}
            return b''

        # Fast-path row prefilter when shadow exists: only convert changed rows to RGB565!
        stream = bytearray()
        codecs = {}
        rect_count = 0
        total_px = 0

        if self.shadow is None:
            new_buf = rgb_bytes_to_565(rgb)
            # Sample dominant background color (e.g. black on Clock/Monitor) to pre-clear in 7 bytes!
            sample_counts = {}
            for i in range(0, WIDTH * HEIGHT, 17):
                v = new_buf[i]
                sample_counts[v] = sample_counts.get(v, 0) + 1
            dom_col, dom_cnt = max(sample_counts.items(), key=lambda kv: kv[1])
            if dom_cnt * 100 >= (WIDTH * HEIGHT // 17) * 25:
                stream.extend(bytes((OP_SOLID, 0, 0, WIDTH - 1, HEIGHT - 1)) + _U16_BE[dom_col])
                self.shadow = [dom_col] * (WIDTH * HEIGHT)
                codecs[OP_SOLID] = 1
                rect_count = 1
                total_px = WIDTH * HEIGHT
                dirty_grid = [[False] * GRID for _ in range(GRID)]
                for ty in range(GRID):
                    y0 = ty * TILE
                    for tx in range(GRID):
                        x0 = tx * TILE
                        for y in range(y0, y0 + TILE):
                            base = y * WIDTH + x0
                            if any(v != dom_col for v in new_buf[base:base + TILE]):
                                dirty_grid[ty][tx] = True
                                break
                is_keyframe = False  # enable tight-cropping against pre-cleared dom_col!
            else:
                dirty_grid = [[True] * GRID for _ in range(GRID)]
                self.shadow = [0xFFFF ^ new_buf[0]] * (WIDTH * HEIGHT)
                is_keyframe = True
        else:
            prev_rgb = self.prev_rgb
            new_buf = self.shadow.copy()
            dirty_grid = [[False] * GRID for _ in range(GRID)]
            r5, g6, b5 = _R5, _G6, _B5
            any_dirty = False
            for ty in range(GRID):
                y0 = ty * TILE
                # Quick C-level band check (8 rows = 3072 bytes)
                band_off = y0 * WIDTH * 3
                band_end = (y0 + TILE) * WIDTH * 3
                if prev_rgb is not None and rgb[band_off:band_end] == prev_rgb[band_off:band_end]:
                    continue
                for y in range(y0, y0 + TILE):
                    row_off = y * WIDTH * 3
                    if prev_rgb is not None and rgb[row_off:row_off + WIDTH * 3] == prev_rgb[row_off:row_off + WIDTH * 3]:
                        continue
                    base = y * WIDTH
                    for tx in range(GRID):
                        x0 = tx * TILE
                        p_off = row_off + x0 * 3
                        if prev_rgb is not None and rgb[p_off:p_off + TILE * 3] == prev_rgb[p_off:p_off + TILE * 3]:
                            continue
                        sh = self.shadow
                        tile_diff = False
                        for dx in range(TILE):
                            idx3 = p_off + dx * 3
                            c = r5[rgb[idx3]] | g6[rgb[idx3 + 1]] | b5[rgb[idx3 + 2]]
                            new_buf[base + x0 + dx] = c
                            if c != sh[base + x0 + dx]:
                                tile_diff = True
                        if tile_diff:
                            dirty_grid[ty][tx] = True
                            any_dirty = True
            if not any_dirty:
                self.prev_rgb = rgb
                self.last_stats = {'rects': 0, 'bytes': 0, 'packets': 0, 'pixels': 0, 'codecs': {}}
                return b''
            is_keyframe = False

        # Classify each dirty 8x8 tile: solid color value (int) or None (textured/mixed)
        tile_solid = [[None] * GRID for _ in range(GRID)]
        for ty in range(GRID):
            for tx in range(GRID):
                if not dirty_grid[ty][tx]:
                    continue
                y0, x0 = ty * TILE, tx * TILE
                c0 = new_buf[y0 * WIDTH + x0]
                solid = True
                for y in range(y0, y0 + TILE):
                    base = y * WIDTH + x0
                    row = new_buf[base:base + TILE]
                    if any(v != c0 for v in row):
                        solid = False
                        break
                if solid:
                    tile_solid[ty][tx] = c0

        # Pass 1: Greedily merge maximal SOLID rectangles of identical color
        for ty in range(GRID):
            for tx in range(GRID):
                c = tile_solid[ty][tx]
                if c is None or not dirty_grid[ty][tx]:
                    continue
                tx1 = tx
                while tx1 + 1 < GRID and dirty_grid[ty][tx1 + 1] and tile_solid[ty][tx1 + 1] == c:
                    tx1 += 1
                ty1 = ty
                while ty1 + 1 < GRID:
                    if all(dirty_grid[ty1 + 1][x] and tile_solid[ty1 + 1][x] == c for x in range(tx, tx1 + 1)):
                        ty1 += 1
                    else:
                        break
                for yy in range(ty, ty1 + 1):
                    for xx in range(tx, tx1 + 1):
                        dirty_grid[yy][xx] = False
                        tile_solid[yy][xx] = None
                x0, y0 = tx * TILE, ty * TILE
                x1, y1 = (tx1 + 1) * TILE - 1, (ty1 + 1) * TILE - 1
                if not is_keyframe:
                    cropped = self._tight_crop(new_buf, x0, y0, x1, y1)
                    if cropped is None:
                        continue
                    x0, y0, x1, y1 = cropped
                w, h = x1 - x0 + 1, y1 - y0 + 1
                stream.extend(bytes((OP_SOLID, x0, y0, w - 1, h - 1)) + _U16_BE[c])
                self._write_shadow_rect(x0, y0, w, h, [c] * (w * h))
                codecs[OP_SOLID] = codecs.get(OP_SOLID, 0) + 1
                rect_count += 1
                total_px += w * h

        # Pass 2: Greedily merge remaining dirty tiles into bounded rects (up to 32x16 for text/UI sharing),
        #         tight-crop to exact changed pixels, and compare merged vs split cost!
        for ty in range(GRID):
            for tx in range(GRID):
                if not dirty_grid[ty][tx]:
                    continue
                tx1 = tx
                while tx1 + 1 < GRID and dirty_grid[ty][tx1 + 1] and (tx1 - tx + 1) < 4:
                    tx1 += 1
                ty1 = ty
                while ty1 + 1 < GRID and (ty1 - ty + 1) < 2:
                    if all(dirty_grid[ty1 + 1][x] for x in range(tx, tx1 + 1)):
                        ty1 += 1
                    else:
                        break
                tiles = []
                for yy in range(ty, ty1 + 1):
                    for xx in range(tx, tx1 + 1):
                        dirty_grid[yy][xx] = False
                        tiles.append((xx, yy))

                x0, y0 = tx * TILE, ty * TILE
                x1, y1 = (tx1 + 1) * TILE - 1, (ty1 + 1) * TILE - 1
                if not is_keyframe:
                    cropped = self._tight_crop(new_buf, x0, y0, x1, y1)
                    if cropped is None:
                        continue
                    x0, y0, x1, y1 = cropped
                w, h = x1 - x0 + 1, y1 - y0 + 1
                merged_px = self._extract_rect(new_buf, x0, y0, w, h)
                merged_bytes, merged_out = encode_rect(x0, y0, w, h, merged_px, self.allow_quant)

                # If merged covers >1 tile, verify splitting into individual tight tiles isn't cheaper
                use_split = False
                if len(tiles) > 1 and len(merged_bytes) > 24:
                    split_items = []
                    split_len = 0
                    for xx, yy in tiles:
                        sx0, sy0 = xx * TILE, yy * TILE
                        sx1, sy1 = sx0 + TILE - 1, sy0 + TILE - 1
                        if not is_keyframe:
                            sc = self._tight_crop(new_buf, sx0, sy0, sx1, sy1)
                            if sc is None:
                                continue
                            sx0, sy0, sx1, sy1 = sc
                        sw, sh = sx1 - sx0 + 1, sy1 - sy0 + 1
                        spx = self._extract_rect(new_buf, sx0, sy0, sw, sh)
                        sb, sout = encode_rect(sx0, sy0, sw, sh, spx, self.allow_quant)
                        split_items.append((sx0, sy0, sw, sh, sb, sout))
                        split_len += len(sb)
                    if split_len < len(merged_bytes):
                        use_split = True
                        for sx0, sy0, sw, sh, sb, sout in split_items:
                            stream.extend(sb)
                            self._write_shadow_rect(sx0, sy0, sw, sh, sout)
                            op = sb[0]
                            codecs[op] = codecs.get(op, 0) + 1
                            rect_count += 1
                            total_px += sw * sh

                if not use_split:
                    stream.extend(merged_bytes)
                    self._write_shadow_rect(x0, y0, w, h, merged_out)
                    op = merged_bytes[0]
                    codecs[op] = codecs.get(op, 0) + 1
                    rect_count += 1
                    total_px += w * h

        self.prev_rgb = rgb
        packets = (len(stream) + 29) // 30 if stream else 0
        self.last_stats = {
            'rects': rect_count,
            'bytes': len(stream),
            'packets': packets,
            'pixels': total_px,
            'codecs': codecs,
        }
        return bytes(stream)

    def shadow_image(self):
        """Return current 128x128 RGB PIL Image directly from the exact shadow buffer."""
        if self.shadow is None:
            return Image.new('RGB', (WIDTH, HEIGHT))
        raw = bytearray(WIDTH * HEIGHT * 3)
        for i, v in enumerate(self.shadow):
            raw[i * 3] = (v >> 8) & 0xF8
            raw[i * 3 + 1] = (v >> 3) & 0xFC
            raw[i * 3 + 2] = (v & 0x1F) << 3
        return Image.frombytes('RGB', (WIDTH, HEIGHT), bytes(raw))


def pack_hid_stream(stream_bytes, reset=False, eof=True):
    """Split packed opcode bytes into 32-byte 0x7D Raw HID reports (up to 30 bytes payload each)."""
    if not stream_bytes:
        if reset:
            return [bytes((0x7D, FLAG_RESET | (FLAG_EOF if eof else 0)))]
        return []
    packets = []
    n = len(stream_bytes)
    for off in range(0, n, 30):
        chunk = stream_bytes[off:off + 30]
        hdr = len(chunk)
        if off == 0 and reset:
            hdr |= FLAG_RESET
        if off + 30 >= n and eof:
            hdr |= FLAG_EOF
        packets.append(bytes((0x7D, hdr)) + chunk)
    return packets


# ---- Built-in AK820 Pro UI Compositor (reuses firmware QFF fonts & QGF icons) ----

def _load_asset(name):
    try:
        return __loader__.get_data(os.path.join(os.path.dirname(__file__), 'assets', name))
    except Exception:
        from pathlib import Path
        here = Path(__file__).resolve().parent
        p = here / 'assets' / name
        if p.exists():
            return p.read_bytes()
        # Fallback to firmware .c resource if running directly from source tree
        import re
        fw = here.parent.parent / 'ak820-qmk-build/qmk_firmware/keyboards/a_jazz/ak820pro/graphics/res' / (name + '.c')
        return bytes(int(v, 16) for v in re.findall(r'0x([0-9a-fA-F]{2})', fw.read_text()))


def _unpack_rle(data, size):
    out = bytearray()
    i = 0
    while len(out) < size and i < len(data):
        n = data[i]
        i += 1
        if n < 128:
            out.extend(data[i:i + 1] * n)
            i += 1
        else:
            n -= 127
            out.extend(data[i:i + n])
            i += n
    return out[:size]


@lru_cache(None)
def _load_icon(name):
    data = _load_asset(name + '_icon_24x24.qgf')
    raw = _unpack_rle(data[48:], 1152) if data[39] else data[48:]
    rgb = bytearray(24 * 24 * 3)
    for i in range(24 * 24):
        v = (raw[2 * i] << 8) | raw[2 * i + 1]
        rgb[i * 3] = (v >> 8) & 0xF8
        rgb[i * 3 + 1] = (v >> 3) & 0xFC
        rgb[i * 3 + 2] = (v & 0x1F) << 3
    return Image.frombytes('RGB', (24, 24), bytes(rgb))


@lru_cache(None)
def _load_font(big):
    f = _load_asset('Iosevka-Regular-30.qff' if big else 'Iosevka-Medium-20.qff')
    chars = {}
    pos = 25
    if f[18]:
        pos += 5
        for cp in range(32, 127):
            chars[chr(cp)] = int.from_bytes(f[pos:pos + 3], 'little')
            pos += 3
    count = int.from_bytes(f[19:21], 'little')
    if count:
        pos += 5
        for _ in range(count):
            chars[chr(int.from_bytes(f[pos:pos + 3], 'little'))] = int.from_bytes(f[pos + 3:pos + 6], 'little')
            pos += 6
    height, bpp = f[17], 1 << f[21]
    mask = (1 << bpp) - 1
    glyphs = {}
    for ch, val in chars.items():
        width = val & 63
        n = width * height
        raw = _unpack_rle(f[pos + 5 + (val >> 6):], (n * bpp + 7) // 8)
        pixels = bytes(((raw[i * bpp // 8] >> (i * bpp % 8)) & mask) * 255 // mask for i in range(n))
        glyphs[ch] = Image.frombytes('L', (width, height), pixels)
    return glyphs, height


def _text_width(glyphs, text):
    return sum(glyphs[ch].width for ch in text if ch in glyphs)


def _draw_text(canvas, x, y, glyphs, text, color, shadow=False):
    for ch in text:
        mask = glyphs.get(ch)
        if mask is None:
            continue
        if x >= WIDTH:
            break
        if shadow:
            canvas.paste((0, 0, 0), (x + 1, y + 1), mask)
        canvas.paste(color, (x, y), mask)
        x += mask.width


def _trim_ellipsis(glyphs, text, max_px):
    while text:
        cand = text + '...'
        if _text_width(glyphs, cand) <= max_px:
            return cand
        text = text[:-1]
    return '...'


def _wrap_title(glyphs, text, max_px):
    l1 = l2 = ''
    words = text.split()
    overflow = False
    line = 0
    for w in words:
        cur = l1 if line == 0 else l2
        cand = (cur + ' ' + w) if cur else w
        if _text_width(glyphs, cand) <= max_px:
            if line == 0:
                l1 = cand
            else:
                l2 = cand
            continue
        if not cur:
            # Single long word
            part = ''
            for ch in w:
                if _text_width(glyphs, part + ch) <= max_px:
                    part += ch
                else:
                    break
            if line == 0:
                l1 = part
            else:
                l2 = part
            overflow = True
            break
        if line == 0:
            line = 1
            part = ''
            for ch in w:
                if _text_width(glyphs, part + ch) <= max_px:
                    part += ch
                else:
                    break
            l2 = part
            if len(part) < len(w):
                overflow = True
                break
        else:
            overflow = True
            break
    if overflow:
        if l2:
            l2 = _trim_ellipsis(glyphs, l2, max_px)
        else:
            l1 = _trim_ellipsis(glyphs, l1, max_px)
    return l1, l2


def _fit_line(glyphs, text, max_px):
    if _text_width(glyphs, text) <= max_px:
        return text
    part = ''
    for ch in text:
        if _text_width(glyphs, part + ch) <= max_px:
            part += ch
        else:
            break
    return _trim_ellipsis(glyphs, part, max_px)


class Renderer:
    """Renders the 128x128 AK820 Pro UI onto a PIL Image using the board's exact fonts & icons."""

    def __init__(self):
        self.rng = random.Random(0x13579BDF)
        self.drops = []
        self.last_fx_mode = 0
        self.last_fx_tick = 0.0
        self.cover_key = None
        self.cover_img = None  # 128x96 RGB
        self.pause_since = 0.0
        self.last_track_id = None
        self.vol_until = 0.0
        self.vol_state = None  # (pct, muted)
        self.last_vol_seen = None
        self.clock = time.monotonic

    def set_cover_image(self, url, pil_image):
        if url is None or pil_image is None:
            self.cover_key = None
            self.cover_img = None
            return
        if self.cover_key == url and self.cover_img is not None:
            return
        small = pil_image.convert('RGB').resize((128, 96), Image.Resampling.LANCZOS)
        # Slightly dim background art so white/grey song text is crisp and readable
        self.cover_img = small.point(lambda v: (v * 188) >> 8)
        self.cover_key = url

    def notify_volume(self, vol):
        if vol is None:
            return
        if self.last_vol_seen is not None and vol != self.last_vol_seen:
            self.vol_state = vol
            self.vol_until = self.clock() + 1.8
        self.last_vol_seen = vol

    def _active_fx(self, kb_state, wx):
        if kb_state.get('preview_active'):
            mode = kb_state.get('preview_mode', 0)
            cnt = kb_state.get('preview_count', 12)
        else:
            mode = kb_state.get('weather_fx', 0)
            cnt = kb_state.get('weather_fx_count', 12)
        cnt = max(1, min(30, cnt))
        if mode == 1:
            return 0, cnt
        if mode == 2:
            return 1, cnt
        if mode == 3:
            return 2, cnt
        if wx is not None:
            if wx[2] == 2:
                return 1, cnt
            if wx[2] == 3:
                return 2, cnt
        return 0, cnt

    def _step_drops(self, eff, cnt, is_monitor, is_np, now):
        max_y = 126 if (is_np or is_monitor) else 102
        if eff == 0:
            self.drops = []
            self.last_fx_mode = 0
            return
        if eff != self.last_fx_mode or len(self.drops) < cnt:
            self.drops = []
            for i in range(cnt):
                x = (125 if (i & 1) else 1) if is_monitor else self.rng.randint(3, 123)
                y = self.rng.randint(32, max(34, max_y - 6))
                vy = (3 + (i % 3)) if eff == 1 else (1 + (i % 2))
                vx = -1 if eff == 1 else (1 if (i & 1) else -1)
                self.drops.append([x, y, vy, vx])
            self.last_fx_mode = eff
            self.last_fx_tick = now
            return
        if len(self.drops) > cnt:
            self.drops = self.drops[:cnt]

        period = 0.065 if eff == 1 else 0.095
        if now - self.last_fx_tick < period:
            return
        self.last_fx_tick = now
        for i, d in enumerate(self.drops):
            d[1] += d[2]
            if eff == 1:
                d[0] += d[3]
            elif self.rng.randint(0, 3) == 0:
                d[0] += 1 if self.rng.randint(0, 1) else -1
            if d[0] < 3:
                d[0] = 123
            elif d[0] > 123:
                d[0] = 3
            if d[1] >= max_y - 4:
                d[1] = 32
                d[0] = self.rng.randint(3, 123)
            if is_monitor:
                d[0] = 125 if (i & 1) else 1

    def render(self, kb_state, wx, song, covers_enabled, sys_stats, now_dt=None):
        """Render complete 128x128 RGB PIL Image for current host + keyboard state."""
        now_m = self.clock()
        now_dt = now_dt or datetime.datetime.now()
        img = Image.new('RGB', (WIDTH, HEIGHT), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        small, _ = _load_font(False)
        big, _ = _load_font(True)

        # ---- Top status header (y=0..29) ----
        img.paste(_load_icon('apple' if kb_state.get('mac_mode') else 'fedora'), (0, 0))
        img.paste(_load_icon('cable'), (32, 0))

        date_str = f'{now_dt.day:02d}/{now_dt.month:02d}'
        dw = _text_width(small, date_str)
        _draw_text(img, WIDTH - 1 - dw, 2, small, date_str, (255, 255, 255))

        batt = max(0, min(100, kb_state.get('battery', 100)))
        draw.rectangle((4, 26, 124, 28), fill=(45, 45, 45))
        fw = (120 * batt) // 100
        if fw > 0:
            draw.rectangle((4, 26, 4 + fw, 28), fill=(36, 230, 96))

        # ---- Decide active view ----
        media_rev = kb_state.get('media_revert_s', 60)
        force_clock = kb_state.get('force_clock', False)
        show_np = False
        if song and not force_clock:
            track_id = (song[0], song[1])
            if track_id != self.last_track_id:
                self.last_track_id = track_id
                self.pause_since = 0.0
            if song[3]:  # playing
                self.pause_since = 0.0
                show_np = True
            else:
                if self.pause_since == 0.0:
                    self.pause_since = now_m
                show_np = (media_rev == 0) or ((now_m - self.pause_since) < media_rev)
        else:
            self.pause_since = 0.0
            self.last_track_id = None

        home_mode = kb_state.get('home_mode', 0)
        if show_np:
            view = 1
        elif home_mode == 1:
            view = 2
        elif home_mode in (2, 3) and sys_stats is not None:
            period_s = 300 if home_mode == 2 else 600
            sec_of_day = now_dt.hour * 3600 + now_dt.minute * 60 + now_dt.second
            view = 2 if ((sec_of_day // period_s) & 1) else 0
        else:
            view = 0

        # ---- Render main zone (y=32..127) ----
        if view == 1:
            title, artist, duration, playing, position, art_url = song
            has_art = bool(covers_enabled and art_url and self.cover_key == art_url and self.cover_img is not None)
            if has_art:
                img.paste(self.cover_img, (0, 32))
            l1, l2 = _wrap_title(small, title, WIDTH - 8)
            ar = _fit_line(small, artist, WIDTH - 8) if artist else ''
            if l1:
                _draw_text(img, 4, 38, small, l1, (255, 255, 255), shadow=has_art)
            if l2:
                _draw_text(img, 4, 60, small, l2, (255, 255, 255), shadow=has_art)
            if ar:
                ar_col = (210, 214, 224) if has_art else (175, 175, 175)
                _draw_text(img, 4, 86, small, ar, ar_col, shadow=has_art)
            # Progress bar
            fill_w = min(120, (120 * position) // duration) if duration else 0
            if has_art:
                bg_bar = self.cover_img.crop((4, 87, 125, 90)).point(lambda v: min(255, v + 42))
                img.paste(bg_bar, (4, 119))
            else:
                draw.rectangle((4, 119, 124, 121), fill=(45, 45, 45))
            if fill_w > 0:
                bar_col = (30, 215, 96) if playing else (130, 130, 130)
                draw.rectangle((4, 119, 4 + fill_w, 121), fill=bar_col)
        elif view == 2:
            cpu_p, gpu_p, ram_p, cpu_t, gpu_t, ram_u, ram_tot = sys_stats or (0, 255, 0, 0, 0, 0, 0)
            def sys_bar(y, pct):
                col = (240, 48, 48) if pct >= 85 else ((240, 190, 40) if pct >= 60 else (40, 220, 140))
                draw.rectangle((4, y, 124, y + 5), fill=(42, 42, 42))
                w = (120 * max(0, min(100, pct))) // 100
                if w > 0:
                    draw.rectangle((4, y, 4 + w, y + 5), fill=col)
            cpu_s = f'CPU {cpu_p}% {cpu_t}C' if cpu_t else f'CPU {cpu_p}%'
            _draw_text(img, 4, 33, small, cpu_s, (130, 225, 255))
            sys_bar(55, cpu_p)
            if gpu_p == 255:
                _draw_text(img, 4, 64, small, 'GPU N/A', (175, 175, 175))
                sys_bar(86, 0)
            else:
                gpu_s = f'GPU {gpu_p}% {gpu_t}C' if gpu_t else f'GPU {gpu_p}%'
                _draw_text(img, 4, 64, small, gpu_s, (120, 255, 150))
                sys_bar(86, gpu_p)
            ram_s = f'RAM {ram_u}/{ram_tot}G' if ram_tot else f'RAM {ram_p}%'
            _draw_text(img, 4, 95, small, ram_s, (190, 150, 255))
            sys_bar(117, ram_p)
        else:
            # Clock + Weather + Status
            if kb_state.get('clock_seconds'):
                t_str = f'{now_dt.hour:02d}:{now_dt.minute:02d}:{now_dt.second:02d}'
            else:
                t_str = f'{now_dt.hour:02d}:{now_dt.minute:02d}'
            tw = _text_width(big, t_str)
            _draw_text(img, max(2, (WIDTH - tw) // 2), 36, big, t_str, (255, 255, 255))

            if wx is None:
                ws = 'Погода...'
                ww = _text_width(small, ws)
                _draw_text(img, (WIDTH - ww) // 2, 73, small, ws, (175, 175, 175))
            else:
                temp, _, _, label = wx
                ts = f'+{temp}' if temp > 0 else str(temp)
                wt = _text_width(small, ts)
                wc = _text_width(small, label) if label else 0
                gap = 4 if wc else 0
                tot = wt + 5 + gap + wc
                x0 = max(2, (WIDTH - tot) // 2)
                wx_col = (194, 223, 235)
                _draw_text(img, x0, 73, small, ts, wx_col)
                dx, dy = x0 + wt + 1, 76
                draw.rectangle((dx, dy, dx + 2, dy + 2), outline=wx_col)
                if wc:
                    _draw_text(img, x0 + wt + 5 + gap, 73, small, label, wx_col)

            caps = ' CAPS' if kb_state.get('caps_lock') else ''
            winl = ' WIN' if kb_state.get('no_gui') else ''
            st = f'USB {batt}%{caps}{winl}'
            sw = _text_width(small, st)
            _draw_text(img, max(2, (WIDTH - sw) // 2), 104, small, st, (175, 175, 175))

        # ---- Weather FX particles ----
        vol_active = self.vol_state is not None and now_m < self.vol_until
        eff, cnt = self._active_fx(kb_state, wx)
        if not vol_active:
            self._step_drops(eff, cnt, view == 2, view == 1, now_m)
        for i, (dx, dy, _, _) in enumerate(self.drops):
            if vol_active and 4 <= dx <= 123 and 78 <= dy <= 125:
                continue
            if eff == 1:
                draw.rectangle((dx, dy, dx, min(127, dy + 2)), fill=(48, 160, 224))
            elif eff == 2:
                sz = 1 if (i % 3 == 0) else 0
                draw.rectangle((dx, dy, min(127, dx + sz), min(127, dy + sz)), fill=(192, 216, 224))

        if vol_active:
            pct, muted = self.vol_state
            bcol = (240, 48, 48) if muted else (48, 210, 240)
            draw.rectangle((4, 80, 123, 125), fill=(18, 18, 18), outline=bcol)
            txt = f'MUTE ({pct}%)' if muted else f'VOL  {pct}%'
            tcol = (255, 80, 80) if muted else (255, 255, 255)
            _draw_text(img, 12, 85, small, txt, tcol)
            draw.rectangle((12, 110, 115, 118), fill=(55, 55, 55))
            vfw = (103 * max(0, min(100, pct))) // 100
            if vfw > 0:
                fcol = (120, 120, 120) if muted else (48, 210, 245)
                draw.rectangle((12, 110, 12 + vfw, 118), fill=fcol)

        return img


class CanvasController:
    """Drives the 0x7D compressed dirty-rect stream with flow control and exact pkt/s USB rate limiting."""

    PKT_PPS = 200          # default 200 pkt/s (~80% USB frames free for 1000 Hz keyboard input)
    FRAME_INTERVAL = 0.05  # up to 20 FPS when animating (0 bytes/sec when idle!)
    STATUS_INTERVAL = 0.35
    KEEPALIVE_INTERVAL = 1.5
    ART_HOLD_MAX = 0.35    # wait up to 350ms for new cover to download before redrawing track

    def __init__(self, limiter=None):
        self.diff = DiffEngine(allow_quant=True)
        self.renderer = Renderer()
        self.supported = None
        self.active = False
        self.display_on = True
        self.epoch = None
        self.kb_state = {'battery': 100, 'home_mode': 0, 'weather_fx': 0, 'weather_fx_count': 12}
        self.queue = []
        self.q_pos = 0
        self.need_reset = True
        self.next_pkt = 0.0
        self.next_frame = 0.0
        self.next_status = 0.0
        self.last_send = 0.0
        self.sent_since_status = 0
        self.media_revert_s = 60
        self._pending_art_url = None
        self._pending_art_until = 0.0
        self.pps = self.PKT_PPS
        self.pkt_gap = 1.0 / self.PKT_PPS
        if limiter is not None:
            self.set_limiter(limiter)

    def set_limiter(self, limiter):
        enabled = bool(limiter.get('enabled', True)) if isinstance(limiter, dict) else True
        pps = self.PKT_PPS
        if isinstance(limiter, dict):
            if 'pps' in limiter:
                try:
                    pps = max(1, min(1000, int(limiter['pps'])))
                except (TypeError, ValueError):
                    pps = self.PKT_PPS
            elif 'delay_ms' in limiter:
                try:
                    d = max(0, int(limiter['delay_ms']))
                    b = max(1, int(limiter.get('burst', 1)))
                    pps = 1000 if d == 0 else max(1, min(1000, round((b * 1000.0) / (b + d))))
                except (TypeError, ValueError):
                    pps = self.PKT_PPS
        self.pps = pps if enabled else 1000
        self.pkt_gap = (1.0 / self.pps) if (enabled and self.pps < 1000) else 0.0

    def disconnect(self):
        self.supported = None
        self.active = False
        self.epoch = None
        self.queue = []
        self.q_pos = 0
        self.need_reset = True
        self.diff.invalidate()

    def force_refresh(self):
        self.queue = []
        self.q_pos = 0
        self.need_reset = True
        self.diff.invalidate()
        self.next_frame = 0.0

    def exit_cleanly(self, port):
        if self.supported and self.active:
            try:
                port.send(bytes((0x7D, FLAG_EXIT)))
            except OSError:
                pass
        self.active = False

    def probe(self, port):
        if self.supported is not None:
            return self.supported
        try:
            r = port.ask(8, 21, 1)
            self.supported = (r[3:7] == b'AK\x01Q' and r[8] >= 2)
        except OSError as exc:
            if 'отклонила' not in str(exc):
                raise
            self.supported = False
        return self.supported

    def poll_status(self, port):
        r = port.ask(8, 21, 6)
        flags = r[3]
        free_bytes = r[4] | (r[5] << 8)
        epoch = r[6]
        kb_bits = r[7]
        batt = r[8]
        cfg_bits = r[9]
        fx_cnt = r[10]
        fx_mode = r[11]

        self.display_on = bool(flags & 2)
        overflow = bool(flags & 4)
        slept = bool(flags & 8)

        if self.epoch is not None and (epoch != self.epoch or overflow or slept):
            self.need_reset = True
            self.diff.invalidate()
            self.queue = []
            self.q_pos = 0
        self.epoch = epoch

        self.kb_state = {
            'mac_mode': bool(kb_bits & 1),
            'wireless_mode': (kb_bits >> 1) & 3,
            'caps_lock': bool(kb_bits & 8),
            'no_gui': bool(kb_bits & 16),
            'battery': batt,
            'home_mode': cfg_bits & 3,
            'weather_fx': (cfg_bits >> 2) & 3,
            'clock_seconds': bool(cfg_bits & 16),
            'force_clock': bool(cfg_bits & 32),
            'preview_active': bool(cfg_bits & 64),
            'preview_mode': fx_mode,
            'preview_count': fx_cnt,
            'weather_fx_count': fx_cnt,
            'media_revert_s': self.media_revert_s,
        }
        self.sent_since_status = 0
        return free_bytes

    def timeout(self):
        if not self.supported:
            return 0.04
        now = time.monotonic()
        if self.q_pos < len(self.queue):
            return max(0.0, min(0.02, self.next_pkt - now))
        return max(0.005, min(0.04, self.next_frame - now))

    def tick(self, port, wx, song, covers_enabled, sys_stats):
        if not self.probe(port):
            return False

        now = time.monotonic()
        # Poll MCU status periodically or after 32 packets (~960 B) for flow control
        if now >= self.next_status or self.sent_since_status >= 32:
            free_bytes = self.poll_status(port)
            self.next_status = now + self.STATUS_INTERVAL
            if free_bytes < 1000:
                # Let MCU drain SPI queue before pushing more
                self.next_pkt = now + 0.012
                return True

        if not self.display_on:
            self.queue = []
            self.q_pos = 0
            return True

        # Send next paced packet(s) from queue according to exact packets/sec deadline
        if self.q_pos < len(self.queue):
            if now >= self.next_pkt:
                max_batch = 8 if self.pkt_gap <= 0.0 else 4
                sent = 0
                while self.q_pos < len(self.queue) and sent < max_batch and (self.pkt_gap <= 0.0 or now >= self.next_pkt):
                    port.send(self.queue[self.q_pos])
                    self.q_pos += 1
                    self.sent_since_status += 1
                    sent += 1
                    if self.pkt_gap > 0.0:
                        t_now = time.monotonic()
                        if t_now - self.next_pkt > self.pkt_gap * 2:
                            self.next_pkt = t_now + self.pkt_gap
                        else:
                            self.next_pkt += self.pkt_gap
                        now = t_now
                self.active = True
                self.last_send = now
                if self.pkt_gap <= 0.0:
                    self.next_pkt = now
                if self.q_pos >= len(self.queue):
                    self.queue = []
                    self.q_pos = 0
            return True

        # Render next frame & compute minimal dirty-rect diff
        if now >= self.next_frame:
            # If track just switched and cover art is still downloading, briefly hold
            # up to ART_HOLD_MAX so we swap cleanly in one frame without a black flash.
            if (covers_enabled and song and song[-1]
                    and self.renderer.cover_key != song[-1]
                    and self.diff.shadow is not None
                    and not (self.renderer.vol_state and now < self.renderer.vol_until)):
                if self._pending_art_url != song[-1]:
                    self._pending_art_url = song[-1]
                    self._pending_art_until = now + self.ART_HOLD_MAX
                if now < self._pending_art_until:
                    if self.active and (now - self.last_send >= self.KEEPALIVE_INTERVAL):
                        port.send(bytes((0x7D, 0)))
                        self.last_send = now
                    self.next_frame = now + 0.025
                    return True
            else:
                self._pending_art_url = None

            img = self.renderer.render(self.kb_state, wx, song, covers_enabled, sys_stats)
            stream = self.diff.diff_image(img)
            if stream:
                self.queue = pack_hid_stream(stream, reset=self.need_reset, eof=True)
                self.q_pos = 0
                self.need_reset = False
                # Send first packet immediately for instant response, then pace by exact pkt/s
                port.send(self.queue[self.q_pos])
                self.q_pos += 1
                self.sent_since_status += 1
                self.active = True
                self.last_send = now
                self.next_pkt = now + self.pkt_gap
                if self.q_pos >= len(self.queue):
                    self.queue = []
                    self.q_pos = 0
            elif self.active and (now - self.last_send >= self.KEEPALIVE_INTERVAL):
                # 0-byte keepalive refreshes MCU 4s watchdog without drawing anything
                port.send(bytes((0x7D, 0)))
                self.last_send = now
            self.next_frame = now + self.FRAME_INTERVAL
        return True
