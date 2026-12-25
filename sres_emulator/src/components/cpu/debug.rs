//! `CpuDebug` / `CpuState` for traces and disassembly.
//! `CpuState::parse_mesen_trace` parses Mesen lines; `Display` emits BSNES-style traces.
use std::fmt::Display;
use std::str::FromStr;

use anyhow::bail;
use anyhow::Context;
use anyhow::Result;

use super::Cpu;
use super::MainBus;
use super::NativeVectorTable;
use super::StatusFlags;
use crate::common::address::AddressU24;
use crate::common::address::InstructionMeta;
use crate::common::clock::ClockInfo;

#[derive(Debug, Clone, PartialEq)]
pub enum CpuEvent {
    Step(CpuState),
    Interrupt(NativeVectorTable),
}

pub struct CpuDebug<'a, BusT: MainBus>(pub &'a Cpu<BusT>);

impl<'a, BusT: MainBus> CpuDebug<'a, BusT> {
    pub fn state(&self) -> CpuState {
        let (instruction, _) = self.load_instruction_meta(self.0.pc);
        CpuState {
            instruction,
            a: self.0.a.value,
            x: self.0.x.value,
            y: self.0.y.value,
            s: self.0.s,
            d: self.0.d,
            db: self.0.db,
            status: StatusFlags {
                negative: self.0.status.negative,
                overflow: self.0.status.overflow,
                accumulator_register_size: self.0.status.accumulator_register_size,
                index_register_size_or_break: self.0.status.index_register_size_or_break,
                decimal: self.0.status.decimal,
                irq_disable: self.0.status.irq_disable,
                zero: self.0.status.zero,
                carry: self.0.status.carry,
            },
            clock: self.0.bus.clock_info(),
        }
    }

    /// Return the instruction meta data for the instruction at the given address
    pub fn load_instruction_meta(
        &self,
        addr: AddressU24,
    ) -> (InstructionMeta<AddressU24>, AddressU24) {
        let opcode = self.0.bus.peek_u8(addr).unwrap_or_default();
        (self.0.instruction_table[opcode as usize].meta)(self.0, addr)
    }

    pub fn peek_next_operations(
        &self,
        count: usize,
    ) -> impl Iterator<Item = InstructionMeta<AddressU24>> + 'a {
        let cpu = self.0;
        let mut pc = cpu.pc;
        (0..count).map(move |_| {
            let (meta, new_pc) = cpu.debug().load_instruction_meta(pc);
            pc = new_pc;
            meta
        })
    }
}

/// Represents a snapshot of the Cpu state for debugging purposes
/// It formats into a string compatible with MESEN using the following custom format string:
/// [Disassembly][EffectiveAddress][Align,38] A:[A,4h] X:[X,4h] Y:[Y,4h] S:[SP,4h] D:[D,4h] DB:[DB,2h] P:[P,8] V:[Scanline,3] H:[HClock,4] F:[FrameCount]
#[derive(Clone, Debug, Default, PartialEq)]
pub struct CpuState {
    pub instruction: InstructionMeta<AddressU24>,
    pub a: u16,
    pub x: u16,
    pub y: u16,
    pub s: u16,
    pub d: u16,
    pub db: u8,
    pub status: StatusFlags,
    pub clock: ClockInfo,
}

