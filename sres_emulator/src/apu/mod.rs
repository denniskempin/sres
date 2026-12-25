//! APU integration layer: `Apu` clocks `Spc700<ApuBus>` and fills `AudioBuffer`.
//! `update_clock` runs `catch_up_and_promote_channel_out` (SPC catch-up, then deferred CPUIO promotion).
mod apu_bus;
mod test;
mod timers;

use log::debug;
use log::error;

use self::apu_bus::ApuBus;
pub use self::apu_bus::ApuBusEvent;
use crate::common::address::AddressU24;
use crate::common::bus::BusDeviceU24;
use crate::common::clock::ClockInfo;
use crate::common::debug_events::DebugEventCollectorRef;
use crate::components::s_dsp::SDspDebug;
use crate::components::spc700::Spc700;
use crate::components::spc700::Spc700Event;

// SNES APU sample rate is 32kHz
pub const APU_SAMPLE_RATE: u32 = 32000;
// Master clock frequency is ~21.47 MHz
pub const MASTER_CLOCK_FREQUENCY: u64 = 21477272;
// Number of master clock cycles per audio sample
pub const CYCLES_PER_SAMPLE: u64 = MASTER_CLOCK_FREQUENCY / APU_SAMPLE_RATE as u64;

// Maximum audio buffer size (about 1 second at 32kHz)
pub const MAX_AUDIO_BUFFER_SIZE: usize = 32000;

// Roughly 2 frames worth of audio samples, so we should rarely exceed this.
pub const AUDIO_BUFFER_CAPACITY: usize = 1024;

pub struct Apu {
    pub spc700: Spc700<ApuBus>,
    /// Audio sample buffer that grows as samples are generated
    sample_buffer: AudioBuffer,
    /// Last master clock cycle when a sample was generated
    last_sample_cycle: u64,
}

impl Apu {
    pub fn new(
        apu_bus_collector: DebugEventCollectorRef<ApuBusEvent>,
        dsp_collector: DebugEventCollectorRef<()>,
        spc700_collector: DebugEventCollectorRef<Spc700Event>,
    ) -> Self {
        Self {
            spc700: Spc700::new(
                ApuBus::with_dsp_collector(apu_bus_collector, dsp_collector),
                spc700_collector,
            ),
            sample_buffer: AudioBuffer::new(),
            last_sample_cycle: 0,
        }
    }

    pub fn debug(&self) -> ApuDebug<'_> {
        ApuDebug(self)
    }

    /// Swap the current audio sample buffer with a provided buffer
    /// This avoids copying samples by exchanging buffers directly
    pub fn swap_audio_buffer(&mut self, buffer: &mut AudioBuffer) {
        self.sample_buffer.swap(buffer);
    }

    pub fn sample_buffer_size(&self) -> usize {
        self.sample_buffer.len()
    }

    // Generate a single audio sample
    pub fn generate_sample(&mut self) -> i16 {
        let memory = &self.spc700.bus.ram;
        self.spc700.bus.dsp.generate_sample(memory)
    }

    /// Register 2140..2144: APUION - APU IO Channels
    fn write_apuio(&mut self, addr: AddressU24, value: u8) {
        let channel_id = (addr.offset - 0x2140) as usize % 4;
        self.spc700.bus.channel_in[channel_id] = value;
        debug!("APUIO[{:04X}] = {:02X}", addr.offset, value);
    }

    fn peek_apuio(&self, addr: AddressU24) -> u8 {
        let channel_id = (addr.offset - 0x2140) as usize % 4;
        self.spc700.bus.channel_out[channel_id]
    }

    fn read_apuio(&mut self, addr: AddressU24) -> u8 {
        let channel_id = (addr.offset - 0x2140) as usize % 4;
        let value = self.spc700.bus.channel_out[channel_id];
        debug!("APUIO[{:04X}] reads {:02X}", addr.offset, value);
        value
    }

    /// Advance the SPC700 to the master clock, then reveal deferred CPUIO out-port writes.
    fn catch_up_and_promote_channel_out(&mut self, master_clock: u64) {
        let exposed_spc_cycle = self.spc700.catch_up_to_master_clock(master_clock);
        self.spc700.bus.promote_channel_out(exposed_spc_cycle);
    }

    fn update_clock(&mut self, new_clock: ClockInfo) {
        while new_clock.master_clock - self.last_sample_cycle >= CYCLES_PER_SAMPLE {
            self.last_sample_cycle += CYCLES_PER_SAMPLE;
            self.catch_up_and_promote_channel_out(self.last_sample_cycle);

            let sample = self.generate_sample();

            // Add sample to buffer, dropping oldest samples if buffer gets too large
            if self.sample_buffer.len() >= MAX_AUDIO_BUFFER_SIZE {
                error!("APU audio buffer overflow - dropping samples");
                self.sample_buffer.clear();
            }
            self.sample_buffer.push_sample(sample);
        }
        self.catch_up_and_promote_channel_out(new_clock.master_clock);
    }

    fn reset(&mut self) {
        self.last_sample_cycle = 0;
        self.sample_buffer.clear();
        self.spc700.reset();
    }
}

