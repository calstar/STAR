/* Ethernet link test between two flight computers. Bench only, never flown.
 *
 * Both boards run the same code; only their address differs (eth_1 / eth_2 in
 * platformio.ini). Each one sends numbered 1472-byte UDP packets (the largest
 * that fits one Ethernet frame) to the other as fast as its W5500 takes them,
 * counts what arrives, and once a second prints over USB serial (any serial
 * monitor on the board's USB port) and over RTT (scripts/serial.sh, needs an
 * ST-Link):
 *
 *   eth1 = 192.168.50.1, sending to 192.168.50.2
 *    time | link      | size |  tx pkt | tx kbit/s |  rx pkt | rx kbit/s | lost
 * |  bad | no-reply
 *   ------+-----------+------+---------+-----------+---------+-----------+-------+------+---------
 *      1s | 100M full |  512 |     585 |      2396 |     580 |      2375 | 0 |
 * 0 |        0
 *
 * (the header repeats every 20 rows)
 *
 * Speed test (eth_speed_tx / eth_speed_rx): board 1 only sends, board 2 only
 * receives, cycling 64/128/256/512/1024/1472-byte packets for 5 s each; after
 * each size both print a line like
 *   =>  512-byte packets:  4812 kbit/s average over 5 s, 0 lost
 * The receiver's line is the real transfer speed.
 *
 *   link     what the W5500's PHY negotiated (PHYCFGR): up/down, 10M/100M,
 * half/full tx / rx  UDP payload this board sent / received in the last second
 *   lost     gaps in the other board's packet numbers (packets that never
 * arrived) bad      packets that arrived with any byte wrong (every byte is
 * checked) no-reply sends the W5500 gave up on (ARP or send timeout): the other
 * board is not answering
 *
 * One board's line covers both directions (its rx is the other board's tx), so
 * watching either board is enough.
 */
#ifdef BENCH_ETH

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "board.h"
#include "board_spi.h"
#include "cmsis_os2.h"
#include "rtt_log.h"
#include "usbd_cdc_if.h"
#include "w5500_udp.h"

enum { PORT = 5000 };

static w5500_udp_t chip;
static uint32_t deadline;
static uint8_t packet[W5500_MAX_DATAGRAM];

extern USBD_HandleTypeDef hUsbDeviceHS;

/* USB serial sends from the buffer after this returns, so wait (<= 50 ms) for
 * the previous line to finish before reusing it. No monitor open: dropped. */
static void usb_write(const char* s, uint32_t n) {
    static uint8_t out[160];
    USBD_CDC_HandleTypeDef* cdc = hUsbDeviceHS.pClassData;
    for (int i = 0; i < 50 && cdc && cdc->TxState; ++i)
        osDelay(1);
    if (!cdc || cdc->TxState)
        return;
    memcpy(out, s, n);
    (void)CDC_Transmit_HS(out, (uint16_t)n);
}

static void say(const char* fmt, ...) {
    char line[160];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    if (n <= 0)
        return;
    uint32_t len = n < (int)sizeof line ? (uint32_t)n : sizeof line - 1;
    (void)rtt_log_write(line, len);
    usb_write(line, len);
}

/* One W5500 SPI frame (same as daq_task.c's). */
static bool transfer(void* ctx, uint16_t address, uint8_t block, bool write,
                     uint8_t* bytes, uint16_t length) {
    (void)ctx;
    uint8_t hdr[3] = {(uint8_t)(address >> 8), (uint8_t)address,
                      (uint8_t)((block << 3) | (write ? 4U : 0U))};
    if (board_spi_lock(BOARD_SPI_ETH, deadline) != BOARD_SPI_OK)
        return false;
    board_spi_select(BOARD_SPI_ETH);
    board_spi_status_t st =
        board_spi_shift(BOARD_SPI_ETH, hdr, NULL, 3, deadline);
    if (st == BOARD_SPI_OK)
        st = board_spi_shift(BOARD_SPI_ETH, write ? bytes : NULL,
                             write ? NULL : bytes, length, deadline);
    board_spi_deselect(BOARD_SPI_ETH);
    board_spi_unlock(BOARD_SPI_ETH);
    return st == BOARD_SPI_OK;
}

#ifdef BENCH_ETH_SPEED
/* Speed test: board 1 only sends, board 2 only receives, so nothing competes
 * for either board's SPI bus. The sender steps through these packet sizes,
 * PHASE_S seconds each, and both boards print an average per size. */
static const uint16_t SIZES[] = {64, 128, 256, 512, 1024, W5500_MAX_DATAGRAM};
enum { PHASE_S = 5 };
#define SENDS(me) ((me) == 1)
#define RECEIVES(me) ((me) == 2)
#else
#define SENDS(me) 1
#define RECEIVES(me) 1
#endif

/* Average per packet size: when the size changes, print the one that ended. */
static void note(uint16_t size, uint32_t bytes, uint32_t lost) {
    static uint16_t phase_size;
    static uint32_t phase_bytes, phase_lost, phase_start;
    uint32_t now = board_now_ms();
    if (size != phase_size) {
        uint32_t ms = now - phase_start;
        if (phase_size && ms >= 1000U)
            say("  => %4u-byte packets: %5lu kbit/s average over %lu s, %lu "
                "lost\r\n",
                phase_size, (unsigned long)(8ULL * phase_bytes / ms),
                (unsigned long)(ms / 1000U), (unsigned long)phase_lost);
        phase_size = size;
        phase_bytes = phase_lost = 0;
        phase_start = now;
    }
    phase_bytes += bytes;
    phase_lost += lost;
}

