// Copyright 2026 Fernando Birra
// SPDX-License-Identifier: GPL-2.0-or-later

#include "ak820pro.h"

#include "gpio.h"
#include "connection.h"

#include "graphics/display.h"
#include "bluetooth/ch582f_ajazz.h"
#include "rtc/rtc.h"
#include "media/media.h"
#include "raw_hid.h"
#include "rgb_matrix.h"
#include "usb_main.h"     // USB_DRIVER (USBD1), USB_SUSPENDED
#include "eeconfig.h"
#include "action_tapping.h"
#ifdef VIA_ENABLE
#    include "via.h"
#endif

// Current wireless mode, derived from the tri-state slider.
enum wireless_mode {
    WL_MODE_USB = 0,
    WL_MODE_BT,
    WL_MODE_24G
};
static uint8_t wireless_mode = WL_MODE_USB;

#define KB_CFG_MAGIC      0xA5
#define KBF_CLOCK_SECONDS (1u << 0)
#define KBF_CHARGING_LED  (1u << 1)
#define KBF_SCREEN_OFF    (1u << 2)
#define KBF_FORCE_CLOCK   (1u << 3)

// Persisted keyboard config (EEPROM kb datablock; 16 bytes).
typedef struct __attribute__((packed)) {
    uint8_t  magic;
    uint8_t  bt_profile;      // last BT slot selected (CH582_PROFILE_BT_1..3)
    uint8_t  debounce_ms;     // 0..25 ms (default 5)
    uint8_t  lcd_sleep_min;   // 0..60 min (0 = never, default 3)
    uint8_t  rgb_sleep_min;   // 0..60 min (0 = never, default 3)
    uint8_t  media_revert_s;  // 0..240 s  (0 = never, default 60)
    uint8_t  bt_pair_hold_ds; // 5..30 (tenths of sec, default 10 = 1.0s)
    uint16_t tapping_term_ms; // 50..500 ms (default 200)
    uint8_t  flags;           // KBF_* bitmask
    uint8_t  weather_fx;      // 0=Auto, 1=Off, 2=Rain, 3=Snow
    uint8_t  weather_fx_count;// 1..30 particles (default 12)
    uint8_t  home_mode;       // 0=Clock, 1=PC Monitor, 2=Auto 5m, 3=Auto 10m
    uint8_t  reserved[3];
} kb_config_t;
_Static_assert(sizeof(kb_config_t) == 16, "kb_config_t must be 16 bytes");
static kb_config_t kb_config;

static ch582_profile_t last_bt_profile = CH582_PROFILE_BT_1;

uint8_t ak820_get_debounce_ms(void) {
    return kb_config.debounce_ms;
}

static void kb_config_apply(void) {
#ifdef DYNAMIC_TAPPING_TERM_ENABLE
    g_tapping_term = kb_config.tapping_term_ms;
#endif
    display_set_clock_seconds((kb_config.flags & KBF_CLOCK_SECONDS) != 0);
    display_set_force_clock((kb_config.flags & KBF_FORCE_CLOCK) != 0);
    display_set_power((kb_config.flags & KBF_SCREEN_OFF) == 0);
    display_set_weather_fx(kb_config.weather_fx);
    if (kb_config.weather_fx_count == 0 || kb_config.weather_fx_count > 30) {
        kb_config.weather_fx_count = 12;
    }
    display_set_weather_fx_count(kb_config.weather_fx_count);
    if (kb_config.home_mode > 3) kb_config.home_mode = 2;
    display_set_home_mode(kb_config.home_mode);
    media_set_pause_revert_s(kb_config.media_revert_s);
}

static void kb_config_set_defaults(void) {
    memset(&kb_config, 0, sizeof(kb_config));
    kb_config.magic           = KB_CFG_MAGIC;
    kb_config.bt_profile      = (uint8_t)CH582_PROFILE_BT_1;
    kb_config.debounce_ms     = 5;
    kb_config.lcd_sleep_min   = 3;
    kb_config.rgb_sleep_min   = 3;
    kb_config.media_revert_s  = 60;
    kb_config.bt_pair_hold_ds = 10;
    kb_config.tapping_term_ms = 200;
    kb_config.flags           = 0;
    kb_config.weather_fx      = 0;
    kb_config.weather_fx_count = 12;
    kb_config.home_mode       = 2;
}