impl BusDeviceU24 for Apu {
    const NAME: &'static str = "APU";

    fn read(&mut self, addr: AddressU24) -> u8 {
        self.read_apuio(addr)
    }

    fn peek(&self, addr: AddressU24) -> Option<u8> {
        Some(self.peek_apuio(addr))
    }

    fn write(&mut self, addr: AddressU24, value: u8) {
        self.write_apuio(addr, value)
    }

    fn update_clock(&mut self, new_clock: ClockInfo) {
        self.update_clock(new_clock)
    }

    fn reset(&mut self) {
        self.reset()
    }
}

pub struct ApuDebug<'a>(&'a Apu);

impl<'a> ApuDebug<'a> {
    pub fn dsp(&'a self) -> SDspDebug<'a> {
        self.0.spc700.bus.dsp.debug()
    }

    pub fn ram(&self) -> &[u8] {
        &self.0.spc700.bus.ram
    }
}

/// A typed wrapper around Vec<i16> for audio samples with proper capacity management
#[derive(Default)]
pub struct AudioBuffer {
    samples: Vec<i16>,
}

impl AudioBuffer {
    /// Create a new AudioBuffer with the default capacity
    pub fn new() -> Self {
        Self {
            samples: Vec::with_capacity(AUDIO_BUFFER_CAPACITY),
        }
    }

    /// Add a single audio sample to the buffer
    pub fn push_sample(&mut self, sample: i16) {
        self.samples.push(sample);
    }

    /// Get the number of samples in the buffer
    pub fn len(&self) -> usize {
        self.samples.len()
    }

    /// Check if the buffer is empty
    pub fn is_empty(&self) -> bool {
        self.samples.is_empty()
    }

    /// Clear all samples from the buffer, keeping capacity
    pub fn clear(&mut self) {
        self.samples.clear();
    }

    /// Swap contents with another AudioBuffer
    pub fn swap(&mut self, other: &mut AudioBuffer) {
        std::mem::swap(&mut self.samples, &mut other.samples);
    }

    pub fn into_vec(self) -> Vec<i16> {
        self.samples
    }

    pub fn iter(&self) -> std::slice::Iter<'_, i16> {
        self.samples.iter()
    }
}

impl std::ops::Index<usize> for AudioBuffer {
    type Output = i16;

