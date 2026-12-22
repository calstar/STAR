// Tests for the SX1262 receive path, run against a pretend chip.
#include <string.h>

#include "fake_chip.h"
#include "unity.h"

// Build the code under test.
#include "../../../src/chips/sx1262.cpp"

using namespace radio_link;

static FakeChip chip;

void setUp(void) {
    chip.reset();
}
void tearDown(void) {
}

// The UN_ARM frame from the message-format examples.
static const uint8_t kFrame[7] = {0x01, 0x11, 0x05, 0x00, 0x00, 0xBE, 0x3D};

static void test_no_flags_returns_no_data(void) {
    Sx1262 radio(chip);
    uint8_t buf[16];
    uint8_t len = 0xAB;
    TEST_ASSERT_EQUAL(RadioStatus::NoData, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT8(0xAB, len);  // len is left alone on NoData
    // Only the "what happened?" question was asked.
    TEST_ASSERT_EQUAL_UINT(1, chip.commands_logged());
    TEST_ASSERT_EQUAL_HEX8(kOpGetIrqStatus, chip.command_at(0));
}

static void test_packet_is_read_with_the_right_bytes_and_length(void) {
    Sx1262 radio(chip);
    chip.packet_arrives(kFrame, sizeof kFrame, 0);
    uint8_t buf[16];
    uint8_t len = 0;
    TEST_ASSERT_EQUAL(RadioStatus::Ok, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT8(sizeof kFrame, len);
    TEST_ASSERT_EQUAL_HEX8_ARRAY(kFrame, buf, sizeof kFrame);
}

static void test_the_four_exchanges_happen_in_order(void) {
    Sx1262 radio(chip);
    chip.packet_arrives(kFrame, sizeof kFrame, 0);
    uint8_t buf[16];
    uint8_t len = 0;
    TEST_ASSERT_EQUAL(RadioStatus::Ok, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT(4, chip.commands_logged());
    TEST_ASSERT_EQUAL_HEX8(kOpGetIrqStatus, chip.command_at(0));
    TEST_ASSERT_EQUAL_HEX8(kOpGetRxBufferStatus, chip.command_at(1));
    TEST_ASSERT_EQUAL_HEX8(kOpReadBuffer, chip.command_at(2));
    TEST_ASSERT_EQUAL_HEX8(kOpClearIrqStatus, chip.command_at(3));
}

static void test_start_position_in_the_chip_buffer_is_used(void) {
    Sx1262 radio(chip);
    chip.packet_arrives(kFrame, sizeof kFrame, 200);  // not at position 0
    uint8_t buf[16];
    uint8_t len = 0;
    TEST_ASSERT_EQUAL(RadioStatus::Ok, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_HEX8_ARRAY(kFrame, buf, sizeof kFrame);
}

static void test_packet_flag_is_cleared_after_reading(void) {
    Sx1262 radio(chip);
    chip.packet_arrives(kFrame, sizeof kFrame, 0);
    uint8_t buf[16];
    uint8_t len = 0;
    TEST_ASSERT_EQUAL(RadioStatus::Ok, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_HEX16(0, chip.irq());
    // The packet is used up, so the next call finds nothing.
    TEST_ASSERT_EQUAL(RadioStatus::NoData, radio.receive(buf, sizeof buf, len));
}

static void test_arriving_sees_a_packet_in_flight_only(void) {
    Sx1262 radio(chip);
    bool yes = true;
    TEST_ASSERT_TRUE(radio.arriving(yes));
    TEST_ASSERT_FALSE(yes);  // nothing
    chip.set_irq(kIrqPreambleDetected);
    TEST_ASSERT_TRUE(radio.arriving(yes));
    TEST_ASSERT_TRUE(yes);  // a preamble: hold the send
    chip.set_irq(kIrqPreambleDetected | kIrqHeaderValid);
    TEST_ASSERT_TRUE(radio.arriving(yes));
    TEST_ASSERT_TRUE(yes);
    TEST_ASSERT_TRUE(radio.forget_arrival());
    TEST_ASSERT_EQUAL_HEX16(0, chip.irq());
    // Already here (RxDone): sending no longer cuts anything off.
    chip.packet_arrives(kFrame, sizeof kFrame, 0);
    chip.set_irq(chip.irq() | kIrqPreambleDetected | kIrqHeaderValid);
    TEST_ASSERT_TRUE(radio.arriving(yes));
    TEST_ASSERT_FALSE(yes);
    // Taking the packet clears its arrival flags too.
    uint8_t buf[16];
    uint8_t len = 0;
    TEST_ASSERT_EQUAL(RadioStatus::Ok, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_HEX16(0, chip.irq());
}

static void test_biggest_packet_255_bytes_is_read_whole(void) {
    Sx1262 radio(chip);
    uint8_t big[255];
    for (unsigned i = 0; i < sizeof big; i++) {
        big[i] = static_cast<uint8_t>(i * 7 + 1);
    }
    chip.packet_arrives(big, sizeof big, 100);  // wraps past the buffer end
    uint8_t buf[255];
    uint8_t len = 0;
    TEST_ASSERT_EQUAL(RadioStatus::Ok, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT8(255, len);
    TEST_ASSERT_EQUAL_HEX8_ARRAY(big, buf, sizeof big);
}

static void test_packet_bigger_than_the_box_is_dropped(void) {
    Sx1262 radio(chip);
    chip.packet_arrives(kFrame, sizeof kFrame, 0);
    uint8_t small[4];
    uint8_t len = 0xAB;
    TEST_ASSERT_EQUAL(RadioStatus::ErrTooLong,
                      radio.receive(small, sizeof small, len));
    TEST_ASSERT_EQUAL_UINT8(0xAB, len);
    // We never read the bytes, and the flag was cleared.
    TEST_ASSERT_EQUAL_UINT(3, chip.commands_logged());
    TEST_ASSERT_EQUAL_HEX8(kOpClearIrqStatus, chip.command_at(2));
    TEST_ASSERT_EQUAL_HEX16(0, chip.irq());
    TEST_ASSERT_EQUAL(RadioStatus::NoData,
                      radio.receive(small, sizeof small, len));
}

static void test_radio_crc_error_drops_the_packet(void) {
    Sx1262 radio(chip);
    chip.packet_arrives(kFrame, sizeof kFrame, 0, kIrqCrcErr);
    uint8_t buf[16];
    uint8_t len = 0xAB;
    TEST_ASSERT_EQUAL(RadioStatus::NoData, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT8(0xAB, len);
    TEST_ASSERT_EQUAL_UINT(2, chip.commands_logged());  // asked, then cleared
    TEST_ASSERT_EQUAL_HEX16(0, chip.irq());
}

static void test_header_error_drops_the_packet(void) {
    Sx1262 radio(chip);
    chip.packet_arrives(kFrame, sizeof kFrame, 0, kIrqHeaderErr);
    uint8_t buf[16];
    uint8_t len = 0xAB;
    TEST_ASSERT_EQUAL(RadioStatus::NoData, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT(2, chip.commands_logged());
    TEST_ASSERT_EQUAL_HEX16(0, chip.irq());
}

static void test_zero_length_packet_is_dropped(void) {
    Sx1262 radio(chip);
    chip.set_irq(kIrqRxDone);  // "received", but the length stays 0
    uint8_t buf[16];
    uint8_t len = 0xAB;
    TEST_ASSERT_EQUAL(RadioStatus::NoData, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT8(0xAB, len);
    TEST_ASSERT_EQUAL_HEX16(0, chip.irq());
}

static void test_chip_stuck_busy_reports_not_found(void) {
    Sx1262 radio(chip);
    chip.packet_arrives(kFrame, sizeof kFrame, 0);
    chip.set_never_ready();
    uint8_t buf[16];
    uint8_t len = 0xAB;
    TEST_ASSERT_EQUAL(RadioStatus::ErrNotFound,
                      radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT(0, chip.transfers());  // we never spoke to it
    TEST_ASSERT_EQUAL_UINT8(0xAB, len);
}

static void test_busy_is_checked_before_every_exchange(void) {
    Sx1262 radio(chip);
    chip.packet_arrives(kFrame, sizeof kFrame, 0);
    uint8_t buf[16];
    uint8_t len = 0;
    TEST_ASSERT_EQUAL(RadioStatus::Ok, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT(chip.transfers(), chip.waits());
}

// No chip at all: MISO floats or is held at one level. Before the status
// check, 0x00 read as "no flags" and 0xFF as "header + CRC error", so a dead
// radio looked like a quiet one.
static void test_missing_chip_reading_zeros_reports_not_found(void) {
    Sx1262 radio(chip);
    chip.set_stuck(0x00);
    uint8_t buf[16];
    uint8_t len = 0;
    TEST_ASSERT_EQUAL(RadioStatus::ErrNotFound,
                      radio.receive(buf, sizeof buf, len));
}

static void test_missing_chip_reading_ones_reports_not_found(void) {
    Sx1262 radio(chip);
    chip.set_stuck(0xFF);
    uint8_t buf[16];
    uint8_t len = 0;
    TEST_ASSERT_EQUAL(RadioStatus::ErrNotFound,
                      radio.receive(buf, sizeof buf, len));
}

// A live chip reporting a failed command (mode RX, status 5 "failure to
// execute": 0x5A) is not treated as "no packet".
static void test_command_failure_status_reports_not_found(void) {
    Sx1262 radio(chip);
    chip.set_status(0x5A);
    uint8_t buf[16];
    uint8_t len = 0;
    TEST_ASSERT_EQUAL(RadioStatus::ErrNotFound,
                      radio.receive(buf, sizeof buf, len));
}

// A bad status in a later reply (GetRxBufferStatus) is caught too, and no
// packet is handed out.
static void test_bad_status_while_reading_a_packet_reports_not_found(void) {
    Sx1262 radio(chip);
    chip.packet_arrives(kFrame, sizeof kFrame, 0);
    chip.set_status(0x58);  // mode RX, status 4 "processing error"
    uint8_t buf[16];
    uint8_t len = 0xAB;
    TEST_ASSERT_EQUAL(RadioStatus::ErrNotFound,
                      radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT8(0xAB, len);
}

// SetRx with timeout 0xFFFFFF = continuous RX (datasheet pages 62 and 70).
static void test_start_rx_continuous_sends_setrx_ffffff(void) {
    Sx1262 radio(chip);
    TEST_ASSERT_TRUE(radio.start_rx_continuous());
    const uint8_t expected[4] = {0x82, 0xFF, 0xFF, 0xFF};
    TEST_ASSERT_EQUAL_UINT(4, chip.last_len());
    for (unsigned i = 0; i < 4; i++) {
        TEST_ASSERT_EQUAL_HEX8(expected[i], chip.last_byte(i));
    }
    TEST_ASSERT_EQUAL_UINT(1, chip.waits());  // BUSY checked first
}

static void test_start_rx_continuous_fails_when_busy_never_clears(void) {
    Sx1262 radio(chip);
    chip.set_never_ready();
    TEST_ASSERT_FALSE(radio.start_rx_continuous());
    TEST_ASSERT_EQUAL_UINT(0, chip.transfers());
}

static void test_damaged_packets_are_counted(void) {
    Sx1262 radio(chip);
    uint8_t buf[16];
    uint8_t len = 0;
    chip.set_irq(kIrqCrcErr);
    TEST_ASSERT_EQUAL(RadioStatus::NoData, radio.receive(buf, sizeof buf, len));
    chip.set_irq(kIrqHeaderErr);
    TEST_ASSERT_EQUAL(RadioStatus::NoData, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT32(2, radio.crc_errors());
    // A good packet does not count.
    chip.packet_arrives(kFrame, sizeof kFrame, 0);
    TEST_ASSERT_EQUAL(RadioStatus::Ok, radio.receive(buf, sizeof buf, len));
    TEST_ASSERT_EQUAL_UINT32(2, radio.crc_errors());
}

// GetPacketStatus: 0x14 then four NOPs; RSSI = -RssiPkt/2 dBm, SNR =
// SnrPkt/4 dB in two's complement (datasheet Rev 1.2, Table 13-80, p.96).
static void test_packet_status_sends_0x14_and_four_nops(void) {
    Sx1262 radio(chip);
    PacketStatus ps;
    TEST_ASSERT_TRUE(radio.packet_status(ps));
    TEST_ASSERT_EQUAL_UINT(1, chip.commands_logged());
    TEST_ASSERT_EQUAL_UINT(5, chip.last_len());
    TEST_ASSERT_EQUAL_HEX8(kOpGetPacketStatus, chip.last_byte(0));
    for (unsigned i = 1; i < 5; i++) {
        TEST_ASSERT_EQUAL_HEX8(0x00, chip.last_byte(i));
    }
}

static void test_packet_status_converts_rssi_and_negative_snr(void) {
    Sx1262 radio(chip);
    // RssiPkt 0xB5 = 181 -> -90.5 dBm; SnrPkt 0xEC = -20 -> -5 dB;
    // SignalRssiPkt 0xC8 = 200 -> -100 dBm.
    chip.set_packet_status(0xB5, 0xEC, 0xC8);
    PacketStatus ps;
    TEST_ASSERT_TRUE(radio.packet_status(ps));
    TEST_ASSERT_EQUAL_INT16(-181, ps.rssi_x2);
    TEST_ASSERT_EQUAL_INT8(-20, ps.snr_x4);
    TEST_ASSERT_EQUAL_INT16(-200, ps.signal_rssi_x2);
}

static void test_packet_status_positive_snr(void) {
    Sx1262 radio(chip);
    chip.set_packet_status(0x50, 0x28, 0x52);  // -40 dBm, +10 dB, -41 dBm
    PacketStatus ps;
    TEST_ASSERT_TRUE(radio.packet_status(ps));
    TEST_ASSERT_EQUAL_INT16(-80, ps.rssi_x2);
    TEST_ASSERT_EQUAL_INT8(40, ps.snr_x4);
    TEST_ASSERT_EQUAL_INT16(-82, ps.signal_rssi_x2);
}

static void test_packet_status_missing_chip_leaves_output_alone(void) {
    Sx1262 radio(chip);
    chip.set_stuck(0x00);
    PacketStatus ps = {7, 7, 7};
    TEST_ASSERT_FALSE(radio.packet_status(ps));
    TEST_ASSERT_EQUAL_INT16(7, ps.rssi_x2);
    TEST_ASSERT_EQUAL_INT8(7, ps.snr_x4);
}

static void test_packet_status_busy_never_clears(void) {
    Sx1262 radio(chip);
    chip.set_never_ready();
    PacketStatus ps;
    TEST_ASSERT_FALSE(radio.packet_status(ps));
    TEST_ASSERT_EQUAL_UINT(0, chip.transfers());
}

int main(void) {
    UNITY_BEGIN();
    RUN_TEST(test_no_flags_returns_no_data);
    RUN_TEST(test_packet_is_read_with_the_right_bytes_and_length);
    RUN_TEST(test_the_four_exchanges_happen_in_order);
    RUN_TEST(test_start_position_in_the_chip_buffer_is_used);
    RUN_TEST(test_packet_flag_is_cleared_after_reading);
    RUN_TEST(test_arriving_sees_a_packet_in_flight_only);
    RUN_TEST(test_biggest_packet_255_bytes_is_read_whole);
    RUN_TEST(test_packet_bigger_than_the_box_is_dropped);
    RUN_TEST(test_radio_crc_error_drops_the_packet);
    RUN_TEST(test_header_error_drops_the_packet);
    RUN_TEST(test_zero_length_packet_is_dropped);
    RUN_TEST(test_chip_stuck_busy_reports_not_found);
    RUN_TEST(test_busy_is_checked_before_every_exchange);
    RUN_TEST(test_missing_chip_reading_zeros_reports_not_found);
    RUN_TEST(test_missing_chip_reading_ones_reports_not_found);
    RUN_TEST(test_command_failure_status_reports_not_found);
    RUN_TEST(test_bad_status_while_reading_a_packet_reports_not_found);
    RUN_TEST(test_start_rx_continuous_sends_setrx_ffffff);
    RUN_TEST(test_start_rx_continuous_fails_when_busy_never_clears);
    RUN_TEST(test_damaged_packets_are_counted);
    RUN_TEST(test_packet_status_sends_0x14_and_four_nops);
    RUN_TEST(test_packet_status_converts_rssi_and_negative_snr);
    RUN_TEST(test_packet_status_positive_snr);
    RUN_TEST(test_packet_status_missing_chip_leaves_output_alone);
    RUN_TEST(test_packet_status_busy_never_clears);
    return UNITY_END();
}
