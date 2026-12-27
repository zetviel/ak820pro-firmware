// Copyright 2026 Fernando Birra
// SPDX-License-Identifier: GPL-2.0-or-later

#include "qp.h"
#include "rtc/rtc.h"

bool display_init_kb(void);
bool display_init_user(void);
void display_housekeeping_task(void);
void display_fx_tick(void);

void display_set_power(bool on);
bool display_get_power(void);
void display_toggle_power(void);

// Toggle "force the clock" while media is playing (now-playing auto-shows on play).
void display_toggle_media(void);
void display_set_force_clock(bool force);
bool display_get_force_clock(void);

void display_set_clock_seconds(bool show);
bool display_get_clock_seconds(void);
bool display_get_mac_mode(void);

// Weather data & rain/snow animation mode (0=Auto, 1=Off, 2=Rain, 3=Snow)
void    display_set_weather(bool valid, int8_t temp_c, uint8_t cond_type, const char *cond_str);
void    display_set_weather_fx(uint8_t fx_mode);
uint8_t display_get_weather_fx(void);
void    display_set_weather_fx_count(uint8_t count);
uint8_t display_get_weather_fx_count(void);

// Home screen mode: 0=Clock, 1=PC Monitor, 2=Auto 5m, 3=Auto 10m
void    display_set_home_mode(uint8_t mode);
uint8_t display_get_home_mode(void);

// PC Monitor telemetry & Volume OSD popup
void    display_set_sys_stats(uint8_t cpu_pct, uint8_t gpu_pct, uint8_t ram_pct, uint8_t cpu_temp, uint8_t gpu_temp, uint8_t ram_used_gb, uint8_t ram_total_gb);
void    display_show_volume_osd(uint8_t vol_pct, bool muted);

// Enter/exit the low-power display state (panel display-off + backlight off,
// redraw paused). Idempotent. Driven by the idle timer / USB-suspend poll.
void display_enter_sleep(void);
void display_exit_sleep(void);

void display_draw_mac_logo(void);
void display_draw_windows_logo(void);
void display_draw_usb_logo(void);
void display_draw_bluetooth_logo(void);
void display_draw_2_4_g_logo(void);
