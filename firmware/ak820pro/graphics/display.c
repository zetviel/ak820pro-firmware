// Copyright 2026 Fernando Birra
// SPDX-License-Identifier: GPL-2.0-or-later

#include "graphics/display.h"
#include "qp_comms.h"
#include "quantum.h"
#include "utf8.h"

#include "rtc/rtc.h"
#include "media/media.h"
#include "graphics/nowplaying.h"

#include "res/sonixqmk.qgf.h"
#include "res/Iosevka-Regular-30.qff.h"
#include "res/Iosevka-Medium-20.qff.h"

#include "res/apple_icon_24x24.qgf.h"
#include "res/fedora_icon_24x24.qgf.h"
#include "res/cable_icon_24x24.qgf.h"
#include "res/bluetooth_icon_24x24.qgf.h"
#include "res/2_4_g_icon_24x24.qgf.h"

#define PANEL_DC        D14
#define PANEL_CS        B8
#define PANEL_RST       A17
#define PANEL_BKL       A16

#define PANEL_WIDTH     128
#define PANEL_HEIGHT    128

#define LCD_OFFSET_X 1
#define LCD_OFFSET_Y 2

#define CLOCK_Y     36
#define WEATHER_Y   73
#define STATUS_Y    104
#define GAUGE_Y     26
#define GAUGE_H     3
#define GX0         4
#define GX1         124
#define ZONE_Y0     32
#define NP_TITLE_X  4
#define NP_TITLE_Y1 38
#define NP_TITLE_Y2 60
#define NP_ARTIST_Y 86
#define NP_BAR_Y    119
#define NP_BAR_H    3

#define NP_BLACK 0, 0, 0
#define NP_TRACK 0, 0, 45
#define NP_BATT  85, 215, 230
#define NP_GREY  0, 0, 175
#define NP_WX    140, 45, 235

static painter_device_t qp_display;
static painter_font_handle_t qp_font;
static painter_font_handle_t qp_status_font;
static painter_image_handle_t qp_splash_image;

static painter_image_handle_t qp_mac_logo;
static painter_image_handle_t qp_fedora_logo;
static painter_image_handle_t qp_usb_logo;
static painter_image_handle_t qp_bt_logo;
static painter_image_handle_t qp_2_4g_logo;

static bool display_powered = true;
static bool splash_cleared = false;
static bool mac_mode = false;
static bool display_paused = false;
static bool s_clock_seconds = false;
static bool s_force_clock = false;

enum {
    CONN_MODE_WIRED = 0,
    CONN_MODE_BLUETOOTH,
    CONN_MODE_2_4G
};
static uint8_t connection_mode = CONN_MODE_WIRED;

// Weather state & animation
static bool    s_weather_valid = false;
static int8_t  s_weather_temp  = 0;
static uint8_t s_weather_cond  = 0; // 0=clear/cloudy, 1=fog, 2=rain/storm, 3=snow
static char    s_weather_text[25] = {0};
static uint8_t s_weather_fx_mode  = 0; // 0=Auto, 1=Off, 2=Always Rain, 3=Always Snow
static uint8_t s_weather_fx_count = 12; // 1..30 particles
static bool    s_weather_dirty = true;

// Text metadata so rain/snow particles pass over text without flickering or erasing glyphs
static int16_t s_clk_x0 = 20, s_clk_x1 = 108;
static int16_t s_wx_x0  = 64, s_wx_x1  = 64;
static char    s_clk_str[12]    = {0};
static char    s_wx_temp_str[8] = {0};
static int16_t s_wx_deg_x       = -1;
static int16_t s_wx_cond_x0     = 0;

extern bool    ch582_is_connected(void);
extern bool    ch582_is_24g(void);
extern bool    ch582_is_usb(void);
extern uint8_t ch582_get_slot(void);
extern uint8_t ch582_get_battery(void);
extern uint8_t ch582_get_host_leds(void);
extern uint8_t ch582_peek_sniff(uint8_t *out, uint8_t max_len, uint8_t *out_len);

#include "mirror.h"

bool display_get_power(void) { return display_powered; }

void display_set_power(bool on) {
    display_powered = on;
    gpio_write_pin(PANEL_BKL, on);
}

void display_toggle_power(void) {
    display_set_power(!display_powered);
}

bool display_get_mac_mode(void) { return mac_mode; }

uint32_t display_redraw_dashboard(uint32_t trigger_time, void *cb_arg);
static bool s_slept = false;

static bool ak_canvas_is_active_fwd(void);
static void ak_canvas_notify_sleep_fwd(bool entering);

void display_enter_sleep(void) {
    if (s_slept) return;
    s_slept = true;
    display_paused = true;
    ak_canvas_notify_sleep_fwd(true);
    qp_power(qp_display, false);
    display_set_power(false);
}

void display_exit_sleep(void) {
    if (!s_slept) return;
    s_slept = false;
    qp_power(qp_display, true);
    display_set_power(true);
    display_paused = false;
    if (ak_canvas_is_active_fwd()) {
        ak_canvas_notify_sleep_fwd(false);
        return;
    }
    display_redraw_dashboard(0, NULL);
}

static bool display_backlight_init(void) {
    gpio_set_pin_output(PANEL_BKL);
    gpio_write_pin(PANEL_BKL, display_powered);
    return true;
}

static bool clock_force_repaint = true;
static char last_clock_status[32] = {0};

static void draw_status(bool force);
static bool nowplaying_view(void);
static bool draw_nowplaying(bool force);

void display_set_clock_seconds(bool show) {
    if (s_clock_seconds == show) return;
    s_clock_seconds = show;
    clock_force_repaint = true;
    if (splash_cleared && !display_paused && !nowplaying_view() && !ak_canvas_is_active_fwd()) {
        display_redraw_dashboard(0, NULL);
    }
}

bool display_get_clock_seconds(void) { return s_clock_seconds; }

void display_set_weather(bool valid, int8_t temp_c, uint8_t cond_type, const char *cond_str) {
    s_weather_valid = valid;
    s_weather_temp  = temp_c;
    s_weather_cond  = cond_type;
    if (cond_str) {
        strncpy(s_weather_text, cond_str, sizeof(s_weather_text) - 1);
        s_weather_text[sizeof(s_weather_text) - 1] = '\0';
    } else {
        s_weather_text[0] = '\0';
    }
    s_weather_dirty = true;
}

static uint8_t preview_mode, preview_count;
static uint32_t preview_start;
static bool preview_active(void) {
    return preview_count && timer_elapsed32(preview_start) < 10000u;
}
void ak_preview_fx(uint8_t mode, uint8_t count) {
    preview_mode = mode;
    preview_count = count;
    preview_start = timer_read32();
}
void display_set_weather_fx(uint8_t fx_mode) {
    preview_count = 0;
    if (fx_mode > 3) fx_mode = 0;
    s_weather_fx_mode = fx_mode;
}

uint8_t display_get_weather_fx(void) { return s_weather_fx_mode; }

void display_set_weather_fx_count(uint8_t count) {
    if (count < 1) count = 1;
    if (count > 30) count = 30;
    s_weather_fx_count = count;
}

uint8_t display_get_weather_fx_count(void) { return s_weather_fx_count; }

static void draw_date(bool force) {
    rtc_time_t shown;
    if (!rtc_get_time(&shown)) return;
    static uint8_t drawn_day = 0xFF, drawn_month = 0xFF;
    if (!force && shown.day == drawn_day && shown.month == drawn_month) return;
    drawn_day = shown.day; drawn_month = shown.month;
    char date_str[8];
    snprintf(date_str, sizeof(date_str), "%02u/%02u", (unsigned)shown.day, (unsigned)shown.month);
    int16_t w = qp_textwidth(qp_status_font, date_str);
    qp_rect(qp_display, PANEL_WIDTH - 48, 0, PANEL_WIDTH - 1, 22, NP_BLACK, true);
    qp_drawtext(qp_display, PANEL_WIDTH - 1 - w, 2, qp_status_font, date_str);
}

static void draw_clock_time(void) {
    rtc_time_t shown;
    bool valid = rtc_get_time(&shown);
    if (!valid) memset(&shown, 0, sizeof(shown));
    if (clock_force_repaint) memset(s_clk_str, 0, sizeof(s_clk_str));
    char time_str[12];
    if (s_clock_seconds) {
        snprintf(time_str, sizeof(time_str), "%02u:%02u:%02u",
                 (unsigned)shown.hours, (unsigned)shown.minutes, (unsigned)shown.seconds);
    } else {
        snprintf(time_str, sizeof(time_str), "%02u:%02u",
                 (unsigned)shown.hours, (unsigned)shown.minutes);
    }
    if (strcmp(time_str, s_clk_str) != 0) {
        int16_t total_w = qp_textwidth(qp_font, time_str);
        int16_t x0      = (PANEL_WIDTH - total_w) / 2;
        if (x0 < 2) x0 = 2;
        s_clk_x0 = x0;
        s_clk_x1 = x0 + total_w;
        qp_rect(qp_display, 0, CLOCK_Y, PANEL_WIDTH - 1, CLOCK_Y + 31, NP_BLACK, true);
        qp_drawtext(qp_display, x0, CLOCK_Y, qp_font, time_str);
        strcpy(s_clk_str, time_str);
    }
    clock_force_repaint = false;
}