static void kb_config_save(void) {
    eeconfig_update_kb_datablock(&kb_config, 0, sizeof(kb_config));
}

// Write the remembered slot back only when it actually changed.
static void save_bt_profile(ch582_profile_t p) {
    if (p == last_bt_profile) return;
    last_bt_profile     = p;
    kb_config.bt_profile = (uint8_t)p;
    kb_config_save();
}

static uint16_t bt_pair_timer = 0;
static bool     bt_pair_armed = false;

void early_hardware_init_post(void) {
    // Configure SPI0 pins for the LCD panel
    SN_PFPA->SPI_b.MISO0 = 0b11;
    SN_PFPA->SPI_b.MOSI0 = 0b11;
    SN_PFPA->SPI_b.SCK0  = 0b11;
    SN_PFPA->SPI_b.SEL0  = 0b10;

    // Configure UART2 pins for the CH582F wireless module
    SN_PFPA->UART_b.UTXD2 = 0b11;
    SN_PFPA->UART_b.URXD2 = 0b11;
}

 void keyboard_post_init_kb(void) {
    // Windows Lock and Charging LEDs: outputs, off initially. update_leds() then
    // tracks their real state, writing only on a change.
    gpio_set_pin_output(LED_WINLOCK_PIN);
    gpio_write_pin(LED_WINLOCK_PIN, false);
    gpio_set_pin_output(LED_CHARGING_PIN);
    gpio_write_pin(LED_CHARGING_PIN, false);

    // Set up GPIO pins for the charging status inputs
    gpio_set_pin_input_high(CHARGE_CHRG_PIN);   // input with pull-up
    gpio_set_pin_input_high(CHARGE_STDBY_PIN);  // input with pull-up

    // Restore persisted config.
    eeconfig_read_kb_datablock(&kb_config, 0, sizeof(kb_config));
    if (kb_config.magic != KB_CFG_MAGIC) {
        kb_config_set_defaults();
        kb_config_save();
    }
    if (kb_config.bt_profile >= CH582_PROFILE_BT_1 && kb_config.bt_profile <= CH582_PROFILE_BT_3)
        last_bt_profile = (ch582_profile_t)kb_config.bt_profile;
    else
        last_bt_profile = CH582_PROFILE_BT_1;

    if (kb_config.debounce_ms > 25) kb_config.debounce_ms = 5;
    if (kb_config.bt_pair_hold_ds < 5 || kb_config.bt_pair_hold_ds > 30) kb_config.bt_pair_hold_ds = 10;
    if (kb_config.tapping_term_ms < 50 || kb_config.tapping_term_ms > 500) kb_config.tapping_term_ms = 200;

    // dip_switch_init() runs BEFORE this hook, so its boot-time BT selection used
    // the default slot (EEPROM had not been read yet). Now that we have the saved
    // slot, re-select it if we booted with the slider already on Bluetooth.
    if (wireless_mode == WL_MODE_BT)
        ch582_set_profile(last_bt_profile);

    // Bring up the clock: I2C, the SN32 1 Hz counter, and a first PCF8563 seed.
    rtc_init();

    // Initialize the display subsystem (painter, fonts, images, etc.) and draw the splash screen.
    display_init_kb();
    kb_config_apply();

    // Chain the user hook: overriding keyboard_post_init_kb() replaces QMK's
    // default, which is what normally calls keyboard_post_init_user().
    keyboard_post_init_user();
 }

 bool dip_switch_update_kb(uint8_t index, bool active) {
    // Let the keymap handle layer logic (Mac/Win, no_gui) first.
    if(!dip_switch_update_user(index, active)) {
        return false;
    }

    if (index == 0) {  // Mac/Windows switch -- icon only (layer set by keymap)
        if (active) display_draw_windows_logo();
        else        display_draw_mac_logo();
    } else if (index == 1 || index == 2) {
        // The mode slider is a tri-state encoded by two dip pins: index 1 = BT,
        // index 2 = 2.4G, both inactive = USB. We must look at BOTH pins together
        // -- handling them independently lets the inactive sibling's "else" branch
        // call ch582_cancel_connect() and clobber connect_requested even while the
        // other mode is active (e.g. at boot in BT position), silently disabling
        // wireless key forwarding. Recompute the mode from the latched pin states.
        static bool bt_on  = false;
        static bool g24_on = false;
        if (index == 1) bt_on = active;
        if (index == 2) g24_on = active;

        // The CH582F handles both BT and 2.4G over the same UART, and QMK's
        // CONNECTION_HOST_2P4GHZ is not wired, so BOTH wireless positions map to
        // CONNECTION_HOST_BLUETOOTH (QMK then routes key reports to bt_driver ->
        // our bluetooth_send_keyboard). Our own A6 profile-select tells the
        // module which radio to use.
        if (bt_on) {
            wireless_mode = WL_MODE_BT;
            ch582_set_profile(last_bt_profile);  // resume the slot last selected
            connection_set_host_noeeprom(CONNECTION_HOST_BLUETOOTH);
            display_draw_bluetooth_logo();
        } else if (g24_on) {
            wireless_mode = WL_MODE_24G;
            ch582_set_profile(CH582_PROFILE_PEER_24G);
            connection_set_host_noeeprom(CONNECTION_HOST_BLUETOOTH);
            display_draw_2_4_g_logo();
        } else {
            // USB mode (both inactive): stop retrying, but keep the module alive
            // (it must stay powered to keep reporting battery level). Route key
            // reports back to USB.
            wireless_mode = WL_MODE_USB;
            ch582_cancel_connect();
            connection_set_host_noeeprom(CONNECTION_HOST_USB);
            display_draw_usb_logo();
        }
    }
    return true;
 }

