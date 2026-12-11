//! What a receiver board hears from the rocket (PROTOCOL.md §8): each radio
//! frame comes over USB as RADIO_RX. Layouts are the firmware's
//! `src/app/status_report.h`; `tests/usb_frame.rs` holds the two together.

use crate::protocol::Rd;

/// One radio frame the receiver heard.
#[derive(Clone, Debug, PartialEq)]
pub struct RadioRx {
    pub ty: u8,
    pub seq: u16,
    pub rssi_dbm: f64,
    pub snr_db: f64,
    pub payload: Vec<u8>,
}

pub mod frame_type {
    pub const HEARTBEAT: u8 = 0x01;
    pub const STATUS: u8 = 0x03;
    pub const ARM: u8 = 0x10;
    pub const UNARM: u8 = 0x11;
    /// The unpacked 57 B v1, retired by the firmware; still read in old recordings.
    pub const TELEMETRY_V1: u8 = 0x20;
    /// The packed 44 B frame (status_report.h).
    pub const TELEMETRY: u8 = 0x21;
}

impl RadioRx {
    /// The RADIO_RX payload this came from (the radio log stores it).
    pub fn pack(&self) -> Vec<u8> {
        let mut v = vec![self.ty];
        v.extend(self.seq.to_le_bytes());
        v.extend(((self.rssi_dbm * 2.0).round() as i16).to_le_bytes());
        v.extend(((self.snr_db * 4.0).round() as i16).to_le_bytes());
        v.push(self.payload.len() as u8);
        v.extend(&self.payload);
        v
    }

    /// RADIO_RX: u8 type, u16 seq, i16 rssi_x2, i16 snr_x4, u8 len, payload.
    pub fn unpack(b: &[u8]) -> Result<Self, String> {
        let mut r = Rd::new(b);
        let (ty, seq, rssi, snr, len) = (r.u8()?, r.u16()?, r.i16()?, r.i16()?, r.u8()?);
        let payload = r.take(len as usize)?.to_vec();
        Ok(Self { ty, seq, rssi_dbm: rssi as f64 / 2.0, snr_db: snr as f64 / 4.0, payload })
    }
}

/// Heartbeat (0x01): the rocket's Idle beacon.
#[derive(Clone, Debug, PartialEq)]
pub struct Heartbeat {
    pub state: u8,
    pub battery_mv: u16,
    pub uptime_s: u32,
}

impl Heartbeat {
    pub fn unpack(b: &[u8]) -> Result<Self, String> {
        let mut r = Rd::new(b);
        let h = Self { state: r.u8()?, battery_mv: r.u16()?, uptime_s: r.u32()? };
        if b.len() != 7 {
            return Err(format!("heartbeat is {} B, not 7", b.len()));
        }
        Ok(h)
    }
}

pub const ADC_NAMES: [&str; 7] = ["VBAT", "EXT_SENSE_1", "PYRO_1_CONT", "PYRO_2_CONT", "EXT_SENSE_2", "ALT_CURR", "CURR"];

/// Status (0x03, 45 B): every ADC count and each chip's check, after each heartbeat.
#[derive(Clone, Debug, PartialEq)]
pub struct Status {
    pub state: u8,
    pub uptime_ms: u32,
    pub heartbeat: u32,
    pub adc: [u16; 7],
    pub battery_mv: u16,
    pub on_usb: bool,
    /// Bit i: chip i was checked now; clear: its boot result.
    pub live_mask: u8,
    /// (self_test result, value read back) per chip, self-test order.
    pub chips: [(u8, u8); 8],
    pub radio_device_errors: u16,
}

impl Status {
    pub const SIZE: usize = 45;

    pub fn unpack(b: &[u8]) -> Result<Self, String> {
        if b.len() != Self::SIZE {
            return Err(format!("status is {} B, not {}", b.len(), Self::SIZE));
        }
        let mut r = Rd::new(b);
        let (state, uptime_ms, heartbeat) = (r.u8()?, r.u32()?, r.u32()?);
        let mut adc = [0u16; 7];
        for a in &mut adc {
            *a = r.u16()?;
        }
        let (battery_mv, flags, live_mask) = (r.u16()?, r.u8()?, r.u8()?);
        let mut chips = [(0u8, 0u8); 8];
        for c in &mut chips {
            *c = (r.u8()?, r.u8()?);
        }
        Ok(Self { state, uptime_ms, heartbeat, adc, battery_mv, on_usb: flags & 1 != 0, live_mask, chips, radio_device_errors: r.u16()? })
    }
}