impl CpuState {
    /// Parse a Mesen trace line into a CpuState object.
    /// `resolve_symbol` resolves named MMIO symbols (e.g. `INIDISP`) to bus addresses.
    pub fn parse_mesen_trace(
        s: &str,
        resolve_symbol: impl Fn(&str) -> Option<AddressU24>,
    ) -> Result<Self> {
        // The trace format has a fixed width, which allows us to use direct indexing to parse
        // instead of much slower regex or nom parsing.
        //
        // Example with indices of the start of each item:
        //
        // 00e811  BPL $E80E                      A:9901 X:0100 Y:0000 S:1FF3 D:0000 DB:00 P:nVMxdIZC V:123 H:1234 F:1
        // 0       8   12                           41     48     55     62     69      77   82         93    99     105
        let slice = |range: std::ops::Range<usize>, field: &str| -> Result<&str> {
            s.get(range).ok_or_else(|| {
                anyhow::anyhow!("Invalid Mesen trace format - missing or invalid {field} field")
            })
        };

        if slice(39..41, "A:")? != "A:" {
            bail!("Invalid Mesen trace format - missing A: field");
        }
        if slice(80..82, "P:")? != "P:" {
            bail!("Invalid Mesen trace format - missing P: field");
        }
        if slice(91..93, "V:")? != "V:" {
            bail!("Invalid Mesen trace format - missing V: field");
        }
        if slice(97..99, "H:")? != "H:" {
            bail!("Invalid Mesen trace format - missing H: field");
        }
        if slice(104..106, "F:")? != "F:" {
            bail!("Invalid Mesen trace format - missing F: field");
        }

        let (operation, operand_str, effective_addr) =
            Self::parse_disassembly(slice(8..39, "disassembly")?.trim(), resolve_symbol)?;
        let f_str = s
            .get(106..)
            .ok_or_else(|| anyhow::anyhow!("Invalid Mesen trace format - missing f field"))?;
        Ok(CpuState {
            instruction: InstructionMeta {
                address: u32::from_str_radix(slice(0..6, "pc")?, 16)
                    .with_context(|| "pc")?
                    .into(),
                operation,
                operand_str,
                effective_addr,
            },
            a: u16::from_str_radix(slice(41..45, "a")?, 16).with_context(|| "a")?,
            x: u16::from_str_radix(slice(48..52, "x")?, 16).with_context(|| "x")?,
            y: u16::from_str_radix(slice(55..59, "y")?, 16).with_context(|| "y")?,
            s: u16::from_str_radix(slice(62..66, "s")?, 16).with_context(|| "s")?,
            d: u16::from_str_radix(slice(69..73, "d")?, 16).with_context(|| "d")?,
            db: u8::from_str_radix(slice(77..79, "db")?, 16).with_context(|| "db")?,
            status: StatusFlags::from_str(slice(82..90, "P")?)?,
            clock: ClockInfo::from_mesen_vhf(
                u64::from_str(slice(93..96, "v")?.trim()).with_context(|| "v")?,
                u64::from_str(slice(99..103, "h")?.trim()).with_context(|| "h")?,
                u64::from_str(f_str.trim()).with_context(|| "f")?,
            ),
        })
    }

    pub fn parse_disassembly(
        disassembly: &str,
        resolve_symbol: impl Fn(&str) -> Option<AddressU24>,
    ) -> Result<(String, Option<String>, Option<AddressU24>)> {
        let pieces: Vec<_> = disassembly.trim().split_ascii_whitespace().collect();
        match pieces.len() {
            // e.g. "NMI"
            1 => Ok((pieces[0].to_string(), None, None)),
            // e.g. "BPL $1234"
            2 => Ok((pieces[0].to_string(), Some(pieces[1].to_string()), None)),
            // e.g. LDA $1234 [001234]
            3 => {
                let effective_addr_str = pieces[2].trim_matches(['[', ']', '$']);
                let effective_addr = if let Ok(addr) = u32::from_str_radix(effective_addr_str, 16) {
                    AddressU24::from(addr)
                } else if let Some(addr) = resolve_symbol(effective_addr_str) {
                    addr
                } else {
                    bail!("Invalid address `{effective_addr_str}` in `{disassembly}`")
                };

                Ok((
                    pieces[0].to_string(),
                    Some(pieces[1].to_string()),
                    Some(effective_addr),
                ))
            }
            _ => {
                bail!("Invalid disassembly format `{disassembly}`")
            }
        }
    }

    pub fn format_disassembly(
        operation: &str,
        operand_str: &Option<String>,
        effective_addr: &Option<AddressU24>,
    ) -> String {
        match (operand_str, effective_addr) {
            (None, None) => operation.to_string(),
            (Some(operand_str), None) => format!("{operation} {operand_str}"),
            (Some(operand_str), Some(addr)) => {
                let addr: u32 = (*addr).into();
                format!("{operation} {operand_str} [{addr:06X}]")
            }
            (None, Some(_)) => panic!("Cannot format disassembly: No operand but IO info"),
        }
    }
}

impl Display for CpuState {
    /// Format a trace object into a BSNES trace line
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f,
            "{:08} [{:06x}]  {:<30} A:{:04X} X:{:04X} Y:{:04X} S:{:04X} D:{:04X} DB:{:02X} P:{} V:{:3} H:{:4} F:{}",
            self.clock.master_clock,
            u32::from(self.instruction.address),
            Self::format_disassembly(
                &self.instruction.operation,
                &self.instruction.operand_str,
                &self.instruction.effective_addr
            ),
            self.a,
            self.x,
            self.y,
            self.s,
            self.d,
            self.db,
            format_args!(
                "{}{}{}{}{}{}{}{}",
                if self.status.negative { 'N' } else { 'n' },
                if self.status.overflow { 'V' } else { 'v' },
                if self.status.accumulator_register_size {
                    'M'
                } else {
                    'm'
                },
                if self.status.index_register_size_or_break {
                    'X'
                } else {
                    'x'
                },
                if self.status.decimal { 'D' } else { 'd' },
                if self.status.irq_disable { 'I' } else { 'i' },
                if self.status.zero { 'Z' } else { 'z' },
                if self.status.carry { 'C' } else { 'c' }
            ),
            self.clock.v,
            self.clock.h_counter,
            self.clock.f,
        )
    }
}