bool process_record_kb(uint16_t keycode, keyrecord_t *record) {
    // Let the keymap handle/override keycodes first (e.g. Mac media keys).
    if (!process_record_user(keycode, record)) {
        return false;
    }

    switch (keycode) {
        case SCR_TOG:
            if (record->event.pressed) {
                display_toggle_power();
                if (display_get_power()) kb_config.flags &= (uint8_t)~KBF_SCREEN_OFF;
                else kb_config.flags |= KBF_SCREEN_OFF;
            }
            return false;
        case SCR_MEDIA:
            if (record->event.pressed) {
                display_toggle_media();
                if (display_get_force_clock()) kb_config.flags |= KBF_FORCE_CLOCK;
                else kb_config.flags &= (uint8_t)~KBF_FORCE_CLOCK;
            }
            return false;
#ifdef RGB_MATRIX_ENABLE
        // VIA-assignable RGB-matrix controls (see ak820pro.h). One step per press.
        case RGBM_TOG:  if (record->event.pressed) rgb_matrix_toggle();         return false;
        case RGBM_MOD:  if (record->event.pressed) rgb_matrix_step();           return false;
        case RGBM_RMOD: if (record->event.pressed) rgb_matrix_step_reverse();   return false;
        case RGBM_HUI:  if (record->event.pressed) rgb_matrix_increase_hue();   return false;
        case RGBM_HUD:  if (record->event.pressed) rgb_matrix_decrease_hue();   return false;
        case RGBM_SAI:  if (record->event.pressed) rgb_matrix_increase_sat();   return false;
        case RGBM_SAD:  if (record->event.pressed) rgb_matrix_decrease_sat();   return false;
        case RGBM_VAI:  if (record->event.pressed) rgb_matrix_increase_val();   return false;
        case RGBM_VAD:  if (record->event.pressed) rgb_matrix_decrease_val();   return false;
        case RGBM_SPI:  if (record->event.pressed) rgb_matrix_increase_speed(); return false;
        case RGBM_SPD:  if (record->event.pressed) rgb_matrix_decrease_speed(); return false;
#endif
        /* BT slot keys use the @isuua/edthu devctrl model: TAP = select the slot
         * (A6 <slot>, reconnect the existing bond); HOLD = select + pair (adds
         * A6 0x51 on the held slot). Select happens on press for instant feedback;
         * the pair is added if the key is still held at BT_PAIR_HOLD_MS. This
         * replaces needing a separate pair key, though Fn+P still works. */
        case BT1:  // Fn+Q -> tap: select BT1 | hold: pair BT1
        case BT2:  // Fn+W -> tap: select BT2 | hold: pair BT2
        case BT3:  // Fn+E -> tap: select BT3 | hold: pair BT3
            if (record->event.pressed) {
                if (wireless_mode == WL_MODE_BT) {
                    ch582_profile_t slot = keycode == BT1 ? CH582_PROFILE_BT_1
                                         : keycode == BT2 ? CH582_PROFILE_BT_2
                                                          : CH582_PROFILE_BT_3;
                    save_bt_profile(slot);
                    ch582_set_profile(last_bt_profile);          // tap action: select
                    connection_set_host_noeeprom(CONNECTION_HOST_BLUETOOTH);
                    display_draw_bluetooth_logo();
                    bt_pair_timer = timer_read();                // arm hold-to-pair
                    bt_pair_armed = true;
                }
            } else if (bt_pair_armed) {
                bt_pair_armed = false;
                if (timer_elapsed(bt_pair_timer) >= (uint16_t)kb_config.bt_pair_hold_ds * 100u)
                    ch582_enter_pairing();                        // hold action: pair active slot
            }
            return false;
        case BT24G:  // Fn+R -> select 2.4G (2.4G mode only)
            if (record->event.pressed && wireless_mode == WL_MODE_24G) {
                ch582_set_profile(CH582_PROFILE_PEER_24G);
                connection_set_host_noeeprom(CONNECTION_HOST_BLUETOOTH);
                display_draw_2_4_g_logo();
            }
            return false;
        case BT_PAIR:  // Fn+P (long press) -> pair, BT/2.4G modes only
            if (record->event.pressed) {
                // Arm a long-press only in a wireless mode; ignore in USB.
                bt_pair_armed = (wireless_mode != WL_MODE_USB);
                bt_pair_timer = timer_read();
            } else if (bt_pair_armed) {
                bt_pair_armed = false;
                if (timer_elapsed(bt_pair_timer) >= (uint16_t)kb_config.bt_pair_hold_ds * 100u) {
                    ch582_enter_pairing();
                }
            }
            return false;
        default:
            return true;
    }
}