/// Telemetry: the latest of each sensor once armed. The three sensor readings
/// are held as records.h records, so they decode like any other sample:
/// the packed frame (0x21) carries no sensor timestamps or temperatures, and
/// they are rebuilt with the frame's uptime and a temperature of 0.
#[derive(Clone, Debug, PartialEq)]
pub struct Telemetry {
    pub state: u8,
    /// What the rocket's detector has seen this arming (recorded only):
    /// [DETECTED_LAUNCH], [DETECTED_APOGEE], [DETECTED_LANDING]. Packed frame only.
    pub detected: u8,
    pub uptime_ms: u32,
    /// Bits: IMU, high-g, baro, GNSS new since the last frame.
    pub fresh: u8,
    pub imu: Vec<u8>,
    pub highg: Vec<u8>,
    pub baro: Vec<u8>,
    pub lat_e7: i32,
    pub lon_e7: i32,
    pub hmsl_mm: i32,
    pub fix_type: u8,
    pub num_sv: u8,
    /// North, east, down, mm/s (0.1 m/s steps). Packed frame only.
    pub vel_ned_mms: Option<[i32; 3]>,
    /// Horizontal and vertical accuracy estimates, mm (0.5 m steps, 127.5 m = "or worse").
    pub acc_mm: Option<(u32, u32)>,
}

pub const FRESH_IMU: u8 = 1;
pub const FRESH_HIGHG: u8 = 2;
pub const FRESH_BARO: u8 = 4;
pub const FRESH_GNSS: u8 = 8;

/// Bits of `detected`: the top three bits of the frame's state byte
/// (status_report.h TELEMETRY_SEEN_*).
pub const DETECTED_LAUNCH: u8 = 1;
pub const DETECTED_APOGEE: u8 = 2;
pub const DETECTED_LANDING: u8 = 4;
pub const DETECTED_NAMES: [(u8, &str); 3] = [(DETECTED_LAUNCH, "Launch"), (DETECTED_APOGEE, "Apogee"), (DETECTED_LANDING, "Landing")];

/// Packed telemetry, as status_report.h writes it (`telemetry_pack`).
#[derive(Clone, Debug, PartialEq, Default)]
pub struct TelemetryFields {
    pub state: u8,
    pub detected: u8,
    pub uptime_ms: u32,
    pub fresh: u8,
    pub fix_type: u8,
    pub accel: [i16; 3],
    pub gyro: [i16; 3],
    pub highg: [i8; 3],
    pub pressure_pa: i32,
    pub lat_e7: i32,
    pub lon_e7: i32,
    pub hmsl_mm: i32,
    pub vel_ned_mms: [i32; 3],
    pub hacc_mm: u32,
    pub vacc_mm: u32,
    pub num_sv: u8,
}

fn div_round(x: i64, d: i64) -> i64 {
    if x >= 0 {
        (x + d / 2) / d
    } else {
        -((-x + d / 2) / d)
    }
}

impl TelemetryFields {
    /// The firmware's quantisation, for the simulated rocket and tests.
    pub fn pack(&self) -> Vec<u8> {
        let mut v = vec![(self.state & 0x1F) | (self.detected & 0x07) << 5];
        v.extend(self.uptime_ms.to_le_bytes());
        v.push((self.fresh & 0x0F) | (self.fix_type.min(15) << 4));
        for x in self.accel.iter().chain(&self.gyro) {
            v.extend(x.to_le_bytes());
        }
        v.extend(self.highg.map(|x| x as u8));
        v.extend(&(self.pressure_pa.clamp(0, 0xFF_FFFF) as u32).to_le_bytes()[..3]);
        v.extend(self.lat_e7.to_le_bytes());
        v.extend(self.lon_e7.to_le_bytes());
        v.extend(&(div_round(self.hmsl_mm as i64, 100).clamp(-0x80_0000, 0x7F_FFFF) as i32).to_le_bytes()[..3]);
        for x in self.vel_ned_mms {
            v.extend((div_round(x as i64, 100).clamp(i16::MIN as i64, i16::MAX as i64) as i16).to_le_bytes());
        }
        for a in [self.hacc_mm, self.vacc_mm] {
            v.push(div_round(a as i64, 500).clamp(0, 255) as u8);
        }
        v.push(self.num_sv);
        v
    }
}

impl Telemetry {
    pub const SIZE_V1: usize = 57;
    pub const SIZE: usize = 44;

    /// By frame type: [frame_type::TELEMETRY] (packed) or [frame_type::TELEMETRY_V1].
    pub fn unpack(ty: u8, b: &[u8]) -> Result<Self, String> {
        if ty == frame_type::TELEMETRY_V1 {
            return Self::unpack_v1(b);
        }
        if b.len() != Self::SIZE {
            return Err(format!("telemetry is {} B, not {}", b.len(), Self::SIZE));
        }
        let mut r = Rd::new(b);
        let (state_byte, uptime_ms, flags) = (r.u8()?, r.u32()?, r.u8()?);
        let (state, detected) = (state_byte & 0x1F, state_byte >> 5);
        let mut i16s = [0i16; 6];
        for x in &mut i16s {
            *x = r.i16()?;
        }
        let hg = r.take(3)?;
        let highg = [hg[0] as i8, hg[1] as i8, hg[2] as i8];
        let p = r.take(3)?;
        let pressure_pa = i32::from_le_bytes([p[0], p[1], p[2], 0]);
        let (lat_e7, lon_e7) = (r.u32()? as i32, r.u32()? as i32);
        let h = r.take(3)?;
        let hmsl_dm = i32::from_le_bytes([h[0], h[1], h[2], 0]) << 8 >> 8;
        let vel = [r.i16()? as i32 * 100, r.i16()? as i32 * 100, r.i16()? as i32 * 100];
        let (hacc, vacc) = (r.u8()? as u32 * 500, r.u8()? as u32 * 500);
        let num_sv = r.u8()?;
        let t_us = uptime_ms.wrapping_mul(1000);
        Ok(Self {
            state,
            detected,
            uptime_ms,
            fresh: flags & 0x0F,
            imu: crate::records::pack_imu(t_us, 0, [i16s[3], i16s[4], i16s[5]], [i16s[0], i16s[1], i16s[2]]),
            highg: crate::records::pack_highg(t_us, highg),
            baro: crate::records::pack_baro(t_us, 0, pressure_pa),
            lat_e7,
            lon_e7,
            hmsl_mm: hmsl_dm * 100,
            fix_type: flags >> 4,
            num_sv,
            vel_ned_mms: Some(vel),
            acc_mm: Some((hacc, vacc)),
        })
    }

