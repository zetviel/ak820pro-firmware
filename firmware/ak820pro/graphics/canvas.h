// SPDX-License-Identifier: GPL-2.0-or-later
// Streaming dirty-rect compressed canvas decoder for SN32F299 + GC9107 (128x128).
// Receives packed drawing opcodes via 0x7D Raw HID bypass (zero VIA echo),
// buffers them in a 4 KiB ring queue, and time-slices SPI blits in small bursts
// so key scanning and RGB PWM never experience jitter.

#define CANVAS_Q_CAP        4096u
#define CANVAS_Q_MASK       (CANVAS_Q_CAP - 1u)
#define CANVAS_TIMEOUT_MS   4000u
#define CANVAS_SLICE_MAX_PX 128u
#define CANVAS_SOLID_MAX_PX 256u

enum {
    CANVAS_OP_SOLID = 0x01,
    CANVAS_OP_PAL2  = 0x02,
    CANVAS_OP_PAL4  = 0x03,
    CANVAS_OP_PAL16 = 0x04,
    CANVAS_OP_RLE16 = 0x05,
    CANVAS_OP_RAW16 = 0x06,
};

enum {
    CDEC_IDLE = 0,
    CDEC_HDR,
    CDEC_PAL_CNT,
    CDEC_PAL_HDR,
    CDEC_SOLID_COLOR,
    CDEC_SOLID_FILL,
    CDEC_PAL2_DATA,
    CDEC_PAL4_DATA,
    CDEC_PAL16_DATA,
    CDEC_RLE_CTRL,
    CDEC_RLE_REP_COL,
    CDEC_RLE_REP_EMIT,
    CDEC_RLE_LIT_EMIT,
    CDEC_RAW_EMIT,
};

static uint8_t  s_canvas_q[CANVAS_Q_CAP];
static uint16_t s_canvas_head = 0;
static uint16_t s_canvas_count = 0;

static bool     s_canvas_active = false;
static bool     s_canvas_need_restore = false;
static bool     s_canvas_overflow = false;
static bool     s_canvas_slept_flag = false;
static uint8_t  s_canvas_epoch = 1;
static uint32_t s_canvas_last_tick = 0;

static struct {
    uint8_t  state;
    uint8_t  op;
    uint8_t  x, y, w, h;
    uint16_t px_rem;
    uint8_t  pal[32];     // up to 16 RGB565_BE entries
    uint8_t  pal_need;
    uint8_t  pal_got;
    uint8_t  rle_cnt;
} s_cdec;

static inline uint8_t canvas_q_pop(void) {
    uint8_t b = s_canvas_q[s_canvas_head];
    s_canvas_head = (uint16_t)((s_canvas_head + 1u) & CANVAS_Q_MASK);
    s_canvas_count--;
    return b;
}

static void canvas_q_pop_bytes(uint8_t *dst, uint16_t n) {
    uint16_t first = (uint16_t)(CANVAS_Q_CAP - s_canvas_head);
    if (first > n) first = n;
    memcpy(dst, &s_canvas_q[s_canvas_head], first);
    if (n > first) {
        memcpy(dst + first, &s_canvas_q[0], (size_t)(n - first));
    }
    s_canvas_head = (uint16_t)((s_canvas_head + n) & CANVAS_Q_MASK);
    s_canvas_count = (uint16_t)(s_canvas_count - n);
}

static void canvas_reset_decoder(void) {
    s_canvas_head = 0;
    s_canvas_count = 0;
    s_cdec.state = CDEC_IDLE;
}

static void canvas_abort(void) {
    canvas_reset_decoder();
    s_canvas_overflow = true;
    s_canvas_epoch++;
}

static inline void canvas_open_viewport(void) {
    qp_viewport(qp_display,
                s_cdec.x, s_cdec.y,
                (uint16_t)(s_cdec.x + s_cdec.w - 1u),
                (uint16_t)(s_cdec.y + s_cdec.h - 1u));
}

