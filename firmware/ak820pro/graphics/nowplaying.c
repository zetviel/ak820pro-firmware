// Copyright 2026 Fernando Birra
// SPDX-License-Identifier: GPL-2.0-or-later

#include "graphics/nowplaying.h"
#include "media/media.h"

#include <string.h>

static uint8_t utf8_clen(const char *p) {
    uint8_t c = (uint8_t)*p;
    if (c < 0x80) return 1;
    if ((c & 0xE0) == 0xC0 && (p[1] & 0xC0) == 0x80) return 2;
    if ((c & 0xF0) == 0xE0 && (p[1] & 0xC0) == 0x80 && (p[2] & 0xC0) == 0x80) return 3;
    if ((c & 0xF8) == 0xF0 && (p[1] & 0xC0) == 0x80 && (p[2] & 0xC0) == 0x80 && (p[3] & 0xC0) == 0x80) return 4;
    return 1;
}

static bool fits_px(painter_font_handle_t font, const char *s, int16_t max_px) {
    return qp_textwidth(font, s) <= max_px;
}

// Trim s in-place on UTF-8 codepoint boundaries and append "..." so qp_textwidth <= max_px.
static void trim_ellipsis_px(painter_font_handle_t font, char *line, int16_t max_px) {
    char tmp[NP_STR_BUF];
    uint8_t len = (uint8_t)strlen(line);
    while (len > 0) {
        if (len + 4 <= NP_STR_BUF) {
            memcpy(tmp, line, len);
            strcpy(tmp + len, "...");
            if (fits_px(font, tmp, max_px)) {
                strcpy(line, tmp);
                return;
            }
        }
        // Step back one UTF-8 character
        len--;
        while (len > 0 && ((uint8_t)line[len] & 0xC0) == 0x80) len--;
        line[len] = '\0';
    }
    strcpy(line, "...");
}

// Copy as many UTF-8 characters from src (length src_bytes) as fit within max_px.
static void copy_fit_px(painter_font_handle_t font, char *dst, uint8_t dst_cap, const char *src, uint8_t src_bytes, int16_t max_px) {
    uint8_t pos = 0;
    dst[0] = '\0';
    while (pos < src_bytes) {
        uint8_t cl = utf8_clen(src + pos);
        if (pos + cl > src_bytes || pos + cl >= dst_cap) break;
        memcpy(dst + pos, src + pos, cl);
        dst[pos + cl] = '\0';
        if (!fits_px(font, dst, max_px)) {
            dst[pos] = '\0';
            break;
        }
        pos += cl;
    }
}

static void wrap_title(const char *s, painter_font_handle_t font, int16_t max_px, char l1[NP_STR_BUF], char l2[NP_STR_BUF]) {
    char *out[2] = { l1, l2 };
    out[0][0] = out[1][0] = '\0';
    uint8_t li = 0;
    const char *p = s;
    bool overflow = false;

    while (*p) {
        while (*p == ' ') p++;
        if (!*p) break;
        const char *w = p;
        while (*p && *p != ' ') p += utf8_clen(p);
        uint8_t w_bytes = (uint8_t)(p - w);
        uint8_t cur_len = (uint8_t)strlen(out[li]);

        char cand[NP_STR_BUF];
        if (cur_len + (cur_len ? 1 : 0) + w_bytes < NP_STR_BUF) {
            if (cur_len) {
                memcpy(cand, out[li], cur_len);
                cand[cur_len] = ' ';
                memcpy(cand + cur_len + 1, w, w_bytes);
                cand[cur_len + 1 + w_bytes] = '\0';
            } else {
                memcpy(cand, w, w_bytes);
                cand[w_bytes] = '\0';
            }
            if (fits_px(font, cand, max_px)) {
                strcpy(out[li], cand);
                continue;
            }
        }

        if (cur_len == 0) {
            copy_fit_px(font, out[li], NP_STR_BUF, w, w_bytes, max_px);
            overflow = true;
            break;
        } else if (li == 0) {
            li = 1;
            copy_fit_px(font, out[1], NP_STR_BUF, w, w_bytes, max_px);
            if ((uint8_t)strlen(out[1]) < w_bytes) {
                overflow = true;
                break;
            }
        } else {
            overflow = true;
            break;
        }
    }

    while (*p == ' ') p++;
    if (overflow || *p) {
        char *L = out[1][0] ? l2 : l1;
        trim_ellipsis_px(font, L, max_px);
    }
}

static void fit_line(const char *s, painter_font_handle_t font, int16_t max_px, char out[NP_STR_BUF]) {
    uint8_t len = (uint8_t)strlen(s);
    copy_fit_px(font, out, NP_STR_BUF, s, len, max_px);
    if ((uint8_t)strlen(out) < len) {
        trim_ellipsis_px(font, out, max_px);
    }
}

static char     last_l1[NP_STR_BUF], last_l2[NP_STR_BUF], last_art[NP_STR_BUF];
static int8_t   last_playing = -1;
static int8_t   last_has_art = -1;
static uint16_t last_fill = 0xFFFF;

void np_render(np_render_t *r, bool force, uint16_t bar_w, painter_font_handle_t font, int16_t title_max_px, int16_t art_max_px) {
    bool meta = media_take_dirty();
    bool art_dirty = media_take_art_dirty();
    bool has_art = media_has_art();

    if (force || meta || art_dirty || (int8_t)has_art != last_has_art) {
        wrap_title(media_title(), font, title_max_px, r->l1, r->l2);
        fit_line(media_artist(), font, art_max_px, r->art);
    } else {
        strcpy(r->l1, last_l1); strcpy(r->l2, last_l2); strcpy(r->art, last_art);
    }
    r->playing = media_playing();
    r->has_art = has_art;

    uint32_t dur = media_duration_ms(), el = media_elapsed_ms();
    uint16_t fill = dur ? (uint16_t)((uint32_t)bar_w * el / dur) : 0;
    if (fill > bar_w) fill = bar_w;
    r->fill      = fill;
    r->prev_fill = (last_fill == 0xFFFF) ? 0 : last_fill;

    bool play_changed = (int8_t)r->playing != last_playing;
    bool img_changed = force || art_dirty || ((int8_t)has_art != last_has_art);
    uint8_t ch = 0;
    if (img_changed) ch |= NP_CH_IMG;
    if (force || img_changed || strcmp(r->l1,  last_l1))  ch |= NP_CH_L1;
    if (force || img_changed || strcmp(r->l2,  last_l2))  ch |= NP_CH_L2;
    if (force || img_changed || strcmp(r->art, last_art)) ch |= NP_CH_ART;
    if (force || img_changed || play_changed || fill != last_fill) ch |= NP_CH_BAR;
    r->bar_full = force || img_changed || play_changed || last_fill == 0xFFFF || fill < last_fill;
    r->changed  = ch;

    strcpy(last_l1, r->l1); strcpy(last_l2, r->l2); strcpy(last_art, r->art);
    last_playing = r->playing;
    last_has_art = has_art;
    last_fill    = fill;
}

const char *np_cached_l1(void)  { return last_l1; }
const char *np_cached_l2(void)  { return last_l2; }
const char *np_cached_art(void) { return last_art; }