static bool draw_weather_line(bool force) {
    if (!force && !s_weather_dirty) return false;
    s_weather_dirty = false;

    qp_rect(qp_display, 0, WEATHER_Y, PANEL_WIDTH - 1, WEATHER_Y + 19, NP_BLACK, true);
    if (!s_weather_valid) {
        const char *wait_str = "Погода...";
        int16_t tw = qp_textwidth(qp_status_font, wait_str);
        int16_t x0 = (PANEL_WIDTH - tw) / 2;
        s_wx_x0 = x0;
        s_wx_x1 = x0 + tw;
        s_wx_temp_str[0] = '\0';
        s_wx_deg_x = -1;
        qp_drawtext_recolor(qp_display, x0, WEATHER_Y, qp_status_font, wait_str, NP_GREY, NP_BLACK);
        return true;
    }

    char temp_str[8];
    if (s_weather_temp > 0) snprintf(temp_str, sizeof(temp_str), "+%d", (int)s_weather_temp);
    else snprintf(temp_str, sizeof(temp_str), "%d", (int)s_weather_temp);
    strcpy(s_wx_temp_str, temp_str);

    int16_t w_temp = qp_textwidth(qp_status_font, temp_str);
    int16_t deg_w  = 5;
    int16_t w_cond = s_weather_text[0] ? qp_textwidth(qp_status_font, s_weather_text) : 0;
    int16_t gap    = (w_cond > 0) ? 4 : 0;
    int16_t total  = w_temp + deg_w + gap + w_cond;
    int16_t x0     = (PANEL_WIDTH - total) / 2;
    if (x0 < 2) x0 = 2;

    s_wx_x0 = x0;
    s_wx_x1 = x0 + total;

    qp_drawtext_recolor(qp_display, x0, WEATHER_Y, qp_status_font, temp_str, NP_WX, NP_BLACK);

    // Draw crisp 3x3 hollow degree ring in superscript
    int16_t dx = x0 + w_temp + 1;
    int16_t dy = WEATHER_Y + 3;
    s_wx_deg_x = dx;
    s_wx_cond_x0 = x0 + w_temp + deg_w + gap;
    qp_rect(qp_display, dx,     dy,     dx + 2, dy,     NP_WX, true);
    qp_rect(qp_display, dx,     dy + 2, dx + 2, dy + 2, NP_WX, true);
    qp_rect(qp_display, dx,     dy + 1, dx,     dy + 1, NP_WX, true);
    qp_rect(qp_display, dx + 2, dy + 1, dx + 2, dy + 1, NP_WX, true);

    if (w_cond > 0) {
        qp_drawtext_recolor(qp_display, s_wx_cond_x0, WEATHER_Y, qp_status_font, s_weather_text, NP_WX, NP_BLACK);
    }
    return true;
}

static uint8_t active_weather_fx(void) {
    uint8_t mode = preview_active() ? preview_mode : s_weather_fx_mode;
    if (mode == 1) return 0; // Off
    if (mode == 2) return 1; // Always Rain
    if (mode == 3) return 2; // Always Snow
    if (!s_weather_valid) return 0;
    if (s_weather_cond == 2) return 1; // Rain
    if (s_weather_cond == 3) return 2; // Snow
    return 0;
}

static bool nowplaying_view(void);
static void sample_art_rgb(int16_t x, int16_t y, uint8_t *r, uint8_t *g, uint8_t *b);
static inline void pack_rgb565_be(uint8_t *dst, uint8_t r, uint8_t g, uint8_t b);

static int8_t current_view_mode(void);
static bool wx_monitor;
static bool wx_pixel_blocked(int16_t x, int16_t y) {
    if (wx_monitor) return x < 0 || x >= 128 || y < ZONE_Y0 || y >= 126 || (x >= GX0 && x <= GX1);
    if (nowplaying_view()) {
        if (y < ZONE_Y0 || y >= PANEL_HEIGHT - 1 || x < 1 || x >= PANEL_WIDTH - 1) return true;
        if (y >= NP_BAR_Y - 1 && y <= NP_BAR_Y + NP_BAR_H && x >= GX0 - 1 && x <= GX1 + 1) return true;
        return false;
    }
    if (y < ZONE_Y0 || y >= STATUS_Y - 2 || x < 1 || x >= PANEL_WIDTH - 1) return true;
    return false;
}

static void wx_draw_safe_rect(int16_t x0, int16_t y0, int16_t x1, int16_t y1, uint8_t h, uint8_t s, uint8_t v) {
    for (int16_t y = y0; y <= y1; y++) {
        for (int16_t x = x0; x <= x1; x++) {
            if (!wx_pixel_blocked(x, y)) {
                (qp_rect)(qp_display, x, y, x, y, h, s, v, true);
            }
        }
    }
}

#define MAX_WX_DROPS 30
typedef struct {
    int8_t x, y, vy, vx;
} wx_drop_t;

static wx_drop_t s_drops[MAX_WX_DROPS];
static bool      s_drops_init  = false;
static uint8_t   s_last_eff    = 0;
static uint8_t   s_last_count  = 12;
static uint8_t   s_drop_cursor = 0;
static uint32_t  s_rng_state   = 0x13579BDFu;

static uint8_t wx_rand(void) {
    s_rng_state = s_rng_state * 1664525u + 1013904223u;
    return (uint8_t)(s_rng_state >> 24);
}

static uint8_t qff_sample_alpha_at(const uint8_t *f, const char *str, int16_t line_x, int16_t line_y, int16_t px, int16_t py, uint8_t *out_mask);

static void wx_compute_restore_be(int16_t x, int16_t y, bool is_np, bool has_art, uint8_t dst_be[2]) {
    if (wx_monitor) { dst_be[0] = dst_be[1] = 0; return; }
    uint8_t br = 0, bg = 0, bb = 0;
    uint8_t fg_r = 255, fg_g = 255, fg_b = 255;
    uint8_t a = 0, mask = 1;

    if (is_np) {
        if (has_art) sample_art_rgb(x, y, &br, &bg, &bb);
        if (x >= NP_TITLE_X && x < PANEL_WIDTH - NP_TITLE_X) {
            if (y >= NP_TITLE_Y1 && y < NP_TITLE_Y1 + 20) {
                const char *l1 = np_cached_l1();
                if (l1[0]) a = qff_sample_alpha_at(font_Iosevka_Medium_20, l1, NP_TITLE_X, NP_TITLE_Y1, x, y, &mask);
            } else if (y >= NP_TITLE_Y2 && y < NP_TITLE_Y2 + 20) {
                const char *l2 = np_cached_l2();
                if (l2[0]) a = qff_sample_alpha_at(font_Iosevka_Medium_20, l2, NP_TITLE_X, NP_TITLE_Y2, x, y, &mask);
            } else if (y >= NP_ARTIST_Y && y < NP_ARTIST_Y + 20) {
                const char *ar = np_cached_art();
                if (ar[0]) {
                    if (has_art) { fg_r = 200; fg_g = 204; fg_b = 214; }
                    else         { fg_r = 175; fg_g = 175; fg_b = 175; }
                    a = qff_sample_alpha_at(font_Iosevka_Medium_20, ar, NP_TITLE_X, NP_ARTIST_Y, x, y, &mask);
                }
            }
        }
        if (a == 0 && !has_art) {
            dst_be[0] = 0; dst_be[1] = 0;
            return;
        }
    } else {
        if (y >= CLOCK_Y && y < CLOCK_Y + font_Iosevka_Regular_30[17] && x >= s_clk_x0 && x <= s_clk_x1 && s_clk_str[0]) {
            a = qff_sample_alpha_at(font_Iosevka_Regular_30, s_clk_str, s_clk_x0, CLOCK_Y, x, y, &mask);
        } else if (y >= WEATHER_Y && y < WEATHER_Y + font_Iosevka_Medium_20[17] && x >= s_wx_x0 && x <= s_wx_x1) {
            if (!s_weather_valid) {
                fg_r = 175; fg_g = 175; fg_b = 175;
                a = qff_sample_alpha_at(font_Iosevka_Medium_20, "Погода...", s_wx_x0, WEATHER_Y, x, y, &mask);
            } else {
                fg_r = 194; fg_g = 223; fg_b = 235;
                if (s_wx_temp_str[0] && (s_wx_deg_x < 0 || x < s_wx_deg_x)) {
                    a = qff_sample_alpha_at(font_Iosevka_Medium_20, s_wx_temp_str, s_wx_x0, WEATHER_Y, x, y, &mask);
                } else if (s_wx_deg_x >= 0 && x >= s_wx_deg_x && x <= s_wx_deg_x + 2 && y >= WEATHER_Y + 3 && y <= WEATHER_Y + 5) {
                    if (!(x == s_wx_deg_x + 1 && y == WEATHER_Y + 4)) {
                        a = 1; mask = 1;
                    }
                } else if (s_weather_text[0] && x >= s_wx_cond_x0) {
                    a = qff_sample_alpha_at(font_Iosevka_Medium_20, s_weather_text, s_wx_cond_x0, WEATHER_Y, x, y, &mask);
                }
            }
        }
        if (a == 0) {
            dst_be[0] = 0; dst_be[1] = 0;
            return;
        }
    }

    uint8_t or_c = (uint8_t)(br + (((int16_t)fg_r - (int16_t)br) * a + (mask >> 1)) / mask);
    uint8_t og_c = (uint8_t)(bg + (((int16_t)fg_g - (int16_t)bg) * a + (mask >> 1)) / mask);
    uint8_t ob_c = (uint8_t)(bb + (((int16_t)fg_b - (int16_t)bb) * a + (mask >> 1)) / mask);
    pack_rgb565_be(dst_be, or_c, og_c, ob_c);
}