bool ak_canvas_is_active(void) {
    return s_canvas_active;
}

void ak_canvas_notify_sleep(bool entering) {
    if (entering) {
        canvas_reset_decoder();
        s_canvas_slept_flag = true;
        s_canvas_epoch++;
    } else if (s_canvas_active) {
        s_canvas_slept_flag = true;
        s_canvas_epoch++;
        s_canvas_last_tick = timer_read32();
    }
}

void ak_canvas_hid_packet(const uint8_t *data, uint8_t length) {
    if (length < 2) return;
    uint8_t hdr = data[1];
    uint8_t len = hdr & 0x1Fu;
    bool    reset     = (hdr & 0x40u) != 0;
    bool    exit_mode = (hdr & 0x80u) != 0;

    if (len > (uint8_t)(length - 2u)) len = (uint8_t)(length - 2u);

    if (exit_mode) {
        canvas_reset_decoder();
        if (s_canvas_active) {
            s_canvas_active = false;
            s_canvas_need_restore = true;
            s_canvas_epoch++;
        }
        return;
    }

    if (connection_mode != CONN_MODE_WIRED) return;

    s_canvas_last_tick = timer_read32();

    if (reset) {
        canvas_reset_decoder();
        s_canvas_overflow = false;
        s_canvas_slept_flag = false;
        s_canvas_active = true;
        s_canvas_need_restore = false;
        s_np_bg_y = -1;
        s_np_pend_ch = 0;
        s_vol_osd_active = false;
        s_vol_osd_frame_drawn = false;
    } else if (!s_canvas_active) {
        if (len == 0) return;
        canvas_reset_decoder();
        s_canvas_overflow = false;
        s_canvas_active = true;
        s_canvas_need_restore = false;
        s_np_bg_y = -1;
        s_np_pend_ch = 0;
        s_vol_osd_active = false;
        s_vol_osd_frame_drawn = false;
    }

    if (len == 0) return;
    if (s_canvas_overflow) return; // wait for host RESET_STREAM resync

    if ((uint16_t)len > (uint16_t)(CANVAS_Q_CAP - s_canvas_count)) {
        canvas_abort();
        return;
    }

    uint16_t tail = (uint16_t)((s_canvas_head + s_canvas_count) & CANVAS_Q_MASK);
    uint16_t first = (uint16_t)(CANVAS_Q_CAP - tail);
    if (first > len) first = len;
    memcpy(&s_canvas_q[tail], data + 2, first);
    if (len > first) {
        memcpy(&s_canvas_q[0], data + 2 + first, (size_t)(len - first));
    }
    s_canvas_count = (uint16_t)(s_canvas_count + len);
}

// Fill Studio 0x15 / cmd 6 status packet for flow control and state sync.
void ak_canvas_status(uint8_t *d, uint8_t wireless_mode_arg, uint8_t home_mode_arg,
                      uint8_t weather_fx_arg, uint8_t weather_fx_count_arg,
                      bool caps_lock, bool no_gui) {
    uint8_t flags = 0;
    if (s_canvas_active)                     flags |= (1u << 0);
    if (display_powered && !display_paused)  flags |= (1u << 1);
    if (s_canvas_overflow)                   flags |= (1u << 2);
    if (s_canvas_slept_flag)                 flags |= (1u << 3);

    uint16_t free_bytes = (uint16_t)(CANVAS_Q_CAP - s_canvas_count);
    d[3]  = flags;
    d[4]  = (uint8_t)(free_bytes & 0xFFu);
    d[5]  = (uint8_t)(free_bytes >> 8);
    d[6]  = s_canvas_epoch;

    uint8_t kb_bits = (mac_mode ? 1u : 0u) |
                      ((wireless_mode_arg & 0x03u) << 1) |
                      (caps_lock ? (1u << 3) : 0u) |
                      (no_gui ? (1u << 4) : 0u);
    d[7]  = kb_bits;
    d[8]  = ch582_get_battery();
    d[9]  = (uint8_t)((home_mode_arg & 0x03u) |
                      ((weather_fx_arg & 0x03u) << 2) |
                      (s_clock_seconds ? (1u << 4) : 0u) |
                      (s_force_clock ? (1u << 5) : 0u) |
                      (preview_active() ? (1u << 6) : 0u));
    d[10] = preview_active() ? preview_count : weather_fx_count_arg;
    d[11] = preview_active() ? preview_mode : weather_fx_arg;
}

