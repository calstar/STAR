/*
 * board_exti.c, the interrupt side of the IMU's timestamps, on a laptop: the
 * test plays the hardware (the HAL's EXTI callback at a set board time) and
 * the RTOS (every osThreadFlagsSet recorded).
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "board_exti.h"
#include "board_time.h"
#include "main.h"

#define CHECK(c)                                                    \
    do {                                                            \
        if (!(c)) {                                                 \
            fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #c); \
            exit(1);                                                \
        }                                                           \
    } while (0)

void HAL_GPIO_EXTI_Callback(uint16_t pin); /* board_exti.c's HAL override */

static uint32_t now_us;
uint32_t board_time_us(void) {
    return now_us;
}

static struct {
    osThreadId_t thread;
    uint32_t flags;
} posts[64];
static unsigned n_posts;
uint32_t osThreadFlagsSet(osThreadId_t thread, uint32_t flags) {
    CHECK(n_posts < 64);
    posts[n_posts].thread = thread;
    posts[n_posts].flags = flags;
    n_posts++;
    return flags;
}

static int sensors_task, radio_task; /* stand-ins for thread ids */

static void edge(uint16_t pin, uint32_t t) {
    now_us = t;
    HAL_GPIO_EXTI_Callback(pin);
}

static void test_plain_route_posts_every_edge_with_its_time(void) {
    n_posts = 0;
    CHECK(board_exti_route(RADIO_DIO1_Pin, &radio_task, 0x10));
    CHECK(board_exti_last_us(RADIO_DIO1_Pin) == 0);
    edge(RADIO_DIO1_Pin, 1234);
    edge(RADIO_DIO1_Pin, 5678);
    CHECK(n_posts == 2 && posts[1].thread == &radio_task &&
          posts[1].flags == 0x10);
    CHECK(board_exti_last_us(RADIO_DIO1_Pin) == 5678);
    /* Refused: a pin that is not an EXTI pin here, no thread, no flags. */
    CHECK(!board_exti_route(0x0100, &radio_task, 1));
    CHECK(!board_exti_route(IMU_INT1_Pin, NULL, 1));
    CHECK(!board_exti_route(IMU_INT1_Pin, &sensors_task, 0));
    CHECK(board_exti_last_us(0x0100) == 0);
    edge(0x0100, 99); /* an unknown line: ignored, nothing posted */
    CHECK(n_posts == 2);
}

/* The IMU: a ring of 8 times, a wake every 3rd edge. Edge k's time is in
 * times[k & 7], count is k + 1, and the task is told at edges 3, 6, 9... */
static void test_ring_keeps_every_edge_and_wakes_every_nth(void) {
    static volatile uint32_t times[8];
    static volatile uint32_t count;
    memset((void*)times, 0, sizeof times);
    count = 0;
    n_posts = 0;
    CHECK(board_exti_ring(IMU_INT1_Pin, times, 7, &count, 3));
    CHECK(board_exti_route(IMU_INT1_Pin, &sensors_task, 0x01));
    for (uint32_t k = 0; k < 20; ++k) {
        edge(IMU_INT1_Pin, 1000 + 150 * k);
        CHECK(count == k + 1);
        CHECK(times[k & 7] == 1000 + 150 * k); /* (order not checkable here) */
        CHECK(n_posts == (k + 1) / 3);
    }
    CHECK(posts[0].thread == &sensors_task && posts[0].flags == 0x01);
    /* The newest 8 edges are all there, the older ones overwritten. */
    for (uint32_t k = 12; k < 20; ++k)
        CHECK(times[k & 7] == 1000 + 150 * k);
    CHECK(board_exti_last_us(IMU_INT1_Pin) == 1000 + 150 * 19);
    /* Another pin is not affected by the IMU's ring. */
    uint32_t before = count;
    edge(ACCEL_INT_1_Pin, 7);
    CHECK(count == before && board_exti_last_us(ACCEL_INT_1_Pin) == 7);
}

/* Re-pointed (a new arming, another batch size): the new ring and count
 * from then on, and the counter wraps without losing the batch rhythm. */
static void test_ring_can_be_replaced_and_its_count_wraps(void) {
    static volatile uint32_t a[4], b[16];
    static volatile uint32_t ca, cb;
    ca = 0;
    CHECK(board_exti_ring(IMU_INT1_Pin, a, 3, &ca, 1));
    edge(IMU_INT1_Pin, 1);
    CHECK(ca == 1 && a[0] == 1);
    cb = 0xFFFFFFFEU; /* two edges before it wraps */
    n_posts = 0;
    CHECK(board_exti_ring(IMU_INT1_Pin, b, 15, &cb, 2));
    edge(IMU_INT1_Pin, 2);
    edge(IMU_INT1_Pin, 3);
    edge(IMU_INT1_Pin, 4);
    CHECK(ca == 1 && a[1] == 0); /* the old ring is left alone */
    CHECK(cb == 1);              /* wrapped */
    CHECK(b[0xE] == 2 && b[0xF] == 3 && b[0] == 4);
    CHECK(n_posts == 1); /* the 2nd of every 2: at count 0 (2^32) */
    /* every = 0 means every edge; a mask that is not 2^n - 1 is refused. */
    CHECK(board_exti_ring(IMU_INT1_Pin, b, 15, &cb, 0));
    n_posts = 0;
    edge(IMU_INT1_Pin, 5);
    CHECK(n_posts == 1);
    CHECK(!board_exti_ring(IMU_INT1_Pin, b, 6, &cb, 1));
    CHECK(!board_exti_ring(IMU_INT1_Pin, NULL, 15, &cb, 1));
    CHECK(!board_exti_ring(IMU_INT1_Pin, b, 15, NULL, 1));
    CHECK(!board_exti_ring(0x0100, b, 15, &cb, 1));
}

int main(void) {
    test_plain_route_posts_every_edge_with_its_time();
    test_ring_keeps_every_edge_and_wakes_every_nth();
    test_ring_can_be_replaced_and_its_count_wraps();
    puts("test_board_exti: all passed");
    return 0;
}
