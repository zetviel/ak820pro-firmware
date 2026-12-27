// Copyright 2026 Fernando Birra
// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

#include <stdint.h>
#include <stdbool.h>

#define MEDIA_CHANNEL   0x12
#define MEDIA_STR_MAX   80        // max UTF-8 title/artist bytes (~40 Cyrillic chars)
#define MEDIA_ART_W     64        // 64x48 RGB565 background art (upscaled smoothly to 128x96)
#define MEDIA_ART_H     48
#define MEDIA_ART_BYTES (MEDIA_ART_W * MEDIA_ART_H * 2)

#ifndef MEDIA_PAUSE_REVERT_MS
#    define MEDIA_PAUSE_REVERT_MS (60u * 1000u)
#endif

void media_hid_command(uint8_t *data, uint8_t length);
void media_hid_art_fast(const uint8_t *buf, uint8_t len);

void           media_set_pause_revert_s(uint8_t sec);
uint8_t        media_get_pause_revert_s(void);

bool           media_active(void);
bool           media_show(void);
bool           media_is_updating(void);
bool           media_is_dirty_peek(void);
bool           media_playing(void);
const char    *media_title(void);
const char    *media_artist(void);
uint32_t       media_elapsed_ms(void);
uint32_t       media_duration_ms(void);
bool           media_take_dirty(void);
bool           media_has_art(void);
const uint8_t *media_art_data(void);
bool           media_take_art_dirty(void);