// Execute up to one bounded SPI slice (<= 128 pixels total, ~0.15 ms) from canvas_q.
static uint16_t canvas_process_one(uint16_t budget_px) {
    if (budget_px == 0u) return 0u;

    // Advance header parsing states (pure RAM, very fast) up to a pixel-emitting state.
    for (uint8_t guard = 0; guard < 4; guard++) {
        switch (s_cdec.state) {
            case CDEC_IDLE:
                if (s_canvas_count < 1u) return 0u;
                s_cdec.op = canvas_q_pop();
                if (s_cdec.op < CANVAS_OP_SOLID || s_cdec.op > CANVAS_OP_RAW16) {
                    canvas_abort();
                    return 0u;
                }
                s_cdec.state = CDEC_HDR;
                break;

            case CDEC_HDR: {
                if (s_canvas_count < 4u) return 0u;
                uint8_t x = canvas_q_pop();
                uint8_t y = canvas_q_pop();
                uint8_t wm1 = canvas_q_pop();
                uint8_t hm1 = canvas_q_pop();
                uint16_t w = (uint16_t)wm1 + 1u;
                uint16_t h = (uint16_t)hm1 + 1u;
                if (x >= PANEL_WIDTH || y >= PANEL_HEIGHT ||
                    (uint16_t)x + w > PANEL_WIDTH || (uint16_t)y + h > PANEL_HEIGHT) {
                    canvas_abort();
                    return 0u;
                }
                s_cdec.x = x;
                s_cdec.y = y;
                s_cdec.w = (uint8_t)w;
                s_cdec.h = (uint8_t)h;
                s_cdec.px_rem = (uint16_t)(w * h);

                if (s_cdec.op == CANVAS_OP_SOLID) {
                    s_cdec.state = CDEC_SOLID_COLOR;
                } else if (s_cdec.op == CANVAS_OP_PAL2) {
                    s_cdec.pal_need = 4u;
                    s_cdec.pal_got = 0u;
                    s_cdec.state = CDEC_PAL_HDR;
                } else if (s_cdec.op == CANVAS_OP_PAL4) {
                    s_cdec.pal_need = 8u;
                    s_cdec.pal_got = 0u;
                    s_cdec.state = CDEC_PAL_HDR;
                } else if (s_cdec.op == CANVAS_OP_PAL16) {
                    s_cdec.state = CDEC_PAL_CNT;
                } else if (s_cdec.op == CANVAS_OP_RLE16) {
                    canvas_open_viewport();
                    s_cdec.state = CDEC_RLE_CTRL;
                } else { // CANVAS_OP_RAW16
                    canvas_open_viewport();
                    s_cdec.state = CDEC_RAW_EMIT;
                }
                break;
            }

            case CDEC_PAL_CNT: {
                if (s_canvas_count < 1u) return 0u;
                uint8_t cnt_m1 = canvas_q_pop();
                if (cnt_m1 > 15u) {
                    canvas_abort();
                    return 0u;
                }
                s_cdec.pal_need = (uint8_t)((cnt_m1 + 1u) * 2u);
                s_cdec.pal_got = 0u;
                s_cdec.state = CDEC_PAL_HDR;
                break;
            }

            case CDEC_PAL_HDR: {
                uint8_t rem = (uint8_t)(s_cdec.pal_need - s_cdec.pal_got);
                if (s_canvas_count == 0u) return 0u;
                uint16_t take = s_canvas_count < rem ? s_canvas_count : rem;
                canvas_q_pop_bytes(&s_cdec.pal[s_cdec.pal_got], take);
                s_cdec.pal_got = (uint8_t)(s_cdec.pal_got + take);
                if (s_cdec.pal_got < s_cdec.pal_need) return 0u;
                canvas_open_viewport();
                if (s_cdec.op == CANVAS_OP_PAL2)      s_cdec.state = CDEC_PAL2_DATA;
                else if (s_cdec.op == CANVAS_OP_PAL4) s_cdec.state = CDEC_PAL4_DATA;
                else                                  s_cdec.state = CDEC_PAL16_DATA;
                break;
            }

            case CDEC_SOLID_COLOR:
                if (s_canvas_count < 2u) return 0u;
                s_cdec.pal[0] = canvas_q_pop();
                s_cdec.pal[1] = canvas_q_pop();
                canvas_open_viewport();
                s_cdec.state = CDEC_SOLID_FILL;
                break;

            default:
                guard = 4; // ready to emit pixels below
                break;
        }
    }

    switch (s_cdec.state) {
        case CDEC_SOLID_FILL: {
            uint16_t lim = budget_px < CANVAS_SOLID_MAX_PX ? CANVAS_SOLID_MAX_PX : budget_px;
            uint16_t n = s_cdec.px_rem > lim ? lim : s_cdec.px_rem;
            uint8_t hi = s_cdec.pal[0], lo = s_cdec.pal[1];
            uint16_t fill_n = n > PANEL_WIDTH ? PANEL_WIDTH : n;
            for (uint16_t i = 0; i < fill_n; i++) {
                s_line_be[i * 2u]      = hi;
                s_line_be[i * 2u + 1u] = lo;
            }
            uint16_t rem = n;
            while (rem > 0u) {
                uint16_t chunk = rem > PANEL_WIDTH ? PANEL_WIDTH : rem;
                qp_pixdata(qp_display, s_line_be, chunk);
                rem = (uint16_t)(rem - chunk);
            }
            s_cdec.px_rem = (uint16_t)(s_cdec.px_rem - n);
            if (s_cdec.px_rem == 0u) s_cdec.state = CDEC_IDLE;
            return n;
        }

        case CDEC_PAL2_DATA: {
            if (s_canvas_count == 0u) return 0u;
            uint16_t lim_px = budget_px > PANEL_WIDTH ? PANEL_WIDTH : budget_px;
            uint16_t lim_bytes = (uint16_t)(lim_px >> 3);
            if (lim_bytes == 0u) lim_bytes = 1u;
            uint16_t max_bytes = s_canvas_count > lim_bytes ? lim_bytes : s_canvas_count;
            uint16_t n = (uint16_t)(max_bytes * 8u);
            if (n > s_cdec.px_rem) n = s_cdec.px_rem;
            uint16_t use_bytes = (uint16_t)((n + 7u) >> 3);
            uint16_t out = 0;
            for (uint16_t bi = 0; bi < use_bytes; bi++) {
                uint8_t bits = canvas_q_pop();
                uint8_t take = (uint8_t)((n - out) > 8u ? 8u : (n - out));
                for (uint8_t k = 0; k < take; k++) {
                    uint8_t idx = (uint8_t)((bits >> k) & 1u) * 2u;
                    s_line_be[out * 2u]      = s_cdec.pal[idx];
                    s_line_be[out * 2u + 1u] = s_cdec.pal[idx + 1u];
                    out++;
                }
            }
            qp_pixdata(qp_display, s_line_be, n);
            s_cdec.px_rem = (uint16_t)(s_cdec.px_rem - n);
            if (s_cdec.px_rem == 0u) s_cdec.state = CDEC_IDLE;
            return n;
        }

        case CDEC_PAL4_DATA: {
            if (s_canvas_count == 0u) return 0u;
            uint16_t lim_px = budget_px > PANEL_WIDTH ? PANEL_WIDTH : budget_px;
            uint16_t lim_bytes = (uint16_t)(lim_px >> 2);
            if (lim_bytes == 0u) lim_bytes = 1u;
            uint16_t max_bytes = s_canvas_count > lim_bytes ? lim_bytes : s_canvas_count;
            uint16_t n = (uint16_t)(max_bytes * 4u);
            if (n > s_cdec.px_rem) n = s_cdec.px_rem;
            uint16_t use_bytes = (uint16_t)((n + 3u) >> 2);
            uint16_t out = 0;
            for (uint16_t bi = 0; bi < use_bytes; bi++) {
                uint8_t bits = canvas_q_pop();
                uint8_t take = (uint8_t)((n - out) > 4u ? 4u : (n - out));
                for (uint8_t k = 0; k < take; k++) {
                    uint8_t idx = (uint8_t)((bits >> (k * 2u)) & 3u) * 2u;
                    s_line_be[out * 2u]      = s_cdec.pal[idx];
                    s_line_be[out * 2u + 1u] = s_cdec.pal[idx + 1u];
                    out++;
                }
            }
            qp_pixdata(qp_display, s_line_be, n);
            s_cdec.px_rem = (uint16_t)(s_cdec.px_rem - n);
            if (s_cdec.px_rem == 0u) s_cdec.state = CDEC_IDLE;
            return n;
        }

        case CDEC_PAL16_DATA: {
            if (s_canvas_count == 0u) return 0u;
            uint16_t lim_px = budget_px > PANEL_WIDTH ? PANEL_WIDTH : budget_px;
            uint16_t lim_bytes = (uint16_t)(lim_px >> 1);
            if (lim_bytes == 0u) lim_bytes = 1u;
            uint16_t max_bytes = s_canvas_count > lim_bytes ? lim_bytes : s_canvas_count;
            uint16_t n = (uint16_t)(max_bytes * 2u);
            if (n > s_cdec.px_rem) n = s_cdec.px_rem;
            uint16_t use_bytes = (uint16_t)((n + 1u) >> 1);
            uint16_t out = 0;
            for (uint16_t bi = 0; bi < use_bytes; bi++) {
                uint8_t b = canvas_q_pop();
                uint8_t i0 = (uint8_t)((b & 0x0Fu) * 2u);
                s_line_be[out * 2u]      = s_cdec.pal[i0];
                s_line_be[out * 2u + 1u] = s_cdec.pal[i0 + 1u];
                out++;
                if (out < n) {
                    uint8_t i1 = (uint8_t)(((b >> 4) & 0x0Fu) * 2u);
                    s_line_be[out * 2u]      = s_cdec.pal[i1];
                    s_line_be[out * 2u + 1u] = s_cdec.pal[i1 + 1u];
                    out++;
                }
            }
            qp_pixdata(qp_display, s_line_be, n);
            s_cdec.px_rem = (uint16_t)(s_cdec.px_rem - n);
            if (s_cdec.px_rem == 0u) s_cdec.state = CDEC_IDLE;
            return n;
        }

        case CDEC_RLE_CTRL:
        case CDEC_RLE_REP_COL:
        case CDEC_RLE_REP_EMIT:
        case CDEC_RLE_LIT_EMIT: {
            uint16_t lim_px = budget_px > PANEL_WIDTH ? PANEL_WIDTH : budget_px;
            uint16_t out = 0;
            while (out < lim_px && s_cdec.px_rem > 0u) {
                if (s_cdec.state == CDEC_RLE_CTRL) {
                    if (s_canvas_count < 1u) break;
                    uint8_t ctrl = canvas_q_pop();
                    if (ctrl < 128u) {
                        s_cdec.rle_cnt = (uint8_t)(ctrl + 1u);
                        s_cdec.state = CDEC_RLE_REP_COL;
                    } else {
                        s_cdec.rle_cnt = (uint8_t)(ctrl - 127u);
                        s_cdec.state = CDEC_RLE_LIT_EMIT;
                    }
                    if ((uint16_t)s_cdec.rle_cnt > s_cdec.px_rem) {
                        canvas_abort();
                        return out;
                    }
                } else if (s_cdec.state == CDEC_RLE_REP_COL) {
                    if (s_canvas_count < 2u) break;
                    s_cdec.pal[0] = canvas_q_pop();
                    s_cdec.pal[1] = canvas_q_pop();
                    s_cdec.state = CDEC_RLE_REP_EMIT;
                } else if (s_cdec.state == CDEC_RLE_REP_EMIT) {
                    uint16_t room = (uint16_t)(lim_px - out);
                    uint16_t n = s_cdec.rle_cnt;
                    if (n > room) n = room;
                    if (n > s_cdec.px_rem) n = s_cdec.px_rem;
                    uint8_t hi = s_cdec.pal[0], lo = s_cdec.pal[1];
                    for (uint16_t i = 0; i < n; i++) {
                        s_line_be[(out + i) * 2u]      = hi;
                        s_line_be[(out + i) * 2u + 1u] = lo;
                    }
                    out = (uint16_t)(out + n);
                    s_cdec.rle_cnt = (uint8_t)(s_cdec.rle_cnt - n);
                    s_cdec.px_rem  = (uint16_t)(s_cdec.px_rem - n);
                    if (s_cdec.px_rem == 0u)      s_cdec.state = CDEC_IDLE;
                    else if (s_cdec.rle_cnt == 0u) s_cdec.state = CDEC_RLE_CTRL;
                } else { // CDEC_RLE_LIT_EMIT
                    uint16_t avail_px = (uint16_t)(s_canvas_count >> 1);
                    if (avail_px == 0u) break;
                    uint16_t room = (uint16_t)(lim_px - out);
                    uint16_t n = s_cdec.rle_cnt;
                    if (n > avail_px) n = avail_px;
                    if (n > room) n = room;
                    if (n > s_cdec.px_rem) n = s_cdec.px_rem;
                    canvas_q_pop_bytes(&s_line_be[out * 2u], (uint16_t)(n * 2u));
                    out = (uint16_t)(out + n);
                    s_cdec.rle_cnt = (uint8_t)(s_cdec.rle_cnt - n);
                    s_cdec.px_rem  = (uint16_t)(s_cdec.px_rem - n);
                    if (s_cdec.px_rem == 0u)      s_cdec.state = CDEC_IDLE;
                    else if (s_cdec.rle_cnt == 0u) s_cdec.state = CDEC_RLE_CTRL;
                }
            }
            if (out > 0u) {
                qp_pixdata(qp_display, s_line_be, out);
            }
            return out;
        }

        case CDEC_RAW_EMIT: {
            uint16_t avail_px = (uint16_t)(s_canvas_count >> 1);
            if (avail_px == 0u) return 0u;
            uint16_t lim_px = budget_px > PANEL_WIDTH ? PANEL_WIDTH : budget_px;
            uint16_t n = avail_px;
            if (n > lim_px) n = lim_px;
            if (n > s_cdec.px_rem) n = s_cdec.px_rem;
            canvas_q_pop_bytes(s_line_be, (uint16_t)(n * 2u));
            qp_pixdata(qp_display, s_line_be, n);
            s_cdec.px_rem = (uint16_t)(s_cdec.px_rem - n);
            if (s_cdec.px_rem == 0u) s_cdec.state = CDEC_IDLE;
            return n;
        }

        default:
            return 0u;
    }
}

static bool canvas_process_step(void) {
    if (!s_canvas_active || display_paused || !display_powered) return false;
    uint16_t slice_max = (last_input_activity_elapsed() < 25u) ? 64u : CANVAS_SLICE_MAX_PX;
    uint16_t total = 0;
    for (uint8_t rects = 0; rects < 4u && total < slice_max; rects++) {
        uint16_t done = canvas_process_one((uint16_t)(slice_max - total));
        if (done == 0u) break;
        total = (uint16_t)(total + done);
    }
    return total > 0u;
}
