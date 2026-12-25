//! `Cartridge`: `.sfc` ROM/SRAM load and SNES header parse (`SnesHeader`, `MappingMode`).
//! Header heuristic tries LoRom at `0x7FC0` and HiRom at `0xFFC0` (non-empty name, mapping match).
use std::path::Path;

use anyhow::bail;
use anyhow::ensure;
use anyhow::Context;
use anyhow::Result;
use intbits::Bits;

#[derive(Clone, Default)]
pub struct Cartridge {
    pub header: SnesHeader,
    pub rom: Vec<u8>,
    pub sram: Vec<u8>,
}

impl Cartridge {
    pub fn with_sfc_data(data: &[u8], srm_data: Option<&[u8]>) -> Result<Cartridge> {
        let header = SnesHeader::find_header_in_rom(data)?;
        let sram = match srm_data {
            Some(srm_data) => {
                if srm_data.len() != header.sram_size {
                    bail!(
                        "Warning: SRAM size mismatch. Expected {} bytes, got {} bytes",
                        header.sram_size,
                        srm_data.len()
                    );
                }
                srm_data.to_vec()
            }
            None => vec![0; header.sram_size],
        };

        Ok(Cartridge {
            header,
            rom: data.to_vec(),
            sram,
        })
    }

    pub fn with_sfc_file(path: &Path) -> Result<Cartridge> {
        let srm_path = path.with_extension("srm");
        let srm_data: Option<Vec<u8>> = if srm_path.exists() {
            Some(std::fs::read(srm_path)?)
        } else {
            None
        };
        let sfc_data = std::fs::read(path)?;
        Self::with_sfc_data(&sfc_data, srm_data.as_deref())
    }