static bool wx_rect_all_clear(int16_t x0, int16_t y0, int16_t x1, int16_t y1) {
    for (int16_t y = y0; y <= y1; y++) {
        for (int16_t x = x0; x <= x1; x++) {
            if (wx_pixel_blocked(x, y)) return false;
        }
    }
    return true;
}

static void wx_erase_drop(uint8_t i, uint8_t eff, bool is_np, bool has_art) {
    int16_t h = (eff == 1) ? 2 : ((i % 3 == 0) ? 1 : 0);
    int16_t w = (eff == 2 && (i % 3 == 0)) ? 1 : 0;
    int16_t x0 = s_drops[i].x, y0 = s_drops[i].y;
    int16_t x1 = x0 + w, y1 = y0 + h;

    if (wx_rect_all_clear(x0, y0, x1, y1)) {
        uint8_t px_buf[8];
        uint8_t n = 0;
        for (int16_t y = y0; y <= y1; y++) {
            for (int16_t x = x0; x <= x1; x++) {
                wx_compute_restore_be(x, y, is_np, has_art, &px_buf[n * 2]);
                n++;
            }
        }
        qp_viewport(qp_display, x0, y0, x1, y1);
        qp_pixdata(qp_display, px_buf, n);
        return;
    }

    uint8_t px[2];
    for (int16_t y = y0; y <= y1; y++) {
        for (int16_t x = x0; x <= x1; x++) {
            if (!wx_pixel_blocked(x, y)) {
                wx_compute_restore_be(x, y, is_np, has_art, px);
                qp_viewport(qp_display, x, y, x, y);
                qp_pixdata(qp_display, px, 1);
            }
        }
    }
}

static void wx_draw_drop(uint8_t i, uint8_t eff) {
    static const uint8_t rain_be[6] = { 0x35, 0x1C, 0x35, 0x1C, 0x35, 0x1C };
    static const uint8_t snow_be[8] = { 0xC6, 0xDC, 0xC6, 0xDC, 0xC6, 0xDC, 0xC6, 0xDC };
    int16_t x0 = s_drops[i].x, y0 = s_drops[i].y;
    if (eff == 1) {
        if (wx_rect_all_clear(x0, y0, x0, y0 + 2)) {
            qp_viewport(qp_display, x0, y0, x0, y0 + 2);
            qp_pixdata(qp_display, rain_be, 3);
        } else {
            wx_draw_safe_rect(x0, y0, x0, y0 + 2, 145, 195, 225);
        }
    } else {
        uint8_t sz = (i % 3 == 0) ? 1 : 0;
        if (wx_rect_all_clear(x0, y0, x0 + sz, y0 + sz)) {
            qp_viewport(qp_display, x0, y0, x0 + sz, y0 + sz);
            qp_pixdata(qp_display, snow_be, sz ? 4 : 1);
        } else {
            wx_draw_safe_rect(x0, y0, x0 + sz, y0 + sz, 140, 30, 225);
        }
    }
}

static bool draw_weather_fx_step(bool reset_all) {
    uint8_t eff = active_weather_fx();
    uint8_t cnt = preview_active() ? preview_count : s_weather_fx_count;
    if (cnt < 1) cnt = 1;
    if (cnt > MAX_WX_DROPS) cnt = MAX_WX_DROPS;

    wx_monitor = current_view_mode() == 2;
    bool is_np = nowplaying_view();
    bool has_art = is_np && media_has_art();
    int16_t max_y = (is_np || wx_monitor) ? (PANEL_HEIGHT - 1) : STATUS_Y;

    static uint32_t s_last_fx_ms = 0;

    if (!s_drops_init || reset_all) {
        for (uint8_t i = 0; i < MAX_WX_DROPS; i++) {
            s_drops[i].x  = (int8_t)(3 + (wx_rand() % 121));
            if (wx_monitor) s_drops[i].x = (i & 1) ? 125 : 1;
            s_drops[i].y  = (int8_t)(ZONE_Y0 + (wx_rand() % (max_y - ZONE_Y0 - 6)));
            s_drops[i].vy = (eff == 1) ? (int8_t)(3 + (i % 3)) : (int8_t)(1 + (i % 2));
            s_drops[i].vx = (eff == 1) ? -1 : (int8_t)((i & 1) ? 1 : -1);
        }
        s_drops_init  = true;
        s_last_count  = cnt;
        s_drop_cursor = 0;
        s_last_fx_ms  = timer_read32();
        if (reset_all) {
            s_last_eff = eff;
            if (eff == 0) return false;
            for (uint8_t i = 0; i < cnt; i++) {
                wx_draw_drop(i, eff);
            }
            return true;
        }
    }

    if (eff != s_last_eff) {
        if (s_last_eff) {
            for (uint8_t i = 0; i < s_last_count; i++) wx_erase_drop(i, s_last_eff, is_np, has_art);
        }
        s_last_eff = eff;
        s_last_count = cnt;
        s_drop_cursor = 0;
        if (eff == 0) return true;
        for (uint8_t i = 0; i < MAX_WX_DROPS; i++) {
            s_drops[i].vy = (eff == 1) ? (int8_t)(3 + (i % 3)) : (int8_t)(1 + (i % 2));
            s_drops[i].vx = (eff == 1) ? -1 : (int8_t)((i & 1) ? 1 : -1);
        }
    } else if (cnt < s_last_count && eff != 0) {
        for (uint8_t i = cnt; i < s_last_count; i++) {
            wx_erase_drop(i, eff, is_np, has_art);
        }
        if (s_drop_cursor >= cnt) s_drop_cursor = 0;
    }
    s_last_eff = eff;
    s_last_count = cnt;
    if (eff == 0) return false;

    // Time-sliced round-robin: advance 1-2 drops per slice (~3-6 ms) so each tick takes <0.25 ms SPI!
    uint16_t period_ms = (eff == 1) ? 48 : 76;
    uint8_t  batch     = (cnt > 16) ? 2 : 1;
    uint16_t slice_ms  = (uint16_t)((period_ms * batch) / cnt);
    if (slice_ms < 2) slice_ms = 2;
    if (timer_elapsed32(s_last_fx_ms) < slice_ms) return false;
    s_last_fx_ms = timer_read32();

    for (uint8_t b = 0; b < batch; b++) {
        if (s_drop_cursor >= cnt) s_drop_cursor = 0;
        uint8_t i = s_drop_cursor++;

        wx_erase_drop(i, eff, is_np, has_art);

        s_drops[i].y += s_drops[i].vy;
        if (eff == 1) {
            s_drops[i].x += s_drops[i].vx;
        } else if ((wx_rand() & 3u) == 0u) {
            s_drops[i].x += (int8_t)((wx_rand() & 1u) ? 1 : -1);
        }

        if (s_drops[i].x < 3) s_drops[i].x = 123;
        if (s_drops[i].x > 123) s_drops[i].x = 3;
        if (s_drops[i].y >= max_y - 4) {
            s_drops[i].y = ZONE_Y0;
            s_drops[i].x = (int8_t)(3 + (wx_rand() % 121));
        }

        if (wx_monitor) s_drops[i].x = (i & 1) ? 125 : 1;
        wx_draw_drop(i, eff);
    }
    return true;
}

