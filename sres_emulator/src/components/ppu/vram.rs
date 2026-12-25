//! 64 KiB word VRAM (`Vram`). `VMAIN` sets increment 1/32/128 and after-low vs after-high; remapping bits log error and are ignored.
use bitcode::Decode;
use bitcode::Encode;
use intbits::Bits;

use crate::common::address::AddressU15;
use crate::common::uint::U16Ext;

#[derive(Encode, Decode)]
pub struct Vram {
    memory: Vec<u16>,
    current_addr: AddressU15,
    read_latch: bool,
    increment_mode: bool,
    increment_amount: u16,
}

pub const VRAM_SIZE: usize = 0x8000;

impl Vram {
    #[allow(clippy::new_without_default)]
    pub fn new() -> Self {
        Self {
            memory: vec![0; VRAM_SIZE],
            current_addr: AddressU15::new(0),
            read_latch: false,
            increment_mode: false,
            increment_amount: 1,
        }
    }

    /// Register 2115: VMAIN - Video port control
    /// 7  bit  0
    /// ---- ----
    /// M... RRII
    /// |    ||||
    /// |    ||++- Address increment amount:
    /// |    ||     0: Increment by 1 word
    /// |    ||     1: Increment by 32 words
    /// |    ||     2: Increment by 128 words
    /// |    ||     3: Increment by 128 words
    /// |    ++--- Address remapping: (VMADD -> Internal)
    /// |           0: None
    /// |           1: Remap rrrrrrrr YYYccccc -> rrrrrrrr cccccYYY (2bpp)
    /// |           2: Remap rrrrrrrY YYcccccP -> rrrrrrrc ccccPYYY (4bpp)
    /// |           3: Remap rrrrrrYY YcccccPP -> rrrrrrcc cccPPYYY (8bpp)
    /// +--------- Address increment mode:
    ///             0: Increment after writing $2118 or reading $2139
    ///             1: Increment after writing $2119 or reading $213A
    pub fn write_vmain(&mut self, value: u8) {
        self.increment_mode = value.bit(7);
        match value.bits(0..=1) {
            0 => self.increment_amount = 1,
            1 => self.increment_amount = 32,
            2 => self.increment_amount = 128,
            3 => self.increment_amount = 128,
            _ => unreachable!(),
        }
        match value.bits(2..=3) {
            0 => (),
            1 => log::error!("Address remapping: 2bpp"),
            2 => log::error!("Address remapping: 4bpp"),
            3 => log::error!("Address remapping: 8bpp"),
            _ => unreachable!(),
        }
    }

    /// Register 2116: VMADDL - VRAM word address low
    pub fn write_vmaddl(&mut self, value: u8) {
        self.current_addr.set_low_byte(value);
        self.read_latch = true;
    }

    /// Register 2117: VMADDH - VRAM word address high
    pub fn write_vmaddh(&mut self, value: u8) {
        self.current_addr.set_high_byte(value.bits(0..=6));
        self.read_latch = true;
    }

    /// Register 2118: VMDATAL - VRAM data write low
    pub fn write_vmdatal(&mut self, value: u8) {
        self.memory[usize::from(self.current_addr)].set_low_byte(value);
        if !self.increment_mode {
            self.current_addr = self.current_addr + self.increment_amount;
        }
    }

    /// Register 2119: VMDATAH - VRAM data write high
    pub fn write_vmdatah(&mut self, value: u8) {
        self.memory[usize::from(self.current_addr)].set_high_byte(value);
        if self.increment_mode {
            self.current_addr = self.current_addr + self.increment_amount;
        }
    }

    /// Register 2139: VMDATALREAD - VRAM data read low
    pub fn read_vmdatalread(&mut self) -> u8 {
        let value = self.peek_vmdatalread();
        if !self.increment_mode {
            if self.read_latch {
                self.read_latch = false;
            } else {
                self.current_addr = self.current_addr + self.increment_amount;
            }
        }
        value
    }

    pub fn peek_vmdatalread(&self) -> u8 {
        self.memory[usize::from(self.current_addr)].low_byte()
    }

    /// Register 213A: VMDATAHREAD - VRAM data read high
    pub fn read_vmdatahread(&mut self) -> u8 {
        let value = self.peek_vmdatahread();
        if self.increment_mode {
            if self.read_latch {
                self.read_latch = false;
            } else {
                self.current_addr = self.current_addr + self.increment_amount;
            }
        }
        value
    }

    pub fn peek_vmdatahread(&self) -> u8 {
        self.memory[usize::from(self.current_addr)].high_byte()
    }
}

impl std::ops::Index<AddressU15> for Vram {
    type Output = u16;