    pub fn with_program(program: &[u8]) -> Cartridge {
        Cartridge {
            header: SnesHeader::default(),
            rom: program.to_vec(),
            sram: Vec::new(),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MappingMode {
    LoRom,
    HiRom,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SnesHeader {
    pub name: String,
    pub fast_rom: bool,
    pub mapping_mode: MappingMode,
    pub rom_size: usize,
    pub sram_size: usize,
}

impl Default for SnesHeader {
    fn default() -> Self {
        Self {
            name: String::new(),
            fast_rom: false,
            mapping_mode: MappingMode::LoRom,
            rom_size: 0,
            sram_size: 0,
        }
    }
}

impl SnesHeader {
    fn find_header_in_rom(rom: &[u8]) -> Result<Self> {
        let lorom_header = Self::try_header(rom, MappingMode::LoRom);
        let hirom_header = Self::try_header(rom, MappingMode::HiRom);

        match (lorom_header, hirom_header) {
            (Ok(lorom_header), Err(_)) => Ok(lorom_header),
            (Err(_), Ok(hirom_header)) => Ok(hirom_header),
            (Ok(lorom_header), Ok(hirom_header)) => {
                bail!(
                    "Failed to pick header. Both look ok.\n LoRom: {:?}\n HiRom: {:?}",
                    lorom_header,
                    hirom_header
                )
            }
            (Err(lorom_err), Err(hirom_err)) => {
                bail!(
                    "Failed to find header.\n LoRom: {:?}\n HiRom: {:?}",
                    lorom_err,
                    hirom_err
                )
            }
        }
    }

    fn try_header(rom: &[u8], mapping_mode: MappingMode) -> Result<Self> {
        let location = match mapping_mode {
            MappingMode::LoRom => 0x7FC0,
            MappingMode::HiRom => 0xFFC0,
        };
        if location + 0x20 > rom.len() {
            bail!("Header location out of bounds")
        }
        let header = Self::parse_header(&rom[location..(location + 0x20)]);
        if let Ok(header) = header {
            if header.name.trim_matches('\0').trim().is_empty() {
                bail!("Header in ${location:06X} has empty name")
            }
            if header.mapping_mode != mapping_mode {
                bail!("Header in ${location:06X} does not match mapping mode {mapping_mode:?}")
            }
            Ok(header)
        } else {
            header
        }
    }

    fn parse_header(data: &[u8]) -> Result<Self> {
        ensure!(data.len() >= 32, "Header too short");
        let mapping = data[21];
        let rom_size = data[23];
        let sram_size = data[24];
        ensure!(rom_size <= 16, "Invalid ROM size shift: {rom_size}");
        ensure!(sram_size <= 10, "Invalid SRAM size shift: {sram_size}");
        Ok(SnesHeader {
            name: std::str::from_utf8(&data[0..21])
                .with_context(|| "ROM name is not ASCII")?
                .trim()
                .to_string(),
            fast_rom: mapping.bit(5),
            mapping_mode: match mapping.bits(0..4) {
                0 => MappingMode::LoRom,
                1 => MappingMode::HiRom,
                other => bail!("Invalid mapping mode: {other}"),
            },
            rom_size: if rom_size < 5 {
                32 * 1024 // Use 32kB as a minimum. The test roms specify 2kB but provide 32kB
            } else {
                (1 << rom_size) * 1024
            },
            sram_size: if sram_size == 0 {
                0
            } else {
                (1 << sram_size) * 1024
            },
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Example header of Final Fantasy 4 from
    // https://en.wikibooks.org/wiki/Super_NES_Programming/SNES_memory_map#Final_Fantasy_4
    static EXAMPLE_HEADER: &[u8] = &[
        0x46, 0x49, 0x4E, 0x41, 0x4C, 0x20, 0x46, 0x41, 0x4E, 0x54, 0x41, 0x53, 0x59, 0x20, 0x49,
        0x49, 0x20, 0x20, 0x20, 0x20, 0x20, 0x20, 0x02, 0x0A, 0x03, 0x01, 0xC3, 0x00, 0x0F, 0x7A,
        0xF0, 0x85, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00, 0x02, 0xFF,
        0xFF, 0x04, 0x02, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF,
        0x00, 0x80, 0xFF, 0xFF,
    ];

    #[test]
    fn test_parse_header() {
        let header = SnesHeader::parse_header(EXAMPLE_HEADER).unwrap();
        assert_eq!(
            header,
            SnesHeader {
                name: "FINAL FANTASY II".to_string(),
                fast_rom: true,
                mapping_mode: MappingMode::LoRom,
                rom_size: 1024 * 1024,
                sram_size: 8 * 1024
            }
        )
    }

    #[test]
    fn test_parse_header_rejects_overflow_shifts() {
        let mut bad_rom_size = EXAMPLE_HEADER.to_vec();
        bad_rom_size[23] = 64;
        assert!(SnesHeader::parse_header(&bad_rom_size).is_err());

        let mut bad_sram_size = EXAMPLE_HEADER.to_vec();
        bad_sram_size[24] = 64;
        assert!(SnesHeader::parse_header(&bad_sram_size).is_err());
    }

    fn make_header(name: &str, mapping: u8, rom_shift: u8, sram_shift: u8) -> [u8; 32] {
        let mut h = [0u8; 32];
        h[..21].fill(b' ');
        let bytes = name.as_bytes();
        h[..bytes.len().min(21)].copy_from_slice(&bytes[..bytes.len().min(21)]);
        h[21] = mapping;
        h[23] = rom_shift;
        h[24] = sram_shift;
        h
    }

    #[test]
    fn with_sfc_data_lorom_and_sram_handling() {
        let mut rom = vec![0u8; 0x8000];
        let header = make_header("TEST LOROM", 0x20, 0x03, 0x03); // LoRom, FastROM, shift<5 -> 32KB, 8KB SRAM
        rom[0x7FC0..0x7FE0].copy_from_slice(&header);

        // Default SRAM is zero-filled to header.sram_size.
        let cart = Cartridge::with_sfc_data(&rom, None).unwrap();
        assert_eq!(cart.header.name, "TEST LOROM");
        assert_eq!(cart.header.mapping_mode, MappingMode::LoRom);
        assert!(cart.header.fast_rom);
        assert_eq!(cart.header.rom_size, 32 * 1024);
        assert_eq!(cart.header.sram_size, 8 * 1024);
        assert_eq!(cart.sram.len(), 8 * 1024);
        assert!(cart.sram.iter().all(|&b| b == 0));

        // Matching SRAM data is loaded verbatim.
        let srm = vec![0x5Au8; 8 * 1024];
        let cart_with_srm = Cartridge::with_sfc_data(&rom, Some(&srm)).unwrap();
        assert_eq!(cart_with_srm.sram, srm);

        // Mismatched SRAM size fails.
        assert!(Cartridge::with_sfc_data(&rom, Some(&[0u8; 16])).is_err());
    }

    #[test]
    fn with_sfc_data_hirom_detection() {
        let mut rom = vec![0u8; 0x10000];
        let header = make_header("TEST HIROM", 0x01, 0x08, 0x00); // HiRom, SlowROM, 256KB, no SRAM
        rom[0xFFC0..0xFFE0].copy_from_slice(&header);

        let cart = Cartridge::with_sfc_data(&rom, None).unwrap();
        assert_eq!(cart.header.name, "TEST HIROM");
        assert_eq!(cart.header.mapping_mode, MappingMode::HiRom);
        assert!(!cart.header.fast_rom);
        assert_eq!(cart.header.rom_size, 256 * 1024);
        assert_eq!(cart.header.sram_size, 0);
        assert!(cart.sram.is_empty());
    }

    #[test]
    fn with_sfc_data_rejects_ambiguous_or_invalid_headers() {
        // Too short to hold even a LoRom header.
        assert!(Cartridge::with_sfc_data(&[0u8; 0x100], None).is_err());

        // Empty name is rejected.
        let mut empty_name = vec![0u8; 0x8000];
        empty_name[0x7FC0..0x7FE0].copy_from_slice(&make_header("   ", 0x00, 0x08, 0x00));
        assert!(Cartridge::with_sfc_data(&empty_name, None).is_err());

        // Mapping mode mismatch at LoRom location (HiRom byte 0x01 placed at 0x7FC0).
        let mut mismatch = vec![0u8; 0x8000];
        mismatch[0x7FC0..0x7FE0].copy_from_slice(&make_header("WRONG MAP", 0x01, 0x08, 0x00));
        assert!(Cartridge::with_sfc_data(&mismatch, None).is_err());

        // Both LoRom and HiRom valid headers -> ambiguous error.
        let mut both = vec![0u8; 0x10000];
        both[0x7FC0..0x7FE0].copy_from_slice(&make_header("LOROM", 0x00, 0x08, 0x00));
        both[0xFFC0..0xFFE0].copy_from_slice(&make_header("HIROM", 0x01, 0x08, 0x00));
        assert!(Cartridge::with_sfc_data(&both, None).is_err());
    }

    #[test]
    fn with_program_builds_default_header_cartridge() {
        let cart = Cartridge::with_program(&[0xEA, 0xDB]);
        assert_eq!(cart.rom, vec![0xEA, 0xDB]);
        assert!(cart.sram.is_empty());
        assert_eq!(cart.header, SnesHeader::default());
    }
}