static bool draw_clock_status(bool force) {
    char buf[32];
    const char *mode_s = "USB";
    char bt_buf[4] = "BT";
    if (connection_mode == CONN_MODE_2_4G) {
        mode_s = ch582_is_connected() ? "2.4G" : "2.4G..";
    } else if (connection_mode == CONN_MODE_BLUETOOTH) {
        uint8_t slot = ch582_get_slot();
        if (slot >= 1 && slot <= 3) {
            bt_buf[2] = (char)('0' + slot);
            bt_buf[3] = '\0';
        }
        mode_s = bt_buf;
    }

    uint8_t bat = ch582_get_battery();
    bool caps = (connection_mode == CONN_MODE_WIRED)
                    ? host_keyboard_led_state().caps_lock
                    : ((ch582_get_host_leds() & 0x02) != 0);
    bool winl = keymap_config.no_gui;

    if (bat <= 100) {
        snprintf(buf, sizeof(buf), "%s %u%%%s%s", mode_s, (unsigned)bat,
                 caps ? " CAPS" : "", winl ? " WIN" : "");
    } else {
        snprintf(buf, sizeof(buf), "%s%s%s", mode_s,
                 caps ? " CAPS" : "", winl ? " WIN" : "");
    }

    if (!force && strcmp(buf, last_clock_status) == 0) return false;
    strcpy(last_clock_status, buf);

    qp_rect(qp_display, 0, STATUS_Y, PANEL_WIDTH - 1, STATUS_Y + 20, NP_BLACK, true);
    int16_t tw = qp_textwidth(qp_status_font, buf);
    int16_t x0 = (PANEL_WIDTH - tw) / 2;
    if (x0 < 2) x0 = 2;
    qp_drawtext_recolor(qp_display, x0, STATUS_Y, qp_status_font, buf, NP_GREY, NP_BLACK);
    return true;
}

// ---------- Smooth background art (64x48 -> 128x96 bilinear) + alpha-blended text ----------

static inline void read_art_rgb(int16_t ax, int16_t ay, uint8_t *r, uint8_t *g, uint8_t *b) {
    const uint8_t *art = media_art_data();
    uint32_t idx = ((uint32_t)ay * MEDIA_ART_W + (uint32_t)ax) * 2u;
    uint16_t c = ((uint16_t)art[idx] << 8) | art[idx + 1];
    *r = (uint8_t)((c >> 8) & 0xF8);
    *g = (uint8_t)((c >> 3) & 0xFC);
    *b = (uint8_t)((c << 3) & 0xF8);
}

static void sample_art_rgb(int16_t sx, int16_t sy, uint8_t *r, uint8_t *g, uint8_t *b) {
    if (!media_has_art() || sy < ZONE_Y0 || sy >= PANEL_HEIGHT || sx < 0 || sx >= PANEL_WIDTH) {
        *r = 0; *g = 0; *b = 0;
        return;
    }
    int16_t dy = sy - ZONE_Y0;
    int16_t ax = sx >> 1;
    int16_t ay = dy >> 1;
    if (ax >= MEDIA_ART_W) ax = MEDIA_ART_W - 1;
    if (ay >= MEDIA_ART_H) ay = MEDIA_ART_H - 1;

    bool hx = (sx & 1) != 0 && (ax + 1 < MEDIA_ART_W);
    bool hy = (dy & 1) != 0 && (ay + 1 < MEDIA_ART_H);

    uint8_t r00, g00, b00;
    read_art_rgb(ax, ay, &r00, &g00, &b00);
    if (!hx && !hy) { *r = r00; *g = g00; *b = b00; return; }

    if (hx && !hy) {
        uint8_t r01, g01, b01;
        read_art_rgb(ax + 1, ay, &r01, &g01, &b01);
        *r = (uint8_t)(((uint16_t)r00 + r01) >> 1);
        *g = (uint8_t)(((uint16_t)g00 + g01) >> 1);
        *b = (uint8_t)(((uint16_t)b00 + b01) >> 1);
        return;
    }
    if (!hx && hy) {
        uint8_t r10, g10, b10;
        read_art_rgb(ax, ay + 1, &r10, &g10, &b10);
        *r = (uint8_t)(((uint16_t)r00 + r10) >> 1);
        *g = (uint8_t)(((uint16_t)g00 + g10) >> 1);
        *b = (uint8_t)(((uint16_t)b00 + b10) >> 1);
        return;
    }
    uint8_t r01, g01, b01, r10, g10, b10, r11, g11, b11;
    read_art_rgb(ax + 1, ay,     &r01, &g01, &b01);
    read_art_rgb(ax,     ay + 1, &r10, &g10, &b10);
    read_art_rgb(ax + 1, ay + 1, &r11, &g11, &b11);
    *r = (uint8_t)(((uint16_t)r00 + r01 + r10 + r11) >> 2);
    *g = (uint8_t)(((uint16_t)g00 + g01 + g10 + g11) >> 2);
    *b = (uint8_t)(((uint16_t)b00 + b01 + b10 + b11) >> 2);
}

static inline void pack_rgb565_be(uint8_t *dst, uint8_t r, uint8_t g, uint8_t b) {
    uint16_t c = ((uint16_t)(r & 0xF8) << 8) | ((uint16_t)(g & 0xFC) << 3) | (uint16_t)(b >> 3);
    dst[0] = (uint8_t)(c >> 8);
    dst[1] = (uint8_t)(c & 0xFF);
}

static uint8_t s_line_be[PANEL_WIDTH * 2];

static inline uint16_t avg565(uint16_t a, uint16_t b) {
    return (uint16_t)((a & b) + (((a ^ b) & 0xF7DEu) >> 1));
}

static void draw_bg_band(int16_t y0, int16_t y1) {
    if (!media_has_art()) {
        qp_rect(qp_display, 0, y0, PANEL_WIDTH - 1, y1, NP_BLACK, true);
        return;
    }
    MIRROR(4,y0,y1);
    const uint8_t *art = media_art_data();
    qp_viewport(qp_display, 0, y0, PANEL_WIDTH - 1, y1);
    for (int16_t y = y0; y <= y1; y++) {
        int16_t dy = y - ZONE_Y0;
        if (dy < 0 || y >= PANEL_HEIGHT) {
            memset(s_line_be, 0, sizeof(s_line_be));
            qp_pixdata(qp_display, s_line_be, PANEL_WIDTH);
            continue;
        }
        int16_t ay = dy >> 1;
        if (ay >= MEDIA_ART_H) ay = MEDIA_ART_H - 1;
        bool hy = (dy & 1) != 0 && (ay + 1 < MEDIA_ART_H);
        const uint8_t *row0 = art + ((uint32_t)ay * MEDIA_ART_W) * 2u;
        const uint8_t *row1 = hy ? (row0 + MEDIA_ART_W * 2u) : row0;

        for (int16_t ax = 0; ax < MEDIA_ART_W; ax++) {
            uint16_t c00 = ((uint16_t)row0[ax * 2] << 8) | row0[ax * 2 + 1];
            uint16_t c_even = hy ? avg565(c00, ((uint16_t)row1[ax * 2] << 8) | row1[ax * 2 + 1]) : c00;
            uint16_t c_odd = c_even;
            if (ax + 1 < MEDIA_ART_W) {
                uint16_t c01 = ((uint16_t)row0[(ax + 1) * 2] << 8) | row0[(ax + 1) * 2 + 1];
                if (hy) {
                    uint16_t c11 = ((uint16_t)row1[(ax + 1) * 2] << 8) | row1[(ax + 1) * 2 + 1];
                    c_odd = avg565(avg565(c00, c01), avg565(((uint16_t)row1[ax * 2] << 8) | row1[ax * 2 + 1], c11));
                } else {
                    c_odd = avg565(c00, c01);
                }
            }
            int16_t ox0 = (ax * 2) * 2;
            s_line_be[ox0]     = (uint8_t)(c_even >> 8);
            s_line_be[ox0 + 1] = (uint8_t)(c_even & 0xFF);
            s_line_be[ox0 + 2] = (uint8_t)(c_odd >> 8);
            s_line_be[ox0 + 3] = (uint8_t)(c_odd & 0xFF);
        }
        qp_pixdata(qp_display, s_line_be, PANEL_WIDTH);
    }
}

