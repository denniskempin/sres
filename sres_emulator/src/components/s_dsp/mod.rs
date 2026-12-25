//! `SDsp`: register file, `Voice` array, `NoiseGenerator`, and mix.
//! Entry: `generate_sample`. KON `$4C` starts a voice; DIR `$5D`; FLG `$6C`.

mod brr;
mod pitch;
mod test;
mod voice;

use intbits::Bits;

pub use self::voice::AudioRingBuffer;
pub use self::voice::GainMode;
pub use self::voice::Voice;
pub use self::voice::OUTX_BUFFER_SIZE;
use crate::common::debug_events::noop_collector;
use crate::common::debug_events::DebugEventCollectorRef;
use crate::common::uint::U8Ext;
use crate::common::unimplemented::UnimplementedBehavior;

pub struct SDsp {
    raw: [u8; 128],
    voices: [Voice; 8],
    dir: u8,
    flg: Flg,
    noise_generator: NoiseGenerator,
    global_counter: u16,
    debug_event_collector: DebugEventCollectorRef<()>,
}

impl SDsp {
    pub fn new(debug_event_collector: DebugEventCollectorRef<()>) -> Self {
        Self {
            raw: [0; 128],
            voices: [
                Voice::default(),
                Voice::default(),
                Voice::default(),
                Voice::default(),
                Voice::default(),
                Voice::default(),
                Voice::default(),
                Voice::default(),
            ],
            dir: 0,
            flg: Flg::default(),
            noise_generator: NoiseGenerator::new(),
            global_counter: 0,
            debug_event_collector,
        }
    }

    pub fn reset(&mut self) {
        self.raw = [0; 128];
        self.voices = [
            Voice::default(),
            Voice::default(),
            Voice::default(),
            Voice::default(),
            Voice::default(),
            Voice::default(),
            Voice::default(),
            Voice::default(),
        ];
        self.dir = 0;
        self.flg = Flg::default();
        self.noise_generator = NoiseGenerator::new();
        self.global_counter = 0;
    }

    pub fn read_register(&self, reg: u8) -> u8 {
        // DSPADDR selects with bits 0–6 (128 registers). Values ≥128 must not
        // decode as a named register via nibble matching.
        match reg {
            0x5D => self.dir,
            0x6C => self.flg.0,
            0x00..=0x7F => match reg.low_nibble() {
                0x0..=0x9 => {
                    self.voices[reg.high_nibble() as usize].read_register(reg.low_nibble())
                }
                _ => self.raw[reg as usize],
            },
            _ => {
                self.debug_event_collector
                    .on_error(format!("unknown S-DSP register ${reg:02X}"));
                0
            }
        }
    }

    pub fn write_register(&mut self, reg: u8, value: u8) {
        // DSPADDR selects with bits 0–6 (128 registers). Values ≥128 must not
        // decode as a named register via nibble matching.
        match reg {
            0x5D => self.dir = value,
            0x6C => {
                self.flg = value.into();
                if self.flg.mute() {
                    self.debug_event_collector
                        .on_unimplemented(UnimplementedBehavior::DspFlgMute);
                }
                if self.flg.reset() {
                    self.debug_event_collector
                        .on_unimplemented(UnimplementedBehavior::DspFlgReset);
                }
            }
            0x0C | 0x1C => {
                self.debug_event_collector
                    .on_unimplemented(UnimplementedBehavior::DspMvol);
            }
            0x5C => {
                self.debug_event_collector
                    .on_unimplemented(UnimplementedBehavior::DspKoff);
            }
            0x7C => {
                self.debug_event_collector
                    .on_unimplemented(UnimplementedBehavior::DspEndx);
            }
            0x2D => {
                self.debug_event_collector
                    .on_unimplemented(UnimplementedBehavior::DspPmon);
                self.raw[reg as usize] = value;
            }
            0x0D | 0x2C | 0x3C | 0x4D | 0x6D | 0x7D | 0x0F | 0x1F | 0x2F | 0x3F | 0x4F | 0x5F
            | 0x6F | 0x7F => {
                self.debug_event_collector
                    .on_unimplemented(UnimplementedBehavior::DspEcho);
                self.raw[reg as usize] = value;
            }
            0x3D => self.raw[reg as usize] = value,
            0x4C => {
                for (idx, voice) in self.voices.iter_mut().enumerate() {
                    voice.trigger_on = value.bit(idx);
                }
            }
            0x1D => self.raw[reg as usize] = value,
            0x0A | 0x1A | 0x2A | 0x3A | 0x4A | 0x5A | 0x6A | 0x7A | 0x0B | 0x1B | 0x2B | 0x3B
            | 0x4B | 0x5B | 0x6B | 0x7B | 0x0E | 0x1E | 0x2E | 0x3E | 0x4E | 0x5E | 0x6E | 0x7E => {
                self.raw[reg as usize] = value;
            }
            0x00..=0x09
            | 0x10..=0x19
            | 0x20..=0x29
            | 0x30..=0x39
            | 0x40..=0x49
            | 0x50..=0x59
            | 0x60..=0x69
            | 0x70..=0x79 => {
                self.voices[reg.high_nibble() as usize].write_register(reg.low_nibble(), value)
            }
            _ => {
                self.debug_event_collector
                    .on_error(format!("unknown S-DSP register ${reg:02X}"));
            }
        }
    }