// Apply a 7-byte time payload to the RTC:
//   [0]=year-2000 [1]=month [2]=day [3]=weekday [4]=hour [5]=min [6]=sec
// Sets both the PCF8563 (persist) and the live SN32 clock; the display picks it up
// within a second via rtc_get_time(). Returns the PCF (persistence) write status.
static bool rtc_apply_bytes(const uint8_t *p) {
    rtc_time_t t = {
        .year    = (uint16_t)(2000 + p[0]),
        .month   = p[1],
        .day     = p[2],
        .weekday = p[3],
        .hours   = p[4],
        .minutes = p[5],
        .seconds = p[6],
    };
    return rtc_set_time(&t);
}

// Clock-set command framing, identical for VIA and non-VIA builds so the host
// set-clock utility speaks ONE protocol. It's VIA's custom-value layout:
//   [SET_VALUE, RTC_CHANNEL, RTC_SET_TIME, year-2000, month, day, weekday,
//    hour, min, sec]
// The reply echoes the packet: data[0] stays SET_VALUE when handled, or becomes
// UNHANDLED (0xFF) when rejected. SET_VALUE/UNHANDLED mirror VIA's
// id_custom_set_value / id_unhandled so the same bytes work against either build.
enum {
    RTC_SET_VALUE   = 0x07, // == VIA id_custom_set_value
    RTC_GET_VALUE   = 0x08, // == VIA id_custom_get_value
    RTC_UNHANDLED   = 0xFF, // == VIA id_unhandled
    RTC_CHANNEL     = 0x10,
    KB_CFG_CHANNEL  = 0x11,
    WEATHER_CHANNEL = 0x13,
    SYS_CHANNEL     = 0x14,
    RTC_SET_TIME    = 0x01,
};