    fn index(&self, index: usize) -> &Self::Output {
        &self.samples[index]
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::common::debug_events::noop_collector;

    fn apu_with_delayed_volume_write() -> Apu {
        let mut apu = Apu::new(noop_collector(), noop_collector(), noop_collector());
        // Unmap IPL ROM so SPC700 executes our test program starting at $FFC0.
        apu.spc700.bus.control.0 = 0x00;

        // Configure voice 0 for constant noise output at fixed max gain, initially muted.
        apu.spc700.bus.dsp.write_register(0x00, 0x00); // V0VOLL = 0
        apu.spc700.bus.dsp.write_register(0x01, 0x00); // V0VOLR = 0
        apu.spc700.bus.dsp.write_register(0x05, 0x00); // V0ADSR1 = 0 (use GAIN)
        apu.spc700.bus.dsp.write_register(0x07, 0x7F); // V0GAIN = fixed 127
        apu.spc700.bus.dsp.write_register(0x3D, 0x01); // NON = voice 0 noise
        apu.spc700.bus.dsp.write_register(0x6C, 0x00); // FLG = noise frequency 0 (constant)

        // Program at $FFC0: 20 NOPs (~80 SPC cycles, >1 sample), then set V0VOLL = $7F, then loop.
        let mut pc = 0xFFC0usize;
        for _ in 0..20 {
            apu.spc700.bus.ram[pc] = 0x00; // NOP
            pc += 1;
        }
        let tail = [
            0x8F, 0x00, 0xF2, // MOV $F2, #$00 (DSPADDR = V0VOLL)
            0x8F, 0x7F, 0xF3, // MOV $F3, #$7F (DSPDATA = 127)
            0x2F, 0xFE, // BRA -2
        ];
        apu.spc700.bus.ram[pc..pc + tail.len()].copy_from_slice(&tail);
        apu
    }

    #[test]
    fn update_clock_catches_up_per_sample() {
        let mut batched = apu_with_delayed_volume_write();
        batched.update_clock(ClockInfo::from_master_clock(CYCLES_PER_SAMPLE * 4));
        let mut batched_buf = AudioBuffer::new();
        batched.swap_audio_buffer(&mut batched_buf);
        let batched_samples = batched_buf.into_vec();

        let mut stepped = apu_with_delayed_volume_write();
        for n in 1..=4 {
            stepped.update_clock(ClockInfo::from_master_clock(CYCLES_PER_SAMPLE * n));
        }
        let mut stepped_buf = AudioBuffer::new();
        stepped.swap_audio_buffer(&mut stepped_buf);
        let stepped_samples = stepped_buf.into_vec();

        assert_eq!(batched_samples.len(), 4);
        assert_eq!(batched_samples[0], 0);
        assert_ne!(batched_samples[3], 0);
        assert_eq!(batched_samples, stepped_samples);
    }

    #[test]
    fn sub_sample_and_exact_sample_boundaries() {
        use crate::components::spc700::Spc700Bus;

        let mut apu = Apu::new(noop_collector(), noop_collector(), noop_collector());
        let initial_spc_cycle = apu.spc700.bus.spc_cycle();

        // Advance just shy of one sample: SPC catches up, no sample emitted.
        apu.update_clock(ClockInfo::from_master_clock(CYCLES_PER_SAMPLE - 1));
        assert_eq!(apu.sample_buffer_size(), 0);
        assert!(apu.spc700.bus.spc_cycle() > initial_spc_cycle);

        // Reaching exact sample boundary emits 1 sample.
        apu.update_clock(ClockInfo::from_master_clock(CYCLES_PER_SAMPLE));
        assert_eq!(apu.sample_buffer_size(), 1);
    }

    #[test]
    fn audio_buffer_overflow_clears_and_keeps_new_sample() {
        let mut apu = Apu::new(noop_collector(), noop_collector(), noop_collector());
        for i in 0..MAX_AUDIO_BUFFER_SIZE {
            apu.sample_buffer.push_sample(i as i16);
        }
        assert_eq!(apu.sample_buffer_size(), MAX_AUDIO_BUFFER_SIZE);

        apu.update_clock(ClockInfo::from_master_clock(CYCLES_PER_SAMPLE));
        assert_eq!(apu.sample_buffer_size(), 1);
    }

    #[test]
    fn cpuio_write_is_deferred_until_update_clock_promotes() {
        let mut apu = Apu::new(noop_collector(), noop_collector(), noop_collector());
        apu.spc700.bus.control.0 = 0x00;

        // CPU writes to $2140..$2143 land in channel_in immediately (and mirror across $2140..$217F).
        apu.write(AddressU24::new(0, 0x2140), 0x11);
        apu.write(AddressU24::new(0, 0x2145), 0x22); // mirrors port 1
        assert_eq!(apu.spc700.bus.channel_in[0], 0x11);
        assert_eq!(apu.spc700.bus.channel_in[1], 0x22);

        // Program at $FFC0: MOV $F4, #$AA; BRA -2
        apu.spc700.bus.ram[0xFFC0..0xFFC5].copy_from_slice(&[0x8F, 0xAA, 0xF4, 0x2F, 0xFE]);

        // Direct SPC step buffers the $F4 write without promoting channel_out yet.
        apu.spc700.step();
        assert_eq!(apu.peek(AddressU24::new(0, 0x2140)), Some(0x00));
        assert_eq!(apu.read(AddressU24::new(0, 0x2140)), 0x00);

        // Advancing master clock via update_clock promotes the deferred write.
        apu.update_clock(ClockInfo::from_master_clock(200));
        assert_eq!(apu.peek(AddressU24::new(0, 0x2140)), Some(0xAA));
        assert_eq!(apu.read(AddressU24::new(0, 0x2140)), 0xAA);
    }

    #[test]
    fn reset_clears_sample_buffer_and_clock() {
        let mut apu = Apu::new(noop_collector(), noop_collector(), noop_collector());
        apu.update_clock(ClockInfo::from_master_clock(CYCLES_PER_SAMPLE * 3));
        assert_eq!(apu.sample_buffer_size(), 3);

        apu.reset();
        assert_eq!(apu.sample_buffer_size(), 0);
        assert_eq!(apu.last_sample_cycle, 0);

        apu.update_clock(ClockInfo::from_master_clock(CYCLES_PER_SAMPLE));
        assert_eq!(apu.sample_buffer_size(), 1);
    }

    #[test]
    fn audio_buffer_operations() {
        let mut a = AudioBuffer::new();
        assert!(a.is_empty());
        assert_eq!(a.len(), 0);

        a.push_sample(10);
        a.push_sample(-20);
        assert!(!a.is_empty());
        assert_eq!(a.len(), 2);
        assert_eq!(a[0], 10);
        assert_eq!(a[1], -20);
        assert_eq!(a.iter().copied().collect::<Vec<_>>(), vec![10, -20]);

        let mut b = AudioBuffer::new();
        b.push_sample(99);
        a.swap(&mut b);
        assert_eq!(a.into_vec(), vec![99]);

        b.clear();
        assert!(b.is_empty());
    }
}