    fn index(&self, index: AddressU15) -> &Self::Output {
        &self.memory[usize::from(index) & 0x7FFF]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn vram_size_and_bit15_masking() {
        let mut vram = Vram::new();
        assert_eq!(vram.memory.len(), VRAM_SIZE);

        vram.write_vmain(0x80);
        vram.write_vmaddl(0xFF);
        vram.write_vmaddh(0xFF);
        vram.write_vmdatal(0x34);
        vram.write_vmdatah(0x12);

        assert_eq!(vram[AddressU15::new(0x7FFF)], 0x1234);
        assert_eq!(vram[AddressU15::new(0xFFFF)], 0x1234);
        assert_eq!(vram[AddressU15::new(0x8000)], vram[AddressU15::new(0x0000)]);
    }

    #[test]
    fn vmain_increment_modes_and_amounts_on_write() {
        let mut vram = Vram::new();

        // M=0 (increment after low write $2118), step=1
        vram.write_vmain(0x00);
        vram.write_vmaddl(0x10);
        vram.write_vmaddh(0x00);
        vram.write_vmdatah(0xAA); // does not increment
        vram.write_vmdatal(0xBB); // increments 0x10 -> 0x11
        vram.write_vmdatal(0xCC); // writes 0x11 low, increments 0x11 -> 0x12
        assert_eq!(vram[AddressU15::new(0x0010)], 0xAABB);
        assert_eq!(vram[AddressU15::new(0x0011)], 0x00CC);

        // M=1 (increment after high write $2119), step=32
        vram.write_vmain(0x81);
        vram.write_vmaddl(0x00);
        vram.write_vmaddh(0x01); // addr = 0x0100
        vram.write_vmdatal(0x11);
        vram.write_vmdatah(0x22); // increments to 0x0120
        vram.write_vmdatal(0x33);
        vram.write_vmdatah(0x44); // increments to 0x0140
        assert_eq!(vram[AddressU15::new(0x0100)], 0x2211);
        assert_eq!(vram[AddressU15::new(0x0120)], 0x4433);

        // Step=128 for both bits 0..=1 == 2 and == 3
        for vmain in [0x82u8, 0x83u8] {
            vram.write_vmain(vmain);
            vram.write_vmaddl(0x00);
            vram.write_vmaddh(0x02); // addr = 0x0200
            vram.write_vmdatal(0x55);
            vram.write_vmdatah(0x66); // increments to 0x0280
            vram.write_vmdatal(0x77);
            vram.write_vmdatah(0x88);
            assert_eq!(vram[AddressU15::new(0x0200)], 0x6655);
            assert_eq!(vram[AddressU15::new(0x0280)], 0x8877);
        }
    }

    #[test]
    fn vram_read_latch_and_wraparound() {
        let mut vram = Vram::new();
        // Write 2 words at 0x7FFF and 0x0000 (wrapping across 15-bit boundary).
        vram.write_vmain(0x80); // M=1, step=1
        vram.write_vmaddl(0xFF);
        vram.write_vmaddh(0x7F);
        vram.write_vmdatal(0x12);
        vram.write_vmdatah(0x34); // wraps to 0x0000
        vram.write_vmdatal(0x56);
        vram.write_vmdatah(0x78);
        assert_eq!(vram[AddressU15::new(0x7FFF)], 0x3412);
        assert_eq!(vram[AddressU15::new(0x0000)], 0x7856);

        // Setting VMADD sets read_latch so the first triggered read does not increment.
        vram.write_vmain(0x80); // M=1: increment on $213A
        vram.write_vmaddl(0xFF);
        vram.write_vmaddh(0x7F);
        assert_eq!(vram.read_vmdatalread(), 0x12);
        assert_eq!(vram.read_vmdatahread(), 0x34); // consumes latch, stays at 0x7FFF
        assert_eq!(vram.read_vmdatalread(), 0x12);
        assert_eq!(vram.read_vmdatahread(), 0x34); // increments to 0x0000
        assert_eq!(vram.read_vmdatalread(), 0x56);
        assert_eq!(vram.read_vmdatahread(), 0x78);

        // M=0: latch and increment on $2139 instead of $213A.
        vram.write_vmain(0x00);
        vram.write_vmaddl(0xFF);
        vram.write_vmaddh(0x7F);
        assert_eq!(vram.read_vmdatahread(), 0x34); // does not consume latch
        assert_eq!(vram.read_vmdatalread(), 0x12); // consumes latch, stays at 0x7FFF
        assert_eq!(vram.read_vmdatalread(), 0x12); // increments to 0x0000
        assert_eq!(vram.read_vmdatalread(), 0x56);
    }
}
