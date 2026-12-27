// SPDX-License-Identifier: GPL-2.0-or-later
// Replay the panel's drawing commands instead of allocating a second 32 KiB frame.
// Both QMK Raw HID and display updates run in the keyboard task.
#define MIRROR_CAPACITY 1024
static uint8_t mirror_queue[MIRROR_CAPACITY];
static uint16_t mirror_head, mirror_count;
static uint32_t mirror_tick;
static bool mirror_open, mirror_reset, mirror_overflow;

static void mirror_bytes(const uint8_t *p, uint16_t n) {
    if (!mirror_open || mirror_overflow) return;
    if (timer_elapsed32(mirror_tick) > 2000) {
        mirror_open = false;
        return;
    }
    if (n > MIRROR_CAPACITY - mirror_count) {
        mirror_overflow = true;
        return;
    }
    while (n--) {
        mirror_queue[(mirror_head + mirror_count++) % MIRROR_CAPACITY] = *p++;
    }
}

#define MIRROR(...) do { if (mirror_open) { const uint8_t event[] = {__VA_ARGS__}; mirror_bytes(event, sizeof(event)); } } while (0)

void ak_mirror_poll(uint8_t *data) {
    if (data[3] || !mirror_open || mirror_overflow || timer_elapsed32(mirror_tick)>2000) {
        mirror_head = mirror_count = 0;
        mirror_reset = true;
        mirror_overflow = false;
    }
    mirror_open = true;
    mirror_tick = timer_read32();
    data[3] = (display_powered && !display_paused) | (mirror_reset ? 2 : 0);
    uint8_t n = mirror_count > 27 ? 27 : mirror_count;
    data[4] = n | (mirror_count > n ? 128 : 0);
    for (uint8_t i=0; i<n; ++i) {
        data[5+i] = mirror_queue[mirror_head];
        mirror_head = (mirror_head+1) % MIRROR_CAPACITY;
    }
    mirror_count -= n;
}

static void mirror_text(uint8_t x,uint8_t y,uint8_t font,const char *str,
                        uint8_t h,uint8_t s,uint8_t v,uint8_t bg) {
    if (!mirror_open) return;
    uint8_t n = strlen(str);
    MIRROR(2,x,y,font,h,s,v,bg,n);
    mirror_bytes((const uint8_t *)str,n);
}

static void panel_rect(painter_device_t dev,uint16_t x,uint16_t y,uint16_t r,uint16_t b,
                       uint8_t h,uint8_t s,uint8_t v,bool fill) {
    MIRROR(1,x,y,r,b,h,s,v,fill);
    qp_rect(dev,x,y,r,b,h,s,v,fill);
}
static void panel_text(painter_device_t dev,uint16_t x,uint16_t y,painter_font_handle_t font,
                       const char *str,uint8_t h,uint8_t s,uint8_t v,uint8_t bh,uint8_t bs,uint8_t bv) {
    mirror_text(x,y,font==qp_font,str,h,s,v,bv);
    qp_drawtext_recolor(dev,x,y,font,str,h,s,v,bh,bs,bv);
}
static void panel_image(painter_device_t dev,uint16_t x,uint16_t y,painter_image_handle_t img) {
    uint8_t id = img==qp_fedora_logo ? 0 : img==qp_mac_logo ? 1 : img==qp_usb_logo ? 2 : img==qp_bt_logo ? 3 : 4;
    MIRROR(3,x,y,id);
    qp_drawimage(dev,x,y,img);
}
#define qp_rect panel_rect
#define qp_drawimage panel_image
#define qp_drawtext_recolor panel_text
#define qp_drawtext(d,x,y,f,t) panel_text(d,x,y,f,t,0,0,255,0,0,0)