    pub fn generate_sample(&mut self, memory: &[u8]) -> i16 {
        // Get the current noise bits from the noise generator
        let noise_bits = self.noise_generator.generate(self.flg.noise_frequency());

        let directory_offset = (self.dir as usize) * 0x100;
        let noise_on = self.raw[0x3D]; // NON register
        let result = self
            .voices
            .iter_mut()
            .enumerate()
            .map(|(i, v)| {
                let use_noise = noise_on.bit(i);
                v.generate_sample_with_noise(
                    memory,
                    directory_offset,
                    use_noise,
                    noise_bits,
                    self.global_counter,
                )
            })
            .fold(0i16, |acc, x| acc.saturating_add(x));

        self.global_counter = self.global_counter.wrapping_add(1);
        result
    }

    pub fn debug(&self) -> SDspDebug<'_> {
        SDspDebug(self)
    }
}

impl Default for SDsp {
    fn default() -> Self {
        Self::new(noop_collector())
    }
}

pub struct SDspDebug<'a>(&'a SDsp);

impl SDspDebug<'_> {
    pub fn voice(&self, voice: usize) -> String {
        self.0.voices[voice].to_string()
    }

    pub fn voices(&self) -> &[Voice; 8] {
        &self.0.voices
    }

    pub fn sample_directory(&self) -> u8 {
        self.0.dir
    }

    pub fn flags(&self) -> Flg {
        self.0.flg
    }

    pub fn noise_enable(&self) -> u8 {
        self.0.raw[0x3D]
    }

    pub fn key_on(&self) -> u8 {
        self.0.raw[0x4C]
    }

    pub fn key_off(&self) -> u8 {
        self.0.raw[0x5C]
    }
}

// Flg register
// 7  bit  0
// ---- ----
// RMEN NNNN
// |||| ||||
// |||+-++++- Noise frequency (N)
// ||+------- Echo disable (E)
// |+-------- Mute all (M)
// +--------- Soft reset (R)
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Flg(pub u8);

impl Default for Flg {
    fn default() -> Self {
        // Hardware power-on/reset sets soft reset (bit 7), mute (bit 6), and echo disable (bit 5).
        Self(0xE0)
    }
}

impl Flg {
    /// Bit 7: Soft reset (R)
    pub fn reset(self) -> bool {
        self.0.bit(7)
    }

    /// Bit 6: Mute all voices (M)
    pub fn mute(self) -> bool {
        self.0.bit(6)
    }

    /// Bit 5: Echo disable (E)
    pub fn echo_disable(self) -> bool {
        self.0.bit(5)
    }

    /// Bits 0-4: Noise frequency (N)
    pub fn noise_frequency(self) -> u8 {
        self.0.bits(0..5)
    }
}

impl From<u8> for Flg {
    fn from(value: u8) -> Self {
        Self(value)
    }
}

/// Handles the SNES DSP white noise generation
struct NoiseGenerator {
    /// Current state of the noise generator shift register
    bits: u16,
    /// Counter for noise rate timing
    counter: u32,
}

impl NoiseGenerator {
    /// Creates a new noise generator with default state
    fn new() -> Self {
        Self {
            bits: 0x4000,
            counter: 0,
        }
    }

    /// Updates the noise generator state based on the given frequency setting
    /// Returns the current noise bits
    fn generate(&mut self, noise_frequency: u8) -> u16 {
        let noise_rate_divider = NOISE_RATE_DIVIDERS[noise_frequency as usize];
        if noise_rate_divider == 0 {
            return self.bits;
        }
        self.counter = self.counter.wrapping_add(1);
        // Only update noise when counter reaches the divider
        if self.counter >= noise_rate_divider {
            self.counter = 0;
            let noise_bit = self.bits.bit(14) ^ self.bits.bit(13);
            self.bits = (self.bits << 1).with_bit(0, noise_bit);
            if self.bits == 0 {
                self.bits = 1;
            }
        }
        self.bits
    }
}

/// Noise frequency divider values for 32kHz sample rate
/// Calculated as 32000/frequency, rounded to nearest integer
const NOISE_RATE_DIVIDERS: [u32; 32] = [
    0,    // $00: 0 Hz (Disabled)
    2000, // $01: 16 Hz (32000/16)
    1524, // $02: 21 Hz
    1280, // $03: 25 Hz
    1032, // $04: 31 Hz
    762,  // $05: 42 Hz
    640,  // $06: 50 Hz
    508,  // $07: 63 Hz
    386,  // $08: 83 Hz
    320,  // $09: 100 Hz
    256,  // $0A: 125 Hz
    192,  // $0B: 167 Hz
    160,  // $0C: 200 Hz
    128,  // $0D: 250 Hz
    96,   // $0E: 333 Hz
    80,   // $0F: 400 Hz
    64,   // $10: 500 Hz (32000/500)
    48,   // $11: 667 Hz
    40,   // $12: 800 Hz
    32,   // $13: 1.0 kHz
    25,   // $14: 1.3 kHz
    20,   // $15: 1.6 kHz
    16,   // $16: 2.0 kHz
    12,   // $17: 2.7 kHz
    10,   // $18: 3.2 kHz
    8,    // $19: 4.0 kHz
    6,    // $1A: 5.3 kHz
    5,    // $1B: 6.4 kHz
    4,    // $1C: 8.0 kHz
    3,    // $1D: 10.7 kHz
    2,    // $1E: 16.0 kHz
    1,    // $1F: 32.0 kHz
];
