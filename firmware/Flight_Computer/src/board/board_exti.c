#include "board_exti.h"

#include <stddef.h>

#include "board_time.h"
#include "main.h"

typedef struct {
    uint16_t pin;
    osThreadId_t volatile thread;
    uint32_t volatile flags;
    uint32_t volatile last_us;
    uint32_t volatile* ring; /* board_exti_ring, or NULL */
    uint32_t volatile* count;
    uint32_t mask, every;
} route_t;

static route_t routes[] = {
    {IMU_INT1_Pin, NULL, 0, 0, NULL, NULL, 0, 1},
    {ACCEL_INT_1_Pin, NULL, 0, 0, NULL, NULL, 0, 1},
    {RADIO_DIO1_Pin, NULL, 0, 0, NULL, NULL, 0, 1},
    {ETH_INT_Pin, NULL, 0, 0, NULL, NULL, 0, 1},
};

static route_t* find(uint16_t pin) {
    for (unsigned i = 0; i < sizeof(routes) / sizeof(routes[0]); ++i) {
        if (routes[i].pin == pin) {
            return &routes[i];
        }
    }
    return NULL;
}

bool board_exti_route(uint16_t pin, osThreadId_t thread, uint32_t flags) {
    route_t* r = find(pin);
    if (!r || !thread || !flags) {
        return false;
    }
    r->flags = flags;
    r->thread = thread; /* last: the ISR reads thread, then flags */
    return true;
}

bool board_exti_ring(uint16_t pin, volatile uint32_t* times, uint32_t mask,
                     volatile uint32_t* count, uint32_t every) {
    route_t* r = find(pin);
    if (!r || !times || !count || (mask & (mask + 1U)) != 0U) {
        return false;
    }
    r->ring = NULL; /* the ISR sees no ring while it changes */
    r->every = every ? every : 1U;
    r->mask = mask;
    r->count = count;
    r->ring = times;
    return true;
}

uint32_t board_exti_last_us(uint16_t pin) {
    route_t* r = find(pin);
    return r ? r->last_us : 0U;
}

/* HAL weak override, called from each EXTIx_IRQHandler. */
void HAL_GPIO_EXTI_Callback(uint16_t pin) {
    route_t* r = find(pin);
    if (!r) {
        return;
    }
    uint32_t t = board_time_us();
    r->last_us = t;
    uint32_t volatile* ring = r->ring;
    bool post = true;
    if (ring) {
        uint32_t k = *r->count;
        ring[k & r->mask] = t;
        *r->count = k + 1U; /* after the time: a reader never sees it early */
        post = (k + 1U) % r->every == 0U;
    }
    osThreadId_t thread = r->thread;
    if (thread && post) {
        (void)osThreadFlagsSet(thread, r->flags); /* ISR-safe */
    }
}