static void draw_np_bar_full(uint16_t fill, bool playing, bool has_art) {
    uint8_t fr = playing ? 30 : 120;
    uint8_t fg = playing ? 215 : 120;
    uint8_t fb = playing ? 96 : 120;

    if (!has_art) {
        uint8_t ph = playing ? 85 : 0;
        uint8_t ps = playing ? 215 : 0;
        uint8_t pv = playing ? 230 : 120;
        qp_rect(qp_display, GX0, NP_BAR_Y, GX1, NP_BAR_Y + NP_BAR_H - 1, NP_TRACK, true);
        if (fill) qp_rect(qp_display, GX0, NP_BAR_Y, GX0 + fill, NP_BAR_Y + NP_BAR_H - 1, ph, ps, pv, true);
        return;
    }

    MIRROR(5,fill,playing);
    int16_t bar_w = GX1 - GX0 + 1;
    for (int16_t y = NP_BAR_Y; y < NP_BAR_Y + NP_BAR_H; y++) {
        for (int16_t i = 0; i < bar_w; i++) {
            int16_t x = GX0 + i;
            if ((uint16_t)i <= fill && fill > 0) {
                pack_rgb565_be(&s_line_be[i * 2], fr, fg, fb);
            } else {
                uint8_t br, bg, bb;
                sample_art_rgb(x, y, &br, &bg, &bb);
                uint16_t tr = (uint16_t)br + 36; if (tr > 255) tr = 255;
                uint16_t tg = (uint16_t)bg + 36; if (tg > 255) tg = 255;
                uint16_t tb = (uint16_t)bb + 36; if (tb > 255) tb = 255;
                pack_rgb565_be(&s_line_be[i * 2], (uint8_t)tr, (uint8_t)tg, (uint8_t)tb);
            }
        }
        qp_viewport(qp_display, GX0, y, GX1, y);
        qp_pixdata(qp_display, s_line_be, (uint32_t)bar_w);
    }
}

static bool qff_lookup_glyph_f(const uint8_t *f, uint32_t cp, uint8_t *out_w, uint8_t *out_h, const uint8_t **out_data) {
    uint8_t  line_h    = f[17];
    bool     has_ascii = f[18] != 0;
    uint16_t num_uni   = (uint16_t)f[19] | ((uint16_t)f[20] << 8);
    uint32_t ascii_off = 25u;
    uint32_t uni_off   = ascii_off + (has_ascii ? (5u + 95u * 3u) : 0u);
    uint32_t data_base = uni_off + (num_uni ? (5u + (uint32_t)num_uni * 6u) : 0u) + 5u;

    uint32_t val = 0;
    bool found = false;
    if (has_ascii && cp >= 0x20 && cp <= 0x7E) {
        const uint8_t *p = f + ascii_off + 5u + (cp - 0x20u) * 3u;
        val = (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16);
        found = true;
    } else if (num_uni > 0) {
        const uint8_t *u = f + uni_off + 5u;
        for (uint16_t i = 0; i < num_uni; i++, u += 6) {
            uint32_t ucp = (uint32_t)u[0] | ((uint32_t)u[1] << 8) | ((uint32_t)u[2] << 16);
            if (ucp == cp) {
                val = (uint32_t)u[3] | ((uint32_t)u[4] << 8) | ((uint32_t)u[5] << 16);
                found = true;
                break;
            }
        }
    }
    if (!found) return false;
    *out_w = (uint8_t)(val & 0x3Fu);
    *out_h = line_h;
    *out_data = f + data_base + (val >> 6);
    return true;
}

static bool qff_lookup_glyph(uint32_t cp, uint8_t *out_w, uint8_t *out_h, const uint8_t **out_data) {
    return qff_lookup_glyph_f(font_Iosevka_Medium_20, cp, out_w, out_h, out_data);
}

static uint8_t qff_sample_alpha_at(const uint8_t *f, const char *str, int16_t line_x, int16_t line_y, int16_t px, int16_t py, uint8_t *out_mask) {
    uint8_t fmt = f[21];
    uint8_t bpp = (fmt == 0) ? 1u : (fmt == 1) ? 2u : 4u;
    uint8_t mask = (uint8_t)((1u << bpp) - 1u);
    uint8_t px_per_byte = (uint8_t)(8u / bpp);
    *out_mask = mask;

    if (!str || !*str || py < line_y || py >= line_y + (int16_t)f[17] || px < line_x) return 0;

    int16_t xpos = line_x;
    const char *s = str;
    while (*s) {
        int32_t cp = 0;
        s = decode_utf8(s, &cp);
        if (cp < 0) break;

        uint8_t gw = 0, gh = 0;
        const uint8_t *src = NULL;
        if (!qff_lookup_glyph_f(f, (uint32_t)cp, &gw, &gh, &src) || gw == 0 || gh == 0) continue;
        if (px >= xpos + gw) {
            xpos += gw;
            continue;
        }
        if (px < xpos) return 0;

        uint8_t target_gx = (uint8_t)(px - xpos);
        uint8_t target_gy = (uint8_t)(py - line_y);
        if (target_gy >= gh) return 0;

        uint8_t rle_remain = 0, rle_cur = 0;
        bool rle_rep = false;
        uint8_t cur_byte = 0;
        uint8_t px_idx = px_per_byte;

        for (uint8_t gy = 0; gy <= target_gy; gy++) {
            for (uint8_t gx = 0; gx < gw; gx++) {
                if (px_idx >= px_per_byte) {
                    while (rle_remain == 0) {
                        uint8_t m = *src++;
                        if (m >= 128) { rle_rep = false; rle_remain = m - 127; }
                        else          { rle_rep = true;  rle_remain = m; }
                        rle_cur = *src++;
                    }
                    cur_byte = rle_cur;
                    rle_remain--;
                    if (rle_remain > 0 && !rle_rep) rle_cur = *src++;
                    px_idx = 0;
                }
                uint8_t a = cur_byte & mask;
                cur_byte >>= bpp;
                px_idx++;
                if (gy == target_gy && gx == target_gx) return a;
            }
        }
        return 0;
    }
    return 0;
}

static uint8_t s_glyph_be[32 * 20 * 2];

static void draw_text_over_art(int16_t x, int16_t y, const char *str, uint8_t fg_r, uint8_t fg_g, uint8_t fg_b) {
    mirror_text(x,y,2,str,fg_r,fg_g,fg_b,0);
    uint8_t fmt = font_Iosevka_Medium_20[21];
    uint8_t bpp = (fmt == 0) ? 1u : (fmt == 1) ? 2u : 4u;
    uint8_t mask = (uint8_t)((1u << bpp) - 1u);
    uint8_t px_per_byte = (uint8_t)(8u / bpp);

    int16_t xpos = x;
    const char *s = str;
    while (*s) {
        int32_t cp = 0;
        s = decode_utf8(s, &cp);
        if (cp < 0) break;

        uint8_t gw = 0, gh = 0;
        const uint8_t *src = NULL;
        if (!qff_lookup_glyph((uint32_t)cp, &gw, &gh, &src) || gw == 0 || gh == 0) continue;
        if (xpos >= PANEL_WIDTH) break;

        uint8_t draw_w = gw;
        if (xpos + draw_w > PANEL_WIDTH) draw_w = (uint8_t)(PANEL_WIDTH - xpos);
        if (draw_w > 32) draw_w = 32;
        if (gh > 20) gh = 20;

        uint8_t rle_remain = 0, rle_cur = 0;
        bool rle_rep = false;
        uint8_t cur_byte = 0;
        uint8_t px_idx = px_per_byte;

        for (uint8_t gy = 0; gy < gh; gy++) {
            for (uint8_t gx = 0; gx < gw; gx++) {
                if (px_idx >= px_per_byte) {
                    while (rle_remain == 0) {
                        uint8_t m = *src++;
                        if (m >= 128) { rle_rep = false; rle_remain = m - 127; }
                        else          { rle_rep = true;  rle_remain = m; }
                        rle_cur = *src++;
                    }
                    cur_byte = rle_cur;
                    rle_remain--;
                    if (rle_remain > 0 && !rle_rep) rle_cur = *src++;
                    px_idx = 0;
                }
                uint8_t a = cur_byte & mask;
                cur_byte >>= bpp;
                px_idx++;

                if (gx < draw_w) {
                    uint8_t br, bg, bb;
                    sample_art_rgb(xpos + gx, y + gy, &br, &bg, &bb);
                    uint8_t or_c = (uint8_t)(br + (((int16_t)fg_r - (int16_t)br) * a + (mask >> 1)) / mask);
                    uint8_t og_c = (uint8_t)(bg + (((int16_t)fg_g - (int16_t)bg) * a + (mask >> 1)) / mask);
                    uint8_t ob_c = (uint8_t)(bb + (((int16_t)fg_b - (int16_t)bb) * a + (mask >> 1)) / mask);
                    pack_rgb565_be(&s_glyph_be[((uint16_t)gy * draw_w + gx) * 2u], or_c, og_c, ob_c);
                }
            }
        }
        qp_viewport(qp_display, xpos, y, xpos + draw_w - 1, y + gh - 1);
        qp_pixdata(qp_display, s_glyph_be, (uint32_t)draw_w * gh);
        xpos += gw;
    }
}

