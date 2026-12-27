// Runtime-configurable global symmetric defer debounce driver for AK820 Pro.
// SPDX-License-Identifier: GPL-2.0-or-later

#include "debounce.h"
#include "timer.h"
#include "ak820pro.h"
#include <string.h>

void debounce_init(void) {}

bool debounce(matrix_row_t raw[], matrix_row_t cooked[], bool changed) {
    uint8_t ms = ak820_get_debounce_ms();
    size_t matrix_size = MATRIX_ROWS_PER_HAND * sizeof(matrix_row_t);

    if (ms == 0) {
        if (memcmp(cooked, raw, matrix_size) != 0) {
            memcpy(cooked, raw, matrix_size);
            return true;
        }
        return false;
    }

    static fast_timer_t debouncing_time;
    static bool         debouncing     = false;
    bool                cooked_changed = false;

    if (changed) {
        debouncing      = true;
        debouncing_time = timer_read_fast();
    } else if (debouncing && timer_elapsed_fast(debouncing_time) >= ms) {
        if (memcmp(cooked, raw, matrix_size) != 0) {
            memcpy(cooked, raw, matrix_size);
            cooked_changed = true;
        }
        debouncing = false;
    }

    return cooked_changed;
}