static uint32_t do_bootloader_jump_cb(uint32_t trigger_time, void *cb_arg) {
    bootloader_jump();
    return 0;
}

static bool kb_cfg_handle(uint8_t *data, uint8_t length) {
    if (length < 3 || data[1] != KB_CFG_CHANNEL) return false;

    if (data[0] == RTC_GET_VALUE) {
        if (data[2] == 0x01 && length >= 17) {
            data[3]  = kb_config.debounce_ms;
            data[4]  = kb_config.lcd_sleep_min;
            data[5]  = kb_config.rgb_sleep_min;
            data[6]  = kb_config.media_revert_s;
            data[7]  = kb_config.bt_pair_hold_ds;
            data[8]  = (uint8_t)(kb_config.tapping_term_ms & 0xFF);
            data[9]  = (uint8_t)(kb_config.tapping_term_ms >> 8);
            uint8_t fl = kb_config.flags & (uint8_t)~(KBF_SCREEN_OFF | KBF_FORCE_CLOCK);
            if (!display_get_power()) fl |= KBF_SCREEN_OFF;
            if (display_get_force_clock()) fl |= KBF_FORCE_CLOCK;
            data[10] = fl;
            data[11] = keymap_config.raw;
            data[12] = wireless_mode;
            data[13] = ch582_get_battery();
            data[14] = display_get_mac_mode() ? 1 : 0;
            data[15] = (uint8_t)last_bt_profile;
            data[16] = kb_config.weather_fx;
            data[17] = kb_config.weather_fx_count;
            if (length >= 19) data[18] = kb_config.home_mode;
            return true;
        } else if (data[2] == 0x09 && length >= 32) {
            uint8_t buf[28] = {0};
            data[3] = ch582_get_sniff(buf, 28);
            memcpy(&data[4], buf, 28);
            return true;
        }
        return false;
    }

    if (data[0] == RTC_SET_VALUE) {
        switch (data[2]) {
            case 0x01: { // Set config & save to EEPROM
                if (length < 11) return false;
                uint8_t deb = data[3];
                if (deb > 25) deb = 25;
                uint8_t lsl = data[4];
                if (lsl > 60) lsl = 60;
                uint8_t rsl = data[5];
                if (rsl > 60) rsl = 60;
                uint8_t mrv = data[6];
                if (mrv > 240) mrv = 240;
                uint8_t bph = data[7];
                if (bph < 5) bph = 5;
                if (bph > 30) bph = 30;
                uint16_t tt = (uint16_t)data[8] | ((uint16_t)data[9] << 8);
                if (tt < 50) tt = 50;
                if (tt > 500) tt = 500;
                kb_config.debounce_ms     = deb;
                kb_config.lcd_sleep_min   = lsl;
                kb_config.rgb_sleep_min   = rsl;
                kb_config.media_revert_s  = mrv;
                kb_config.bt_pair_hold_ds = bph;
                kb_config.tapping_term_ms = tt;
                kb_config.flags           = data[10];
                if (length >= 12 && data[11] <= 3) {
                    kb_config.weather_fx = data[11];
                }
                if (length >= 13 && data[12] >= 1 && data[12] <= 30) {
                    kb_config.weather_fx_count = data[12];
                }
                if (length >= 14 && data[13] <= 3) {
                    kb_config.home_mode = data[13];
                }
                kb_config_apply();
                kb_config_save();
                return true;
            }
            case 0x02: { // Set keymap_config flags & persist
                if (length < 4) return false;
                keymap_config.raw = data[3];
                eeconfig_update_keymap(&keymap_config);
                return true;
            }
            case 0x03: { // Toggle/set screen power
                if (length < 4) return false;
                bool on = data[3] != 0;
                display_set_power(on);
                if (on) kb_config.flags &= (uint8_t)~KBF_SCREEN_OFF;
                else    kb_config.flags |= KBF_SCREEN_OFF;
                kb_config_save();
                return true;
            }
            case 0x04: { // Set force-clock mode
                if (length < 4) return false;
                bool fc = data[3] != 0;
                display_set_force_clock(fc);
                if (fc) kb_config.flags |= KBF_FORCE_CLOCK;
                else    kb_config.flags &= (uint8_t)~KBF_FORCE_CLOCK;
                kb_config_save();
                return true;
            }
            case 0x05: { // Reset keyboard settings defaults
                kb_config_set_defaults();
                kb_config_apply();
                kb_config_save();
                return true;
            }
            case 0x06: { // Reset keymap & macros to default
#ifdef VIA_ENABLE
                dynamic_keymap_reset();
#endif
                return true;
            }
            case 0x07: { // Set weather screen effect (0=Auto, 1=Off, 2=Rain, 3=Snow) & optional count
                if (length < 4) return false;
                uint8_t fx = data[3] <= 3 ? data[3] : 0;
                kb_config.weather_fx = fx;
                display_set_weather_fx(fx);
                if (length >= 5 && data[4] >= 1 && data[4] <= 30) {
                    kb_config.weather_fx_count = data[4];
                    display_set_weather_fx_count(data[4]);
                }
                kb_config_save();
                return true;
            }
            case 0x08: { // Set home screen mode (0=Clock, 1=PC Monitor, 2=Auto 5m, 3=Auto 10m)
                if (length < 4) return false;
                uint8_t hm = data[3] <= 3 ? data[3] : 0;
                kb_config.home_mode = hm;
                display_set_home_mode(hm);
                kb_config_save();
                return true;
            }
            case 0xFE: { // Jump to bootloader after reply is sent
                defer_exec(150, do_bootloader_jump_cb, NULL);
                return true;
            }
            default:
                return false;
        }
    }
    return false;
}