// ---- PC Monitor & Volume OSD state (ultra-low RAM) ----
static uint8_t  s_home_mode = 2; // 0=Clock, 1=PC Monitor, 2=Auto 5m, 3=Auto 10m
static bool     s_sys_valid = false;
static uint32_t s_sys_last_tick = 0;
static uint8_t  s_sys_cpu = 0, s_sys_gpu = 255, s_sys_ram = 0;
static uint8_t  s_sys_cpu_t = 0, s_sys_gpu_t = 0;
static uint8_t  s_sys_ram_u = 0, s_sys_ram_tot = 0;
static bool     s_sys_dirty = false;

static bool     s_vol_osd_active = false;
static bool     s_vol_osd_dirty = false;
static bool     s_vol_osd_frame_drawn = false;
static uint8_t  s_vol_pct = 0;
static bool     s_vol_muted = false;
static uint32_t s_vol_osd_tick = 0;

void display_set_home_mode(uint8_t mode) {
    if (mode > 3) mode = 0;
    s_home_mode = mode;
}

uint8_t display_get_home_mode(void) {
    return s_home_mode;
}

void display_set_sys_stats(uint8_t cpu_pct, uint8_t gpu_pct, uint8_t ram_pct, uint8_t cpu_temp, uint8_t gpu_temp, uint8_t ram_used_gb, uint8_t ram_total_gb) {
    if (cpu_pct > 100) cpu_pct = 100;
    if (gpu_pct > 100 && gpu_pct != 255) gpu_pct = 100;
    if (ram_pct > 100) ram_pct = 100;
    s_sys_valid     = true;
    s_sys_last_tick = timer_read32();
    if (cpu_pct != s_sys_cpu || gpu_pct != s_sys_gpu || ram_pct != s_sys_ram ||
        cpu_temp != s_sys_cpu_t || gpu_temp != s_sys_gpu_t ||
        ram_used_gb != s_sys_ram_u || ram_total_gb != s_sys_ram_tot) {
        s_sys_cpu     = cpu_pct;
        s_sys_gpu     = gpu_pct;
        s_sys_ram     = ram_pct;
        s_sys_cpu_t   = cpu_temp;
        s_sys_gpu_t   = gpu_temp;
        s_sys_ram_u   = ram_used_gb;
        s_sys_ram_tot = ram_total_gb;
        s_sys_dirty   = true;
    }
}

void display_show_volume_osd(uint8_t vol_pct, bool muted) {
    if (vol_pct > 100) vol_pct = 100;
    s_vol_pct       = vol_pct;
    s_vol_muted     = muted;
    s_vol_osd_tick  = timer_read32();
    if (!s_vol_osd_active) {
        s_vol_osd_active      = true;
        s_vol_osd_frame_drawn = false;
    }
    s_vol_osd_dirty = true;
}

static void draw_sys_bar(int16_t y, uint8_t pct) {
    uint8_t h = (pct >= 85) ? 0 : (pct >= 60) ? 28 : 115;
    uint8_t s = 230, v = 240;
    qp_rect(qp_display, GX0, y, GX1, y + 5, 0, 0, 42, true);
    uint16_t w = (uint16_t)((uint32_t)(GX1 - GX0) * pct / 100u);
    if (w > 0) qp_rect(qp_display, GX0, y, GX0 + w, y + 5, h, s, v, true);
}

static bool draw_pc_monitor(bool force) {
    static uint8_t l_cpu = 0xFF, l_gpu = 0xFE, l_ram = 0xFF;
    static uint8_t l_ct = 0xFF, l_gt = 0xFF, l_ru = 0xFF;
    if (!force && !s_sys_dirty) return false;
    s_sys_dirty = false;

    char buf[20];
    if (force || s_sys_cpu != l_cpu || s_sys_cpu_t != l_ct) {
        l_cpu = s_sys_cpu; l_ct = s_sys_cpu_t;
        qp_rect(qp_display, 0, 33, PANEL_WIDTH - 1, 61, NP_BLACK, true);
        if (s_sys_cpu_t > 0)
            snprintf(buf, sizeof(buf), "CPU %u%% %uC", s_sys_cpu, s_sys_cpu_t);
        else
            snprintf(buf, sizeof(buf), "CPU %u%%", s_sys_cpu);
        qp_drawtext_recolor(qp_display, GX0, 33, qp_status_font, buf, 128, 120, 255, NP_BLACK);
        draw_sys_bar(55, s_sys_cpu);
    }
    if (force || s_sys_gpu != l_gpu || s_sys_gpu_t != l_gt) {
        l_gpu = s_sys_gpu; l_gt = s_sys_gpu_t;
        qp_rect(qp_display, 0, 64, PANEL_WIDTH - 1, 92, NP_BLACK, true);
        if (s_sys_gpu == 255) {
            qp_drawtext_recolor(qp_display, GX0, 64, qp_status_font, "GPU N/A", NP_GREY, NP_BLACK);
            draw_sys_bar(86, 0);
        } else {
            if (s_sys_gpu_t > 0)
                snprintf(buf, sizeof(buf), "GPU %u%% %uC", s_sys_gpu, s_sys_gpu_t);
            else
                snprintf(buf, sizeof(buf), "GPU %u%%", s_sys_gpu);
            qp_drawtext_recolor(qp_display, GX0, 64, qp_status_font, buf, 85, 160, 255, NP_BLACK);
            draw_sys_bar(86, s_sys_gpu);
        }
    }
    if (force || s_sys_ram != l_ram || s_sys_ram_u != l_ru) {
        l_ram = s_sys_ram; l_ru = s_sys_ram_u;
        qp_rect(qp_display, 0, 95, PANEL_WIDTH - 1, 125, NP_BLACK, true);
        if (s_sys_ram_tot > 0)
            snprintf(buf, sizeof(buf), "RAM %u/%uG", s_sys_ram_u, s_sys_ram_tot);
        else
            snprintf(buf, sizeof(buf), "RAM %u%%", s_sys_ram);
        qp_drawtext_recolor(qp_display, GX0, 95, qp_status_font, buf, 185, 140, 255, NP_BLACK);
        draw_sys_bar(117, s_sys_ram);
    }
    return true;
}

static bool draw_volume_osd(void) {
    if (!s_vol_osd_active || !s_vol_osd_dirty) return false;
    s_vol_osd_dirty = false;

    const int16_t x0 = 4, y0 = 80, x1 = 123, y1 = 125;
    uint8_t bh = s_vol_muted ? 0 : 128;
    uint8_t bs = s_vol_muted ? 235 : 210;
    uint8_t bv = 240;

    if (!s_vol_osd_frame_drawn) {
        qp_rect(qp_display, x0, y0, x1, y1, 0, 0, 18, true);
        qp_rect(qp_display, x0, y0, x1, y1, bh, bs, bv, false);
        s_vol_osd_frame_drawn = true;
    } else {
        qp_rect(qp_display, x0 + 2, y0 + 2, x1 - 2, y0 + 26, 0, 0, 18, true);
        qp_rect(qp_display, x0, y0, x1, y1, bh, bs, bv, false);
    }

    char buf[16];
    if (s_vol_muted) {
        snprintf(buf, sizeof(buf), "MUTE (%u%%)", s_vol_pct);
        qp_drawtext_recolor(qp_display, x0 + 8, y0 + 5, qp_status_font, buf, 0, 220, 255, 0, 0, 18);
    } else {
        snprintf(buf, sizeof(buf), "VOL  %u%%", s_vol_pct);
        qp_drawtext_recolor(qp_display, x0 + 8, y0 + 5, qp_status_font, buf, 0, 0, 255, 0, 0, 18);
    }

    const int16_t bx0 = x0 + 8, by0 = y0 + 30, bx1 = x1 - 8, by1 = y0 + 38;
    qp_rect(qp_display, bx0, by0, bx1, by1, 0, 0, 55, true);
    uint16_t fw = (uint16_t)((uint32_t)(bx1 - bx0) * s_vol_pct / 100u);
    if (fw > 0) {
        if (s_vol_muted) qp_rect(qp_display, bx0, by0, bx0 + fw, by1, 0, 0, 120, true);
        else             qp_rect(qp_display, bx0, by0, bx0 + fw, by1, 128, 210, 245, true);
    }
    return true;
}

static int8_t current_view_mode(void) {
    if ((connection_mode == CONN_MODE_WIRED) && media_show() && !s_force_clock) {
        return 1; // Now Playing
    }
    if (s_home_mode == 1) {
        return 2; // PC Monitor only
    }
    if ((s_home_mode == 2 || s_home_mode == 3) && s_sys_valid && timer_elapsed32(s_sys_last_tick) < 15000u) {
        uint32_t period_s = (s_home_mode == 2) ? 300u : 600u; // 5 min or 10 min
        if (((rtc_get_seconds() / period_s) & 1u) != 0) {
            return 2; // PC Monitor slot
        }
    }
    return 0; // Clock + Weather
}