impl FromStr for StatusFlags {
    type Err = anyhow::Error;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        if !s.is_ascii() {
            bail!("StatusFlags string must be 8 ASCII characters long");
        }
        let bytes: [u8; 8] = s
            .as_bytes()
            .try_into()
            .map_err(|_| anyhow::anyhow!("StatusFlags string must be 8 ASCII characters long"))?;
        Ok(StatusFlags {
            negative: bytes[0].is_ascii_uppercase(),
            overflow: bytes[1].is_ascii_uppercase(),
            accumulator_register_size: bytes[2].is_ascii_uppercase(),
            index_register_size_or_break: bytes[3].is_ascii_uppercase(),
            decimal: bytes[4].is_ascii_uppercase(),
            irq_disable: bytes[5].is_ascii_uppercase(),
            zero: bytes[6].is_ascii_uppercase(),
            carry: bytes[7].is_ascii_uppercase(),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    static EXAMPLE_MESEN_TRACE: &str = r"00e811  BPL $E80E                      A:9901 X:0100 Y:0000 S:1FF3 D:0000 DB:00 P:nVMxdIZC V:123 H:1226 F:1";
    static EXAMPLE_SRES_TRACE: &str = r"00526366 [00e811]  BPL $E80E                      A:9901 X:0100 Y:0000 S:1FF3 D:0000 DB:00 P:nVMxdIZC V:123 H:1226 F:1";

    fn example_trace() -> CpuState {
        CpuState {
            instruction: InstructionMeta {
                address: AddressU24 {
                    bank: 0,
                    offset: 0xe811,
                },
                operation: "BPL".to_string(),
                operand_str: Some("$E80E".to_string()),
                effective_addr: None,
            },
            a: 0x9901,
            x: 0x0100,
            y: 0x0000,
            s: 0x1ff3,
            d: 0x0000,
            db: 0x00,
            status: StatusFlags {
                negative: false,
                overflow: true,
                accumulator_register_size: true,
                index_register_size_or_break: false,
                decimal: false,
                irq_disable: true,
                zero: true,
                carry: true,
            },
            clock: ClockInfo {
                master_clock: 526366,
                v: 123,
                h_counter: 1226,
                f: 1,
            },
        }
    }

    #[test]
    pub fn test_from_mesen_trace() {
        assert_eq!(
            CpuState::parse_mesen_trace(EXAMPLE_MESEN_TRACE, |_| None).unwrap(),
            example_trace()
        );
    }

    #[test]
    pub fn test_to_str() {
        assert_eq!(format!("{}", example_trace()), EXAMPLE_SRES_TRACE);
    }

    #[test]
    pub fn test_disassembly_roundtrip() {
        let cases = ["CLC", "BPL $1234", "LDA $1234 [001234]"];
        for case in cases {
            let (operation, operand_str, io) = CpuState::parse_disassembly(case, |_| None).unwrap();
            let formatted = CpuState::format_disassembly(&operation, &operand_str, &io);
            assert_eq!(formatted, case);
        }
    }

    #[test]
    pub fn test_parse_mesen_trace_malformed_returns_err() {
        assert!(CpuState::parse_mesen_trace("", |_| None).is_err());
        assert!(CpuState::parse_mesen_trace("short", |_| None).is_err());
        // Multi-byte UTF-8 landing across fixed byte boundaries must not panic.
        let utf8_line = "é".repeat(60);
        assert!(CpuState::parse_mesen_trace(&utf8_line, |_| None).is_err());
        // Valid prefix with non-ASCII in P: field (8 bytes = 4 two-byte chars).
        let bad_p = EXAMPLE_MESEN_TRACE.replace("nVMxdIZC", "éééé");
        assert!(CpuState::parse_mesen_trace(&bad_p, |_| None).is_err());
    }

    #[test]
    pub fn test_status_flags_from_str_malformed_returns_err() {
        assert!(StatusFlags::from_str("").is_err());
        assert!(StatusFlags::from_str("short").is_err());
        assert!(StatusFlags::from_str("nVMxdIZCextra").is_err());
        // 8 UTF-8 bytes but only 4 chars — previously panicked on chars.next().unwrap().
        assert!(StatusFlags::from_str("éééé").is_err());
        assert!(StatusFlags::from_str("nVMxdIZC").is_ok());
    }
}