static void eth_test_task(void* argument) {
    (void)argument;
    const uint8_t me = BENCH_ETH;
    const uint8_t other[4] = {192, 168, 50, me == 1 ? 2 : 1};
    const w5500_net_t net = {.mac = {0x02, 0, 0, 0, 0, me},
                             .ip = {192, 168, 50, me},
                             .subnet = {255, 255, 255, 0},
                             .port = PORT};
    bool opened = false, heard = false;
    uint16_t size = sizeof packet, rx_size = 0;
    uint32_t seq = 0, expect = 0;
    uint32_t tx = 0, rx = 0, tx_bytes = 0, rx_bytes = 0, lost = 0, bad = 0,
             no_reply = 0;
    uint32_t second = board_now_ms(), rows = 0;
    for (;;) {
        uint32_t now = board_now_ms();
        deadline = now + 20U;
        if (!opened) {
            opened =
                w5500_udp_open(&chip, (w5500_bus_t){transfer, NULL}, &net) == 1;
            if (!opened) {
                say("eth%u: W5500 not answering\r\n", me);
                osDelay(1000);
                continue;
            }
        }
        if (chip.sending && w5500_udp_sent(&chip) < 0)
            no_reply++; /* the W5500 gave up: no ARP reply or send timeout */
        if (SENDS(me) && !chip.sending && w5500_udp_link(&chip) == 1) {
            memcpy(packet, &seq, sizeof seq);
            for (uint16_t i = sizeof seq; i < size; ++i)
                packet[i] = (uint8_t)(seq + i); /* checked by the receiver */
            if (w5500_udp_send(&chip, other, PORT, packet, size) == 1) {
                seq++;
                tx++;
                tx_bytes += size;
                note(size, size, 0);
            }
        }
        uint8_t from[4];
        uint16_t port;
        size_t length;
        for (int i = 0; RECEIVES(me) && i < 4 &&
                        w5500_udp_receive(&chip, from, &port, packet,
                                          sizeof packet, &length) == 1;
             ++i) {
            uint32_t got, gap = 0;
            memcpy(&got, packet, sizeof got);
            for (size_t i = sizeof got; i < length; ++i)
                if (packet[i] != (uint8_t)(got + i)) {
                    bad++; /* a byte arrived wrong */
                    break;
                }
            if (heard && got > expect)
                gap = got - expect;
            expect = got + 1;
            heard = true;
            rx++;
            rx_bytes += (uint32_t)length;
            lost += gap;
            rx_size = (uint16_t)length;
            if (!SENDS(me)) /* speed test receiver: average per size */
                note(rx_size, rx_size, gap);
        }
        if (now - second >= 1000U) {
            uint8_t phy = 0; /* PHYCFGR: bit 0 link, bit 1 100M, bit 2 full */
            (void)transfer(NULL, 0x2E, 0, false, &phy, 1);
            char link[10] = "DOWN";
            if (phy & 1)
                snprintf(link, sizeof link, "%s %s", phy & 2 ? "100M" : "10M",
                         phy & 4 ? "full" : "half");
            if (rows % 20 == 0) {
                say("\r\neth%u = 192.168.50.%u, SPI %lu kHz, %s "
                    "192.168.50.%u\r\n",
                    me, me,
                    (unsigned long)(board_spi_clock_hz(BOARD_SPI_ETH) / 1000),
                    SENDS(me) && RECEIVES(me) ? "talking with"
                    : SENDS(me)               ? "sending to"
                                              : "receiving from",
                    other[3]);
                say(" time | link      | size |  tx pkt | tx kbit/s |  rx pkt "
                    "| rx kbit/s |  lost |  bad | no-reply\r\n");
                say("------+-----------+------+---------+-----------+--------"
                    "-+-----------+-------+------+---------\r\n");
            }
            rows++;
            say("%4lus | %-9s | %4u | %7lu | %9lu | %7lu | %9lu | %5lu | %4lu "
                "| "
                "%8lu\r\n",
                (unsigned long)rows, link, SENDS(me) ? size : rx_size,
                (unsigned long)tx, (unsigned long)(8UL * tx_bytes / 1000UL),
                (unsigned long)rx, (unsigned long)(8UL * rx_bytes / 1000UL),
                (unsigned long)lost, (unsigned long)bad,
                (unsigned long)no_reply);
            tx = rx = tx_bytes = rx_bytes = lost = bad = no_reply = 0;
            second = now;
#ifdef BENCH_ETH_SPEED
            size = SIZES[(rows / PHASE_S) % (sizeof SIZES / sizeof SIZES[0])];
#endif
        }
        osThreadYield();
    }
}

bool eth_test_start(void) {
    static const osThreadAttr_t attr = {
        .name = "eth_test",
        .stack_size = 1024,
        .priority = osPriorityLow,
    };
    rtt_log_init();
    return osThreadNew(eth_test_task, NULL, &attr) != NULL;
}

#endif /* BENCH_ETH */