uint32_t display_redraw_dashboard(uint32_t trigger_time, void *cb_arg) {
    splash_cleared = true;

    qp_rect(qp_display, 0, 0, PANEL_WIDTH - 1, PANEL_HEIGHT - 1, NP_BLACK, true);
    clock_force_repaint = true;
    memset(last_clock_status, 0, sizeof(last_clock_status));

    if (mac_mode)
        qp_drawimage(qp_display, 0, 0, qp_mac_logo);
    else
        qp_drawimage(qp_display, 0, 0, qp_fedora_logo);

    if (connection_mode == CONN_MODE_WIRED)
        qp_drawimage(qp_display, 32, 0, qp_usb_logo);
    else if (connection_mode == CONN_MODE_BLUETOOTH)
        qp_drawimage(qp_display, 32, 0, qp_bt_logo);
    else if (connection_mode == CONN_MODE_2_4G)
        qp_drawimage(qp_display, 32, 0, qp_2_4g_logo);

    draw_date(true);
    draw_status(true);

    int8_t vm = current_view_mode();
    if (vm == 1) {
        draw_nowplaying(true);
        draw_weather_fx_step(true);
    } else if (vm == 2) {
        draw_pc_monitor(true);
        draw_weather_fx_step(true);
    } else {
        draw_clock_time();
        draw_weather_line(true);
        draw_clock_status(true);
        draw_weather_fx_step(true);
    }

    qp_flush(qp_display);
    return 0;
}

bool display_init_kb(void) {
    qp_display = qp_gc9107_make_spi_device(
        PANEL_WIDTH, PANEL_HEIGHT, PANEL_CS, PANEL_DC, PANEL_RST, 2, 3);

    qp_set_viewport_offsets(qp_display, LCD_OFFSET_X, LCD_OFFSET_Y);
#if defined(LCD_PANEL_V2)
    qp_init(qp_display, QP_ROTATION_90);
    qp_comms_start(qp_display);
    qp_comms_command(qp_display, 0x21);
    qp_comms_stop(qp_display);
#else
    qp_init(qp_display, QP_ROTATION_270);
#endif

    qp_rect(qp_display, 0, 0, PANEL_WIDTH - 1, PANEL_HEIGHT - 1, NP_BLACK, true);

    qp_font         = qp_load_font_mem(font_Iosevka_Regular_30);
    qp_status_font  = qp_load_font_mem(font_Iosevka_Medium_20);
    qp_splash_image = qp_load_image_mem(gfx_sonixqmk);

    qp_mac_logo  = qp_load_image_mem(gfx_apple_icon_24x24);
    qp_fedora_logo = qp_load_image_mem(gfx_fedora_icon_24x24);
    qp_usb_logo  = qp_load_image_mem(gfx_cable_icon_24x24);
    qp_bt_logo   = qp_load_image_mem(gfx_bluetooth_icon_24x24);
    qp_2_4g_logo = qp_load_image_mem(gfx_2_4_g_icon_24x24);

    if (qp_splash_image != NULL)
        qp_drawimage(qp_display, 0, 0, qp_splash_image);

    qp_close_image(qp_splash_image);
    display_backlight_init();

    if (display_init_user())
        defer_exec(250, display_redraw_dashboard, NULL);

    return true;
}

__attribute__((weak)) bool display_init_user(void) { return true; }
__attribute__((weak)) bool display_housekeeping_task_user(void) { return true; }

#define CONN_ICON_X   32
#define CONN_ICON_W   24
#define CONN_NUM_X    (CONN_ICON_X + CONN_ICON_W + 1)
#define CONN_NUM_W    12

static void draw_conn_number(bool force) {
    char c = 0;
    if (ch582_is_connected() && !ch582_is_usb()) {
        if (ch582_is_24g()) {
            c = '1';
        } else {
            uint8_t slot = ch582_get_slot();
            if (slot >= 1 && slot <= 3) c = (char)('0' + slot);
        }
    }

    static char last_c = -1;
    if (!force && c == last_c) return;
    last_c = c;

    qp_rect(qp_display, CONN_NUM_X, 0, CONN_NUM_X + CONN_NUM_W, CONN_ICON_W - 1, NP_BLACK, true);
    if (c) {
        char s[2] = {c, 0};
        qp_drawtext(qp_display, CONN_NUM_X, 2, qp_status_font, s);
    }
}

static void draw_battery_gauge(bool force) {
    static uint8_t last = 0xFE;
    uint8_t b = ch582_get_battery();
    if (b > 100) b = 0;
    if (!force && b == last) return;
    last = b;
    qp_rect(qp_display, GX0, GAUGE_Y, GX1, GAUGE_Y + GAUGE_H - 1, NP_TRACK, true);
    uint16_t fw = (uint16_t)((uint32_t)(GX1 - GX0) * b / 100u);
    if (fw) qp_rect(qp_display, GX0, GAUGE_Y, GX0 + fw, GAUGE_Y + GAUGE_H - 1, NP_BATT, true);
}

static int16_t s_np_bg_y = -1;
static uint8_t s_np_pend_ch = 0;
static bool    s_np_pend_bar_full = false;
static uint16_t s_np_pend_fill = 0;
static bool    s_np_pend_playing = false;
static bool    s_np_pend_has_art = false;

static void draw_np_line_item(uint8_t ch) {
    if (ch == NP_CH_L1) {
        const char *l1 = np_cached_l1();
        if (l1[0]) {
            if (s_np_pend_has_art) draw_text_over_art(NP_TITLE_X, NP_TITLE_Y1, l1, 255, 255, 255);
            else qp_drawtext(qp_display, NP_TITLE_X, NP_TITLE_Y1, qp_status_font, l1);
        }
    } else if (ch == NP_CH_L2) {
        const char *l2 = np_cached_l2();
        if (l2[0]) {
            if (s_np_pend_has_art) draw_text_over_art(NP_TITLE_X, NP_TITLE_Y2, l2, 255, 255, 255);
            else qp_drawtext(qp_display, NP_TITLE_X, NP_TITLE_Y2, qp_status_font, l2);
        }
    } else if (ch == NP_CH_ART) {
        const char *ar = np_cached_art();
        if (ar[0]) {
            if (s_np_pend_has_art) draw_text_over_art(NP_TITLE_X, NP_ARTIST_Y, ar, 200, 204, 214);
            else qp_drawtext_recolor(qp_display, NP_TITLE_X, NP_ARTIST_Y, qp_status_font, ar, NP_GREY, NP_BLACK);
        }
    } else if (ch == NP_CH_BAR) {
        draw_np_bar_full(s_np_pend_fill, s_np_pend_playing, s_np_pend_has_art);
    }
}

static bool draw_nowplaying_step(void) {
    if (s_np_bg_y >= 0) {
        int16_t y_end = s_np_bg_y + 3;
        if (y_end >= PANEL_HEIGHT) y_end = PANEL_HEIGHT - 1;
        draw_bg_band(s_np_bg_y, y_end);
        s_np_bg_y = (y_end + 1 < PANEL_HEIGHT) ? (y_end + 1) : -1;
        return true;
    }
    if (s_np_pend_ch != 0) {
        if (s_np_pend_ch & NP_CH_L1)       { s_np_pend_ch &= (uint8_t)~NP_CH_L1;  draw_np_line_item(NP_CH_L1);  return true; }
        if (s_np_pend_ch & NP_CH_L2)       { s_np_pend_ch &= (uint8_t)~NP_CH_L2;  draw_np_line_item(NP_CH_L2);  return true; }
        if (s_np_pend_ch & NP_CH_ART)      { s_np_pend_ch &= (uint8_t)~NP_CH_ART; draw_np_line_item(NP_CH_ART); return true; }
        if (s_np_pend_ch & NP_CH_BAR)      { s_np_pend_ch &= (uint8_t)~NP_CH_BAR; draw_np_line_item(NP_CH_BAR); return true; }
    }
    return false;
}