static bool weather_hid_handle(uint8_t *data, uint8_t length) {
    if (length < 7 || data[0] != RTC_SET_VALUE || data[1] != WEATHER_CHANNEL || data[2] != 0x01) {
        return false;
    }
    bool valid = (data[3] != 0);
    int8_t temp_c = (int8_t)data[4];
    uint8_t cond_type = data[6];
    char cond_str[25];
    uint8_t max_len = length > 7 ? (uint8_t)(length - 7) : 0;
    if (max_len > 24) max_len = 24;
    memcpy(cond_str, &data[7], max_len);
    cond_str[max_len] = '\0';
    display_set_weather(valid, temp_c, cond_type, cond_str);
    return true;
}

static inline bool rtc_is_set_time_cmd(const uint8_t *data, uint8_t length) {
    return length >= 10 && data[0] == RTC_SET_VALUE &&
           data[1] == RTC_CHANNEL && data[2] == RTC_SET_TIME;
}

static bool sys_hid_handle(uint8_t *data, uint8_t length) {
    if (length < 5 || data[0] != RTC_SET_VALUE || data[1] != SYS_CHANNEL) return false;
    if (data[2] == 0x01 && length >= 10) {
        display_set_sys_stats(data[3], data[4], data[5], data[6], data[7], data[8], data[9]);
        return true;
    }
    if (data[2] == 0x02 && length >= 5) {
        display_show_volume_osd(data[3], data[4] != 0);
        return true;
    }
    return false;
}

#if defined(VIA_ENABLE)

extern void ak_canvas_hid_packet(const uint8_t *data, uint8_t length);

// Bypass VIA reply echo for high-speed streaming media chunks (0x7E fast art, MC_TITLE, MC_ARTIST, MC_ART) and live sys/volume packets
bool via_command_kb(uint8_t *data, uint8_t length) {
    if (length >= 4 && data[0] == 0x7E) {
        media_hid_art_fast(data + 1, (uint8_t)(length - 1));
        return true;
    }
    if (length >= 2 && data[0] == 0x7D) {
        ak_canvas_hid_packet(data, length);
        return true;
    }
    if (length >= 3 && data[0] == RTC_SET_VALUE && data[1] == MEDIA_CHANNEL &&
        (data[2] == 0x02 || data[2] == 0x03 || data[2] == 0x04)) {
        media_hid_command(data, length);
        return true;
    }
    if (sys_hid_handle(data, length)) {
        return true;
    }
    return false;
}

