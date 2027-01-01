// Copyright 2026 Fernando Birra
// SPDX-License-Identifier: GPL-2.0-or-later

#include "media/media.h"

#include "quantum.h"
#include <string.h>

enum {
    MC_CLEAR  = 0x00,  // nothing playing -> revert to the clock
    MC_STATE  = 0x01,  // [playing(1)] [elapsed_ms u32 LE] [duration_ms u32 LE] (also commits pending batch)
    MC_TITLE  = 0x02,  // [offset(1)] [bytes...]
    MC_ARTIST = 0x03,  // [offset(1)] [bytes...]
    MC_ART    = 0x04,  // [offset_lo(1)] [offset_hi(1)] [rgb565_be bytes...]
};

static char     s_title[MEDIA_STR_MAX + 1];
static char     s_artist[MEDIA_STR_MAX + 1];
static char     s_pend_title[MEDIA_STR_MAX + 1];
static char     s_pend_artist[MEDIA_STR_MAX + 1];
static bool     s_has_pend_title;
static bool     s_has_pend_artist;

static uint8_t  s_art[MEDIA_ART_BYTES];
static bool     s_has_art;
static bool     s_art_dirty;
static bool     s_art_writing;
static bool     s_art_ready_commit;
static uint32_t s_tx_start_tick;

static bool     s_active;
static bool     s_playing;
static uint32_t s_elapsed_ms;
static uint32_t s_duration_ms;
static uint32_t s_sync_tick;
static bool     s_dirty;
static uint32_t s_pause_tick;
static uint32_t s_pause_revert_ms = MEDIA_PAUSE_REVERT_MS;

void media_set_pause_revert_s(uint8_t sec) {
    s_pause_revert_ms = (uint32_t)sec * 1000u;
}

uint8_t media_get_pause_revert_s(void) {
    uint32_t s = s_pause_revert_ms / 1000u;
    return s > 255u ? 255u : (uint8_t)s;
}

static void put_chunk(char *buf, uint8_t off, const uint8_t *src, uint8_t n) {
    if (off > MEDIA_STR_MAX) return;
    if (n > (uint8_t)(MEDIA_STR_MAX - off)) n = (uint8_t)(MEDIA_STR_MAX - off);
    if (n) memcpy(buf + off, src, n);
    buf[off + n] = '\0';
}

void media_hid_command(uint8_t *data, uint8_t length) {
    if (length < 3) return;
    switch (data[2]) {
        case MC_CLEAR:
            s_active           = false;
            s_has_art          = false;
            s_art_dirty        = false;
            s_art_writing      = false;
            s_art_ready_commit = false;
            s_has_pend_title   = false;
            s_has_pend_artist  = false;
            s_pause_tick       = 0;
            s_dirty            = true;
            break;
        case MC_STATE:
            if (length < 12) break;
            if (s_has_pend_title) {
                memcpy(s_title, s_pend_title, sizeof(s_title));
                s_has_pend_title = false;
            }
            if (s_has_pend_artist) {
                memcpy(s_artist, s_pend_artist, sizeof(s_artist));
                s_has_pend_artist = false;
            }
            if (s_art_ready_commit) {
                s_has_art          = true;
                s_art_dirty        = true;
                s_art_ready_commit = false;
            }
            s_art_writing = false;

            if (data[3] != 0)            s_pause_tick = 0;
            else if (s_pause_tick == 0)  s_pause_tick = timer_read32();
            s_playing     = data[3] != 0;
            s_elapsed_ms  = (uint32_t)data[4] | ((uint32_t)data[5] << 8) |
                            ((uint32_t)data[6] << 16) | ((uint32_t)data[7] << 24);
            s_duration_ms = (uint32_t)data[8] | ((uint32_t)data[9] << 8) |
                            ((uint32_t)data[10] << 16) | ((uint32_t)data[11] << 24);
            s_sync_tick   = timer_read32();
            s_active      = true;
            s_dirty       = true;
            break;
        case MC_TITLE:
            if (length < 4) break;
            put_chunk(s_pend_title, data[3], &data[4], (uint8_t)(length - 4));
            s_has_pend_title = true;
            s_tx_start_tick  = timer_read32();
            break;
        case MC_ARTIST:
            if (length < 4) break;
            put_chunk(s_pend_artist, data[3], &data[4], (uint8_t)(length - 4));
            s_has_pend_artist = true;
            s_tx_start_tick   = timer_read32();
            break;
        case MC_ART: {
            if (length < 6) break;
            uint16_t off = (uint16_t)data[3] | ((uint16_t)data[4] << 8);
            uint16_t n   = (uint16_t)(length - 5);
            if (off >= MEDIA_ART_BYTES) break;
            if (off == 0) {
                s_art_writing      = true;
                s_art_ready_commit = false;
            }
            s_tx_start_tick = timer_read32();
            if (n > (uint16_t)(MEDIA_ART_BYTES - off)) n = (uint16_t)(MEDIA_ART_BYTES - off);
            memcpy(s_art + off, &data[5], n);
            if ((uint16_t)(off + n) >= MEDIA_ART_BYTES) {
                s_art_writing      = false;
                s_art_ready_commit = true;
            }
            break;
        }
        default:
            break;
    }
}

void media_hid_art_fast(const uint8_t *buf, uint8_t len) {
    if (len < 3) return;
    uint16_t off = (uint16_t)buf[0] | ((uint16_t)buf[1] << 8);
    uint16_t n   = (uint16_t)(len - 2);
    if (off >= MEDIA_ART_BYTES) return;
    if (off == 0) {
        s_art_writing      = true;
        s_art_ready_commit = false;
    }
    s_tx_start_tick = timer_read32();
    if (n > (uint16_t)(MEDIA_ART_BYTES - off)) n = (uint16_t)(MEDIA_ART_BYTES - off);
    memcpy(s_art + off, buf + 2, n);
    if ((uint16_t)(off + n) >= MEDIA_ART_BYTES) {
        s_art_writing      = false;
        s_art_ready_commit = true;
    }
}

bool media_is_updating(void) {
    if (s_art_writing || s_has_pend_title || s_has_pend_artist || s_art_ready_commit) {
        if (timer_elapsed32(s_tx_start_tick) < 1000u) return true;
        // Timeout recovery if host stalled mid-transfer
        s_art_writing = false;
    }
    return false;
}

bool           media_active(void)      { return s_active; }
bool           media_playing(void)     { return s_playing; }
const char    *media_title(void)       { return s_title; }
const char    *media_artist(void)      { return s_artist; }
uint32_t       media_duration_ms(void) { return s_duration_ms; }
bool           media_has_art(void)     { return s_has_art; }
const uint8_t *media_art_data(void)    { return s_art; }

bool media_show(void) {
    if (!s_active) return false;
    if (s_pause_revert_ms > 0 && !s_playing && s_pause_tick &&
        timer_elapsed32(s_pause_tick) >= s_pause_revert_ms) {
        return false;
    }
    return true;
}

uint32_t media_elapsed_ms(void) {
    if (!s_playing) return s_elapsed_ms;
    uint32_t e = s_elapsed_ms + timer_elapsed32(s_sync_tick);
    if (s_duration_ms && e > s_duration_ms) e = s_duration_ms;
    return e;
}

bool media_take_dirty(void) {
    bool d = s_dirty;
    s_dirty = false;
    return d;
}

bool media_is_dirty_peek(void) {
    return s_dirty || s_art_dirty;
}

bool media_take_art_dirty(void) {
    bool d = s_art_dirty;
    s_art_dirty = false;
    return d;
}
