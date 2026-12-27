// Copyright 2026 Fernando Birra
// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

#include <stdint.h>
#include <stdbool.h>
#include <qp.h>

#define NP_CHARS    16
#define NP_STR_BUF  64   // UTF-8 byte buffer per rendered line
#define NP_LINE_H   18   // Inter-SemiBold 15px cell height

enum {
    NP_CH_L1   = 1u << 0,
    NP_CH_L2   = 1u << 1,
    NP_CH_ART  = 1u << 2,
    NP_CH_BAR  = 1u << 3,
    NP_CH_IMG  = 1u << 4,
};

typedef struct {
    char     l1[NP_STR_BUF];
    char     l2[NP_STR_BUF];
    char     art[NP_STR_BUF];
    bool     playing;
    bool     has_art;
    uint16_t fill;
    uint16_t prev_fill;
    bool     bar_full;
    uint8_t  changed;
} np_render_t;

void np_render(np_render_t *r, bool force, uint16_t bar_w, painter_font_handle_t font, int16_t title_max_px, int16_t art_max_px);
const char *np_cached_l1(void);
const char *np_cached_l2(void);
const char *np_cached_art(void);