// Per-key overrides are volatile. The host stores profiles without EEPROM wear.
static uint8_t paint_rgb[RGB_MATRIX_LED_COUNT][3];
static bool paint_mask[RGB_MATRIX_LED_COUNT];
extern void ak_preview_fx(uint8_t mode, uint8_t count);
extern void ak_mirror_weather(uint8_t *data);
extern void ak_mirror_poll(uint8_t *data);
extern void ak_canvas_status(uint8_t *d, uint8_t wireless_mode_arg, uint8_t home_mode_arg,
                             uint8_t weather_fx_arg, uint8_t weather_fx_count_arg,
                             bool caps_lock, bool no_gui);

bool rgb_matrix_indicators_advanced_kb(uint8_t first, uint8_t end) {
    if (!rgb_matrix_indicators_advanced_user(first,end)) return false;
    uint8_t v = rgb_matrix_get_val();
    for (uint8_t i=first; i<end && i<RGB_MATRIX_LED_COUNT; i++) {
        if (!paint_mask[i]) continue;
        const uint8_t *rgb = paint_rgb[i];
        rgb_matrix_set_color(i, ((uint16_t)rgb[0]*(v+1))>>8,
                                ((uint16_t)rgb[1]*(v+1))>>8,
                                ((uint16_t)rgb[2]*(v+1))>>8);
    }
    return true;
}

static bool studio_command(uint8_t *d, uint8_t length) {
    if (length!=32 || d[1]!=0x15) return false;
    if (d[0]==8 && d[2]==1) {
        d[3]='A'; d[4]='K'; d[5]=1; d[6]=RGB_MATRIX_LED_COUNT; d[7]=1; d[8]=2;
        return true;
    }
    if (d[0]==8 && d[2]==6) {
        bool caps = (wireless_mode == WL_MODE_USB)
                        ? host_keyboard_led_state().caps_lock
                        : ((ch582_get_host_leds() & 0x02) != 0);
        ak_canvas_status(d, wireless_mode, kb_config.home_mode,
                         kb_config.weather_fx, kb_config.weather_fx_count,
                         caps, keymap_config.no_gui);
        return true;
    }
    if (d[0]==7 && d[2]==5 && d[3]<=3 && d[4]>=1 && d[4]<=30) {
        ak_preview_fx(d[3],d[4]);
        return true;
    }
    if (d[0]==8 && d[2]==4) {
        ak_mirror_weather(d);
        return true;
    }
    if (d[0]==8 && d[2]==3) {
        ak_mirror_poll(d);
        return true;
    }
    if (d[0]!=7 || d[2]!=2 || d[3]>7) return false;
    if (!d[3]) memset(paint_mask,0,sizeof(paint_mask));
    for (uint8_t j=0;j<d[3];j++) {
        const uint8_t *item = d+4+4*j;
        uint8_t index = item[0]&127;
        if (index>=RGB_MATRIX_LED_COUNT) return false;
        paint_mask[index] = !(item[0]&128);
        memcpy(paint_rgb[index],item+1,3);
    }
    return true;
}

// VIA owns raw_hid_receive() and dispatches custom-value commands here. VIA echoes
// the buffer back itself -- do NOT call raw_hid_send().
void via_custom_value_command_kb(uint8_t *data, uint8_t length) {
    if (studio_command(data,length)) return;
    if (rtc_is_set_time_cmd(data, length)) {
        rtc_apply_bytes(&data[3]); // leave data[0] = SET_VALUE -> "handled"
        return;
    }
    if (kb_cfg_handle(data, length)) {
        return;
    }
    if (weather_hid_handle(data, length)) {
        return;
    }
    if (length >= 2 && data[0] == RTC_SET_VALUE && data[1] == MEDIA_CHANNEL) {
        media_hid_command(data, length);   // now-playing state (channel 0x12)
        return;
    }
    data[0] = RTC_UNHANDLED;
}