    fn unpack_v1(b: &[u8]) -> Result<Self, String> {
        if b.len() != Self::SIZE_V1 {
            return Err(format!("telemetry v1 is {} B, not {}", b.len(), Self::SIZE_V1));
        }
        let mut r = Rd::new(b);
        let (state, uptime_ms, fresh) = (r.u8()?, r.u32()?, r.u8()?);
        let (imu, highg, baro) = (r.take(18)?.to_vec(), r.take(7)?.to_vec(), r.take(12)?.to_vec());
        let (lat_e7, lon_e7, hmsl_mm) = (r.u32()? as i32, r.u32()? as i32, r.u32()? as i32);
        Ok(Self {
            state,
            detected: 0,
            uptime_ms,
            fresh,
            imu,
            highg,
            baro,
            lat_e7,
            lon_e7,
            hmsl_mm,
            fix_type: r.u8()?,
            num_sv: r.u8()?,
            vel_ned_mms: None,
            acc_mm: None,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn packed_telemetry_round_trips_at_the_firmwares_resolution() {
        let f = TelemetryFields {
            state: 2,
            detected: 0,
            uptime_ms: 1000,
            fresh: FRESH_IMU | FRESH_GNSS,
            fix_type: 3,
            accel: [0, 0, 2048],
            gyro: [-300, 0, 0],
            highg: [-3, 0, 1],
            pressure_pa: 101_325,
            lat_e7: -123_456_789,
            lon_e7: 1_234_567_890,
            hmsl_mm: 150_049,
            vel_ned_mms: [12_345, 9_000_000, -12_350],
            hacc_mm: 1240,
            vacc_mm: 999_999,
            num_sv: 11,
        };
        let b = f.pack();
        assert_eq!(b.len(), Telemetry::SIZE);
        // The same bytes test_status_report.c checks on the firmware's side.
        assert_eq!((b[5], b[10], b[11], b[18]), (0x39, 0x00, 0x08, 0xFD));
        assert_eq!((&b[21..24], &b[32..35], &b[41..44]), (&[0xCD, 0x8B, 0x01][..], &[0xDC, 0x05, 0x00][..], &[2, 255, 11][..]));
        let t = Telemetry::unpack(frame_type::TELEMETRY, &b).unwrap();
        assert_eq!((t.state, t.uptime_ms, t.fresh, t.fix_type, t.num_sv), (2, 1000, 0x09, 3, 11));
        assert_eq!((t.lat_e7, t.lon_e7, t.hmsl_mm), (-123_456_789, 1_234_567_890, 150_000));
        assert_eq!(t.vel_ned_mms, Some([12_300, 3_276_700, -12_400]));
        assert_eq!(t.acc_mm, Some((1000, 127_500)));
        assert_eq!(i16::from_le_bytes([t.imu[16], t.imu[17]]), 2048, "rec_imu_t accel z");
        assert_eq!(i16::from_le_bytes([t.imu[6], t.imu[7]]), -300, "rec_imu_t gyro x");
        assert_eq!(t.highg[4] as i8, -3);
        assert_eq!(i32::from_le_bytes(t.baro[8..12].try_into().unwrap()), 101_325);
        assert_eq!(t.detected, 0);
        // Detected events ride in the state byte's top bits (test_status_report.c too).
        let seen = TelemetryFields { detected: DETECTED_LAUNCH | DETECTED_APOGEE, ..f.clone() };
        let b = seen.pack();
        assert_eq!(b[0], 2 | 0x03 << 5);
        let t = Telemetry::unpack(frame_type::TELEMETRY, &b).unwrap();
        assert_eq!((t.state, t.detected), (2, DETECTED_LAUNCH | DETECTED_APOGEE));
        let below = TelemetryFields { hmsl_mm: -2500, ..f };
        assert_eq!(Telemetry::unpack(frame_type::TELEMETRY, &below.pack()).unwrap().hmsl_mm, -2500);
        assert!(Telemetry::unpack(frame_type::TELEMETRY, &b[..43]).is_err());
    }
}
