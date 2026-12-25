//! `MultiplicationUnit`: hardware multiply/divide at `$4202–$4217`.
//! `$4203`/`$4206` compute immediately. Divisor 0 → quotient and remainder `0xFFFF`.
use crate::common::address::AddressU24;
use crate::common::uint::U16Ext;

pub struct MultiplicationUnit {
    pub mul_a: u8,
    pub mul_b: u8,
    pub mul_result: u16,
    pub dividend: u16,
    pub divisor: u8,
    pub div_result: u16,
}

impl MultiplicationUnit {
    pub fn new() -> MultiplicationUnit {
        MultiplicationUnit {
            mul_a: 0,
            mul_b: 0,
            mul_result: 0,
            dividend: 0,
            divisor: 0,
            div_result: 0,
        }
    }

    pub fn bus_peek(&self, addr: AddressU24) -> Option<u8> {
        match addr.offset {
            0x4214 => Some(self.peek_rddivl()),
            0x4215 => Some(self.peek_rddivh()),
            0x4216 => Some(self.peek_rdmpyl()),
            0x4217 => Some(self.peek_rdmpyh()),
            _ => unreachable!(),
        }
    }

    pub fn bus_read(&mut self, addr: AddressU24) -> u8 {
        match addr.offset {
            0x4214 => self.peek_rddivl(),
            0x4215 => self.peek_rddivh(),
            0x4216 => self.peek_rdmpyl(),
            0x4217 => self.peek_rdmpyh(),
            _ => unreachable!(),
        }
    }

    pub fn bus_write(&mut self, addr: AddressU24, value: u8) {
        match addr.offset {
            0x4202 => self.write_wrmpya(value),
            0x4203 => self.write_wrmpyb(value),
            0x4204 => self.write_wrdivl(value),
            0x4205 => self.write_wrdivh(value),
            0x4206 => self.write_wrdivb(value),
            _ => unreachable!(),
        }
    }

    ///   WRMPYA
    ///   $4202
    /// 7  bit  0
    /// ---- ----
    /// NNNN NNNN
    /// |||| ||||
    /// ++++-++++- First number to multiply (8-bit, unsigned)
    fn write_wrmpya(&mut self, value: u8) {
        self.mul_a = value;
    }

    ///   WRMPYB
    ///   $4203
    /// 7  bit  0
    /// ---- ----
    /// NNNN NNNN
    /// |||| ||||
    /// ++++-++++- Second number to multiply (8-bit unsigned)
    fn write_wrmpyb(&mut self, value: u8) {
        self.mul_b = value;
        self.mul_result = (self.mul_a as u16) * (self.mul_b as u16);
    }

    ///   RDMPYH      RDMPYL
    ///   $4217       $4216
    /// 7  bit  0   7  bit  0
    /// ---- ----   ---- ----
    /// HHHH HHHH   LLLL LLLL
    /// |||| ||||   |||| ||||
    /// ++++-++++---++++-++++- Multiplication result (16-bit unsigned)
    fn peek_rdmpyh(&self) -> u8 {
        self.mul_result.high_byte()
    }

    fn peek_rdmpyl(&self) -> u8 {
        self.mul_result.low_byte()
    }

    ///   WRDIVH      WRDIVL
    ///   $4205       $4204
    /// 7  bit  0   7  bit  0
    /// ---- ----   ---- ----
    /// HHHH HHHH   LLLL LLLL
    /// |||| ||||   |||| ||||
    /// ++++-++++---++++-++++- Dividend (16-bit unsigned)
    fn write_wrdivh(&mut self, value: u8) {
        self.dividend.set_high_byte(value);
    }

    fn write_wrdivl(&mut self, value: u8) {
        self.dividend.set_low_byte(value);
    }

    ///               WRDIVB
    ///               $4206
    ///             7  bit  0
    ///             ---- ----
    ///             NNNN NNNN
    ///             |||| ||||
    ///             ++++-++++- Divisor (8-bit unsigned)
    fn write_wrdivb(&mut self, value: u8) {
        self.divisor = value;
        if self.divisor == 0 {
            self.div_result = 0xffff;
            self.mul_result = 0xffff;
        } else {
            self.div_result = self.dividend / (self.divisor as u16);
            self.mul_result = self.dividend % (self.divisor as u16);
        }
    }