#else // no VIA: handle the same packet directly and echo it back like VIA would.

void raw_hid_receive(uint8_t *data, uint8_t length) {
    if (rtc_is_set_time_cmd(data, length)) {
        rtc_apply_bytes(&data[3]);
    } else if (kb_cfg_handle(data, length)) {
        // handled
    } else if (weather_hid_handle(data, length)) {
        // handled
    } else if (length >= 2 && data[0] == RTC_SET_VALUE && data[1] == MEDIA_CHANNEL) {
        media_hid_command(data, length);   // now-playing state (channel 0x12)
    } else {
        data[0] = RTC_UNHANDLED;
    }
    raw_hid_send(data, length);
}

#endif


static void update_leds(void) {
    bool chg = (kb_config.flags & KBF_CHARGING_LED) && !gpio_read_pin(CHARGE_CHRG_PIN);
    static bool last_chg = false;
    if (chg != last_chg) {
        gpio_write_pin(LED_CHARGING_PIN, chg);
        last_chg = chg;
    }

    // Windows Lock LED: mirrors the GUI-lock flag.
    static bool last_winlock = false;
    bool winlock = keymap_config.no_gui;
    if (winlock != last_winlock) {
        gpio_write_pin(LED_WINLOCK_PIN, winlock);
        last_winlock = winlock;
    }
}

__attribute__((weak)) void display_housekeeping_task(void) {}
__attribute__((weak)) void display_fx_tick(void) {}

// Blank the LCD and RGB matrix independently on configurable inactivity timers
// or USB host suspend, and wake cleanly on any key/encoder activity.
static void kb_sleep_task(void) {
    static bool lcd_asleep = false;
    static bool rgb_asleep = false;

    bool host_suspended = (connection_get_host() == CONNECTION_HOST_USB) &&
                          (USB_DRIVER.state == USB_SUSPENDED);
    uint32_t elapsed = last_input_activity_elapsed();

    bool want_lcd_sleep = host_suspended ||
                          (kb_config.lcd_sleep_min > 0 && elapsed >= (uint32_t)kb_config.lcd_sleep_min * 60000u);
    bool want_rgb_sleep = host_suspended ||
                          (kb_config.rgb_sleep_min > 0 && elapsed >= (uint32_t)kb_config.rgb_sleep_min * 60000u);

    if (want_lcd_sleep && !lcd_asleep) {
        lcd_asleep = true;
        display_enter_sleep();
    } else if (!want_lcd_sleep && lcd_asleep) {
        lcd_asleep = false;
        display_exit_sleep();
        if (kb_config.flags & KBF_SCREEN_OFF) display_set_power(false);
    }

    if (want_rgb_sleep && !rgb_asleep) {
        rgb_asleep = true;
        rgb_matrix_set_suspend_state(true);
    } else if (!want_rgb_sleep && rgb_asleep) {
        rgb_asleep = false;
        rgb_matrix_set_suspend_state(false);
    }
}

void housekeeping_task_kb(void) {

    // Throttle sleep/LEDs/RTC to 10 Hz
    static uint32_t last_t = 0;
    if (timer_elapsed32(last_t) >= 100) {
        last_t = timer_read32();

        kb_sleep_task();                  // idle-sleep (B) + USB-suspend (A)
        update_leds();
        rtc_task();
    }

    // Run display housekeeping at 50 Hz (20 ms) or immediately when media batch commits
    static uint32_t last_disp_t = 0;
    if ((media_is_dirty_peek() && !media_is_updating()) || timer_elapsed32(last_disp_t) >= 20) {
        last_disp_t = timer_read32();
        display_housekeeping_task();
    } else {
        // Ultra-light time-sliced particle step (<0.25 ms, self-throttled per drop)
        display_fx_tick();
    }

    // Chain the user hook
    housekeeping_task_user();
}