static bool draw_nowplaying(bool force) {
    int16_t max_px = PANEL_WIDTH - (NP_TITLE_X * 2);
    np_render_t r;
    np_render(&r, force, GX1 - GX0, qp_status_font, max_px, max_px);
    if (!r.changed) return false;

    bool full_bg = (r.changed & NP_CH_IMG) != 0;
    if (full_bg) {
        s_np_bg_y          = ZONE_Y0;
        s_np_pend_ch       = r.changed & (NP_CH_L1 | NP_CH_L2 | NP_CH_ART | NP_CH_BAR);
        s_np_pend_fill     = r.fill;
        s_np_pend_playing  = r.playing;
        s_np_pend_has_art  = r.has_art;
        s_np_pend_bar_full = true;
        return true;
    }

    if (r.changed & NP_CH_L1) {
        draw_bg_band(NP_TITLE_Y1, NP_TITLE_Y1 + NP_LINE_H - 1);
        if (r.l1[0]) {
            if (r.has_art) draw_text_over_art(NP_TITLE_X, NP_TITLE_Y1, r.l1, 255, 255, 255);
            else qp_drawtext(qp_display, NP_TITLE_X, NP_TITLE_Y1, qp_status_font, r.l1);
        }
    }
    if (r.changed & NP_CH_L2) {
        draw_bg_band(NP_TITLE_Y2, NP_TITLE_Y2 + NP_LINE_H - 1);
        if (r.l2[0]) {
            if (r.has_art) draw_text_over_art(NP_TITLE_X, NP_TITLE_Y2, r.l2, 255, 255, 255);
            else qp_drawtext(qp_display, NP_TITLE_X, NP_TITLE_Y2, qp_status_font, r.l2);
        }
    }
    if (r.changed & NP_CH_ART) {
        draw_bg_band(NP_ARTIST_Y, NP_ARTIST_Y + NP_LINE_H - 1);
        if (r.art[0]) {
            if (r.has_art) draw_text_over_art(NP_TITLE_X, NP_ARTIST_Y, r.art, 200, 204, 214);
            else qp_drawtext_recolor(qp_display, NP_TITLE_X, NP_ARTIST_Y, qp_status_font, r.art, NP_GREY, NP_BLACK);
        }
    }
    if (r.changed & NP_CH_BAR) {
        if (r.bar_full) {
            draw_np_bar_full(r.fill, r.playing, r.has_art);
        } else if (r.fill > r.prev_fill) {
            uint8_t ph = r.playing ? 85 : 0;
            uint8_t ps = r.playing ? 215 : 0;
            uint8_t pv = r.playing ? 230 : 120;
            qp_rect(qp_display, GX0 + r.prev_fill, NP_BAR_Y, GX0 + r.fill, NP_BAR_Y + NP_BAR_H - 1, ph, ps, pv, true);
        }
    }
    return true;
}

static bool nowplaying_view(void) {
    return (connection_mode == CONN_MODE_WIRED) && media_show() && !s_force_clock;
}

void display_toggle_media(void) {
    s_force_clock = !s_force_clock;
    clock_force_repaint = true;
    if (!ak_canvas_is_active_fwd()) {
        display_redraw_dashboard(0, NULL);
    }
}

void display_set_force_clock(bool force) {
    if (s_force_clock == force) return;
    s_force_clock = force;
    clock_force_repaint = true;
    if (splash_cleared && !display_paused && !ak_canvas_is_active_fwd()) {
        display_redraw_dashboard(0, NULL);
    }
}

bool display_get_force_clock(void) { return s_force_clock; }

static void draw_status(bool force) {
    draw_conn_number(force);
    draw_battery_gauge(force);
}

#include "canvas.h"

static bool ak_canvas_is_active_fwd(void) {
    return ak_canvas_is_active();
}
static void ak_canvas_notify_sleep_fwd(bool entering) {
    ak_canvas_notify_sleep(entering);
}

void display_fx_tick(void) {
    if (display_paused || !splash_cleared) return;
    if (s_canvas_active) {
        if (display_powered) canvas_process_step();
        return;
    }
    if (media_is_updating() || s_vol_osd_active) return;
    if (last_input_activity_elapsed() < 15u) return;
    if ((current_view_mode() == 2) != wx_monitor) return;
    if (s_np_bg_y >= 0 || s_np_pend_ch != 0) {
        draw_nowplaying_step();
        return;
    }
    draw_weather_fx_step(false);
}

void display_housekeeping_task(void) {
    if (display_paused) return;
    if (!display_housekeeping_task_user()) return;
    if (!splash_cleared) return;

    if (s_canvas_active) {
        if (connection_mode != CONN_MODE_WIRED || timer_elapsed32(s_canvas_last_tick) >= CANVAS_TIMEOUT_MS) {
            canvas_reset_decoder();
            s_canvas_active = false;
            s_canvas_need_restore = true;
            s_canvas_epoch++;
        } else {
            if (display_powered) canvas_process_step();
            return;
        }
    }
    if (s_canvas_need_restore) {
        s_canvas_need_restore = false;
        display_redraw_dashboard(0, NULL);
        return;
    }

    draw_conn_number(false);

    if (mirror_reset && !s_vol_osd_active && !media_is_updating()) {
        mirror_reset = false;
        display_redraw_dashboard(0, NULL);
        return;
    }

    // Handle Volume OSD popup overlay
    if (s_vol_osd_active) {
        if (timer_elapsed32(s_vol_osd_tick) >= 1800u) {
            s_vol_osd_active = false;
            s_vol_osd_frame_drawn = false;
            display_redraw_dashboard(0, NULL);
            return;
        }
        if (draw_volume_osd()) {
            qp_flush(qp_display);
        }
        return;
    }

    // Wait until a multi-packet track update (title + artist + cover + state) finishes
    if (media_is_updating()) return;

    static int8_t last_view = -1;
    int8_t view = current_view_mode();
    if (view != last_view) {
        last_view = view;
        display_redraw_dashboard(0, NULL);
        return;
    }

    bool drew = false;
    if (view == 1) {
        if (draw_nowplaying(false)) drew = true;
        if (draw_nowplaying_step()) drew = true;
        else if (draw_weather_fx_step(false)) drew = true;
    } else if (view == 2) {
        s_np_bg_y = -1;
        s_np_pend_ch = 0;
        if (draw_pc_monitor(false)) drew = true;
        if (draw_weather_fx_step(false)) drew = true;
    } else {
        s_np_bg_y = -1;
        s_np_pend_ch = 0;
        if (draw_clock_status(false)) drew = true;
        if (draw_weather_line(false)) drew = true;
        if (draw_weather_fx_step(false)) drew = true;
    }

    static uint32_t last_sec = UINT32_MAX;
    uint32_t sec = rtc_get_seconds();
    if (sec != last_sec) {
        last_sec = sec;
        draw_date(false);
        draw_battery_gauge(false);
        if (view == 0) {
            draw_clock_time();
            draw_weather_line(false);
            draw_clock_status(false);
        }
        drew = true;
    }

    if (drew) qp_flush(qp_display);
}

void display_draw_mac_logo(void) {
    mac_mode = true;
    if (splash_cleared && !s_canvas_active) {
        qp_drawimage(qp_display, 0, 0, qp_mac_logo);
        qp_flush(qp_display);
    }
}

void display_draw_windows_logo(void) {
    mac_mode = false;
    if (splash_cleared && !s_canvas_active) {
        qp_drawimage(qp_display, 0, 0, qp_fedora_logo);
        qp_flush(qp_display);
    }
}

void display_draw_usb_logo(void) {
    connection_mode = CONN_MODE_WIRED;
    if (splash_cleared && !s_canvas_active) {
        qp_drawimage(qp_display, 32, 0, qp_usb_logo);
        if (!nowplaying_view()) draw_clock_status(true);
        qp_flush(qp_display);
    }
}

void display_draw_bluetooth_logo(void) {
    connection_mode = CONN_MODE_BLUETOOTH;
    if (s_canvas_active) {
        canvas_reset_decoder();
        s_canvas_active = false;
        s_canvas_need_restore = true;
        s_canvas_epoch++;
        return;
    }
    if (splash_cleared) {
        qp_drawimage(qp_display, 32, 0, qp_bt_logo);
        if (!nowplaying_view()) draw_clock_status(true);
        qp_flush(qp_display);
    }
}

void display_draw_2_4_g_logo(void) {
    connection_mode = CONN_MODE_2_4G;
    if (s_canvas_active) {
        canvas_reset_decoder();
        s_canvas_active = false;
        s_canvas_need_restore = true;
        s_canvas_epoch++;
        return;
    }
    if (splash_cleared) {
        qp_drawimage(qp_display, 32, 0, qp_2_4g_logo);
        if (!nowplaying_view()) draw_clock_status(true);
        qp_flush(qp_display);
    }
}

// Particle positions are sampled instead of streaming hundreds of moves per second.
void ak_mirror_weather(uint8_t *d) {
    uint8_t i=d[3];
    uint8_t count=(s_vol_osd_active || !s_drops_init || !s_last_eff) ? 0 : s_last_count;
    d[3]=count;
    d[4]=s_last_eff;
    for (uint8_t j=0; j<13 && i<count && i<MAX_WX_DROPS; ++i,++j) {
        d[5+2*j]=s_drops[i].x;
        d[6+2*j]=s_drops[i].y;
    }
}