    ///   RDDIVH      RDDIVL
    ///   $4215       $4214
    /// 7  bit  0   7  bit  0
    /// ---- ----   ---- ----
    /// HHHH HHHH   LLLL LLLL
    /// |||| ||||   |||| ||||
    /// ++++-++++---++++-++++- Division result (16-bit unsigned)
    fn peek_rddivh(&self) -> u8 {
        self.div_result.high_byte()
    }
    fn peek_rddivl(&self) -> u8 {
        self.div_result.low_byte()
    }
}

impl Default for MultiplicationUnit {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read_u16(unit: &mut MultiplicationUnit, low: u16, high: u16) -> u16 {
        let lo = unit.bus_read(AddressU24::new(0, low));
        let hi = unit.bus_read(AddressU24::new(0, high));
        assert_eq!(unit.bus_peek(AddressU24::new(0, low)), Some(lo));
        assert_eq!(unit.bus_peek(AddressU24::new(0, high)), Some(hi));
        u16::from_le_bytes([lo, hi])
    }

    #[test]
    fn multiply_triggers_on_wrmpyb_and_handles_edge_cases() {
        let mut unit = MultiplicationUnit::new();

        // Writing WRMPYA alone does not compute until WRMPYB is written.
        unit.bus_write(AddressU24::new(0, 0x4202), 12);
        assert_eq!(read_u16(&mut unit, 0x4216, 0x4217), 0);

        // 12 * 10 = 120
        unit.bus_write(AddressU24::new(0, 0x4203), 10);
        assert_eq!(read_u16(&mut unit, 0x4216, 0x4217), 120);

        // 255 * 255 = 65025 ($FE01)
        unit.bus_write(AddressU24::new(0, 0x4202), 0xFF);
        unit.bus_write(AddressU24::new(0, 0x4203), 0xFF);
        assert_eq!(read_u16(&mut unit, 0x4216, 0x4217), 0xFE01);

        // 0 * 255 = 0
        unit.bus_write(AddressU24::new(0, 0x4202), 0x00);
        unit.bus_write(AddressU24::new(0, 0x4203), 0xFF);
        assert_eq!(read_u16(&mut unit, 0x4216, 0x4217), 0);
    }

    #[test]
    fn divide_computes_quotient_and_remainder() {
        let mut unit = MultiplicationUnit::new();

        // 1000 / 7 = 142 remainder 6
        unit.bus_write(AddressU24::new(0, 0x4204), (1000u16 & 0xFF) as u8);
        unit.bus_write(AddressU24::new(0, 0x4205), (1000u16 >> 8) as u8);
        unit.bus_write(AddressU24::new(0, 0x4206), 7);
        assert_eq!(read_u16(&mut unit, 0x4214, 0x4215), 142);
        assert_eq!(read_u16(&mut unit, 0x4216, 0x4217), 6);

        // Exact division: 0xFFFF / 0xFF = 0x0101 remainder 0
        unit.bus_write(AddressU24::new(0, 0x4204), 0xFF);
        unit.bus_write(AddressU24::new(0, 0x4205), 0xFF);
        unit.bus_write(AddressU24::new(0, 0x4206), 0xFF);
        assert_eq!(read_u16(&mut unit, 0x4214, 0x4215), 0x0101);
        assert_eq!(read_u16(&mut unit, 0x4216, 0x4217), 0);
    }

    #[test]
    fn divide_by_zero_returns_ffff_for_quotient_and_remainder() {
        let mut unit = MultiplicationUnit::new();
        unit.bus_write(AddressU24::new(0, 0x4204), 0x34);
        unit.bus_write(AddressU24::new(0, 0x4205), 0x12);
        unit.bus_write(AddressU24::new(0, 0x4206), 0);
        assert_eq!(read_u16(&mut unit, 0x4214, 0x4215), 0xFFFF);
        assert_eq!(read_u16(&mut unit, 0x4216, 0x4217), 0xFFFF);
    }
}
