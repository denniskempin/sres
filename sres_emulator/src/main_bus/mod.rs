//! `MainBusImpl`: 65816 system bus with LoRom/HiRom decode and MMIO routing.
//! CPU entry: `cycle_read_u8` / `cycle_write_u8`. DMA and HDMA run inside `advance_master_clock`.
//! `MainBusEvent` read/write records include `master_clock` at emit time.
mod dma;
mod hdma;
mod mmio;
mod multiplication;

use dma::DmaController;
use log::trace;

pub use self::mmio::mmio_register_address;
pub use self::mmio::mmio_register_name;
use self::multiplication::MultiplicationUnit;
use crate::common::address::AddressU24;
use crate::common::bus::Bus;
use crate::common::bus::BusDeviceU24;
use crate::common::clock::ClockInfo;
use crate::common::debug_events::event_mask;
use crate::common::debug_events::DebugEventCollectorRef;
use crate::common::uint::U16Ext;
use crate::common::unimplemented::UnimplementedBehavior;
use crate::components::cartridge::Cartridge;
use crate::components::cartridge::MappingMode;
use crate::components::clock::Clock;
use crate::components::cpu::MainBus;

#[derive(Debug, Clone, PartialEq)]
pub enum MainBusEvent {
    Read(AddressU24, u8, u64),
    Write(AddressU24, u8, u64),
}

pub struct MainBusImpl<PpuT: BusDeviceU24, ApuT: BusDeviceU24> {
    pub(crate) ppu: PpuT,
    pub(crate) apu: ApuT,
    clock: Clock,

    wram: Vec<u8>,
    sram: Vec<u8>,
    rom: Vec<u8>,
    clock_speed: u64,
    dma_controller: DmaController,
    multiplication: MultiplicationUnit,
    joy1: u16,
    joy2: u16,
    mapping_mode: MappingMode,

    debug_event_collector: DebugEventCollectorRef<MainBusEvent>,
}

pub const ROM_SIZE: usize = 0x40_0000;
pub const WRAM_SIZE: usize = 0x2_0000;

impl<PpuT: BusDeviceU24, ApuT: BusDeviceU24> MainBusImpl<PpuT, ApuT> {
    pub fn new(
        cartridge: &Cartridge,
        ppu: PpuT,
        apu: ApuT,
        debug_event_collector: DebugEventCollectorRef<MainBusEvent>,
    ) -> Self {
        let mut rom = vec![0; ROM_SIZE];
        let copy_len = cartridge.rom.len().min(ROM_SIZE);
        rom[..copy_len].copy_from_slice(&cartridge.rom[..copy_len]);

        Self {
            clock: Clock::default(),
            wram: vec![0; WRAM_SIZE],
            sram: cartridge.sram.clone(),
            rom,
            clock_speed: 8,
            dma_controller: DmaController::new(debug_event_collector.clone()),
            ppu,
            apu,
            multiplication: MultiplicationUnit::new(),
            debug_event_collector,
            joy1: 0,
            joy2: 0,
            mapping_mode: cartridge.header.mapping_mode,
        }
    }

    pub fn bus_peek(&self, addr: AddressU24) -> Option<u8> {
        match self.memory_map(addr) {
            MemoryBlock::Ram(offset) => Some(self.wram[offset]),
            MemoryBlock::Rom(offset) => Some(self.rom[offset]),
            MemoryBlock::Sram(offset) => {
                if self.sram.is_empty() {
                    None
                } else {
                    Some(self.sram[offset % self.sram.len()])
                }
            }
            MemoryBlock::Register => match addr.offset {
                0x2100..=0x213F => self.ppu.peek(addr),
                0x2140..=0x217F => self.apu.peek(addr),
                0x2180 => Some(0),
                0x2181..=0x2183 => Some(0),
                0x4016..=0x4017 => Some(0),
                0x4210..=0x4212 => self.clock.bus_peek(addr),
                0x4213 => Some(0),
                0x4214..=0x4217 => self.multiplication.bus_peek(addr),
                0x4218 => Some(self.joy1.low_byte()),
                0x4219 => Some(self.joy1.high_byte()),
                0x421A => Some(self.joy2.low_byte()),
                0x421B => Some(self.joy2.high_byte()),
                0x421C..=0x421F => Some(0),
                0x4300..=0x43FF => self.dma_controller.bus_peek(addr),
                _ => None,
            },
            MemoryBlock::Unmapped => None,
        }
    }

    pub fn bus_read(&mut self, addr: AddressU24) -> u8 {
        let value = match self.memory_map(addr) {
            MemoryBlock::Ram(offset) => self.wram[offset],
            MemoryBlock::Rom(offset) => self.rom[offset],
            MemoryBlock::Sram(offset) => {
                if self.sram.is_empty() {
                    0
                } else {
                    self.sram[offset % self.sram.len()]
                }
            }
            MemoryBlock::Register => match addr.offset {
                0x2100..=0x213F => self.ppu.read(addr),
                0x2140..=0x217F => self.apu.read(addr),
                0x2180 => {
                    self.debug_event_collector
                        .on_unimplemented(UnimplementedBehavior::WramDataPort);
                    0
                }
                0x2181..=0x2183 => {
                    self.debug_event_collector
                        .on_unimplemented(UnimplementedBehavior::WramAddressPort);
                    0
                }
                0x4016..=0x4017 => {
                    self.debug_event_collector
                        .on_unimplemented(UnimplementedBehavior::SerialJoypadRead);
                    0
                }
                0x4200..=0x420F => 0,
                0x4210..=0x4212 => self.clock.bus_read(addr),
                0x4213 => {
                    self.debug_event_collector
                        .on_unimplemented(UnimplementedBehavior::Rdio);
                    0
                }
                0x4214..=0x4217 => self.multiplication.bus_read(addr),
                0x4218 => self.joy1.low_byte(),
                0x4219 => self.joy1.high_byte(),
                0x421A => self.joy2.low_byte(),
                0x421B => self.joy2.high_byte(),
                0x421C..=0x421F => 0,
                0x4300..=0x43FF => self.dma_controller.bus_read(addr),
                _ => {
                    self.debug_event_collector
                        .on_error(format!("unknown register read {addr}"));
                    0
                }
            },
            MemoryBlock::Unmapped => {
                self.debug_event_collector
                    .on_unimplemented(UnimplementedBehavior::UnmappedRead(addr));
                0
            }
        };
        self.debug_event_collector
            .on_event_with(event_mask::MAIN_BUS_READ, || {
                MainBusEvent::Read(addr, value, self.clock.clock_info().master_clock)
            });
        value
    }

    #[allow(clippy::single_match)]
    pub fn bus_write(&mut self, addr: AddressU24, value: u8) {
        self.debug_event_collector
            .on_event_with(event_mask::MAIN_BUS_WRITE, || {
                MainBusEvent::Write(addr, value, self.clock.clock_info().master_clock)
            });
        match self.memory_map(addr) {
            MemoryBlock::Ram(offset) => self.wram[offset] = value,
            MemoryBlock::Rom(offset) => {
                self.debug_event_collector
                    .on_unimplemented(UnimplementedBehavior::RomWrite(addr));
                self.rom[offset] = value;
            }
            MemoryBlock::Sram(offset) => {
                if !self.sram.is_empty() {
                    let len = self.sram.len();
                    self.sram[offset % len] = value;
                }
            }
            MemoryBlock::Register => match addr.offset {
                0x2100..=0x213F => self.ppu.write(addr, value),
                0x2140..=0x217F => self.apu.write(addr, value),
                0x2180 => {
                    self.debug_event_collector
                        .on_unimplemented(UnimplementedBehavior::WramDataPort);
                }
                0x2181..=0x2183 => {
                    self.debug_event_collector
                        .on_unimplemented(UnimplementedBehavior::WramAddressPort);
                }
                0x4016 => {
                    self.debug_event_collector
                        .on_unimplemented(UnimplementedBehavior::SerialJoypadWrite);
                }
                0x4017 => {}
                0x4200 => {
                    if value & 1 != 0 {
                        self.debug_event_collector
                            .on_unimplemented(UnimplementedBehavior::JoypadAutoReadEnable);
                    }
                    self.clock.bus_write(addr, value);
                }
                0x4201 => {
                    self.debug_event_collector
                        .on_unimplemented(UnimplementedBehavior::Wrio);
                }
                0x4202..=0x4206 => self.multiplication.bus_write(addr, value),
                0x4207..=0x420A => self.clock.bus_write(addr, value),
                0x420B | 0x420C => self.dma_controller.bus_write(addr, value),
                0x420D => {
                    self.debug_event_collector
                        .on_unimplemented(UnimplementedBehavior::Memsel);
                }
                0x420E | 0x420F => {}
                0x4210..=0x421F => {}
                0x4300..=0x43FF => self.dma_controller.bus_write(addr, value),
                _ => {
                    self.debug_event_collector
                        .on_error(format!("unknown register write {addr}"));
                }
            },
            MemoryBlock::Unmapped => {
                self.debug_event_collector
                    .on_unimplemented(UnimplementedBehavior::UnmappedWrite(addr));
            }
        }
    }

    pub fn consume_vblank(&mut self) -> bool {
        self.clock.consume_vblank()
    }

    pub fn update_joypads(&mut self, joy1: u16, joy2: u16) {
        self.joy1 = joy1;
        self.joy2 = joy2;
    }

    #[inline]
    fn memory_map(&self, addr: AddressU24) -> MemoryBlock {
        // TODO: Unnecessary branch on each cpu cycle
        match self.mapping_mode {
            MappingMode::LoRom => lorom_memory_map(addr),
            MappingMode::HiRom => hirom_memory_map(addr),
        }
    }

    fn update_device_clocks(&mut self) {
        self.ppu.update_clock(self.clock.clock_info());
        self.apu.update_clock(self.clock.clock_info());
    }

    fn advance_master_clock(&mut self, cycles: u64) {
        if self.clock.consume_hdma_setup() && self.dma_controller.hdma_enabled() != 0 {
            let duration = self.hdma_setup();
            self.clock.advance_master_clock(duration);
            self.update_device_clocks();
        }
        if self.clock.consume_hdma_run() && self.dma_controller.hdma_any_active() {
            let duration = self.hdma_run();
            self.clock.advance_master_clock(duration);
            self.update_device_clocks();
        }

        if let Some((transfers, duration)) = self
            .dma_controller
            .pending_transfers(self.clock_info().master_clock, self.clock_speed)
        {
            self.clock.advance_master_clock(duration);
            for (source, destination) in transfers {
                let value = self.bus_read(source);
                self.bus_write(destination, value);
            }
        }
        self.dma_controller.update_state();

        self.clock.advance_master_clock(cycles);
        self.update_device_clocks();
    }
}

impl<PpuT: BusDeviceU24, ApuT: BusDeviceU24> Bus<AddressU24> for MainBusImpl<PpuT, ApuT> {
    fn peek_u8(&self, addr: AddressU24) -> Option<u8> {
        self.bus_peek(addr)
    }

    fn cycle_read_u8(&mut self, addr: AddressU24) -> u8 {
        self.clock_speed = memory_access_speed(addr);
        trace!(target: "cycles", "{:08} cycle read {addr} ({} cycles)", self.clock.clock_info().master_clock, self.clock_speed);
        self.advance_master_clock(self.clock_speed - 6);
        let value = self.bus_read(addr);
        self.clock.advance_master_clock(6);
        self.update_device_clocks();
        value
    }

    #[allow(clippy::single_match)]
    fn cycle_write_u8(&mut self, addr: AddressU24, val: u8) {
        self.clock_speed = memory_access_speed(addr);
        self.advance_master_clock(self.clock_speed);
        trace!(
            target: "cycles",
            "{:08} cycle write {addr} = {val:02x} ({} cycles)",
            self.clock.clock_info().master_clock,
            self.clock_speed
        );

        self.bus_write(addr, val);
    }

    fn cycle_io(&mut self) {
        trace!(target: "cycles", "{:08} cycle io (6 cycles)", self.clock.clock_info().master_clock);
        self.clock_speed = 6;
        self.advance_master_clock(self.clock_speed);
    }

    fn reset(&mut self) {
        self.clock = Clock::default();
        self.clock_speed = 8;
        self.ppu.reset();
        self.apu.reset();
        self.dma_controller.reset();
        self.multiplication = MultiplicationUnit::new();
        self.advance_master_clock(186);
    }
}

impl<PpuT: BusDeviceU24, ApuT: BusDeviceU24> MainBus for MainBusImpl<PpuT, ApuT> {
    fn consume_nmi_interrupt(&mut self) -> bool {
        self.clock.consume_nmi_interrupt()
    }

    fn consume_timer_interrupt(&mut self) -> bool {
        self.clock.consume_timer_interrupt()
    }

    fn interrupt_pending(&self) -> bool {
        self.clock.interrupt_pending()
    }

    fn clock_info(&self) -> ClockInfo {
        self.clock.clock_info()
    }
}

#[derive(Debug, Copy, Clone, PartialEq)]
enum MemoryBlock {
    Ram(usize),
    Rom(usize),
    Sram(usize),
    Register,
    Unmapped,
}

/// Memory access speed as per memory map. See:
/// https://wiki.superfamicom.org/memory-mapping#memory-map-67
fn memory_access_speed(addr: AddressU24) -> u64 {
    static FAST: u64 = 6;
    static SLOW: u64 = 8;
    static XSLOW: u64 = 12;

    match addr.bank {
        0x00..=0x3F => match addr.offset {
            0x0000..=0x1FFF => SLOW,
            0x2000..=0x3FFF => FAST,
            0x4000..=0x41FF => XSLOW,
            0x4200..=0x5FFF => FAST,
            0x6000..=0xFFFF => SLOW,
        },
        0x40..=0x7F => SLOW,
        0x80..=0xBF => {
            match addr.offset {
                0x0000..=0x1FFF => SLOW,
                0x2000..=0x3FFF => FAST,
                0x4000..=0x41FF => XSLOW,
                0x4200..=0x5FFF => FAST,
                0x6000..=0xFFFF => SLOW, // TODO fastrom support
            }
        }
        0xC0..=0xFF => SLOW, // TODO fastrom support
    }
}

#[inline]
fn lorom_memory_map(addr: AddressU24) -> MemoryBlock {
    match addr.bank {
        0x00..=0x3F => match addr.offset {
            0x0000..=0x1FFF => MemoryBlock::Ram(addr.offset as usize),
            0x2000..=0x7FFF => MemoryBlock::Register,
            0x8000..=0xFFFF => {
                MemoryBlock::Rom(addr.bank as usize * 0x8000 + (addr.offset as usize - 0x8000))
            }
        },
        0x40..=0x6F => match addr.offset {
            0x0000..=0x7FFF => MemoryBlock::Unmapped,
            0x8000..=0xFFFF => {
                MemoryBlock::Rom(addr.bank as usize * 0x8000 + (addr.offset as usize - 0x8000))
            }
        },
        0x70..=0x7D => match addr.offset {
            0x0000..=0x7FFF => {
                MemoryBlock::Sram((addr.bank as usize - 0x70) * 0x8000 + addr.offset as usize)
            }
            0x8000..=0xFFFF => {
                MemoryBlock::Rom(addr.bank as usize * 0x8000 + (addr.offset as usize - 0x8000))
            }
        },
        0x7E..=0x7F => {
            MemoryBlock::Ram((addr.bank as usize - 0x7E) * 0x10000 + addr.offset as usize)
        }
        0x80..=0xBF => match addr.offset {
            0x0000..=0x1FFF => MemoryBlock::Ram(addr.offset as usize),
            0x2000..=0x7FFF => MemoryBlock::Register,
            0x8000..=0xFFFF => MemoryBlock::Rom(
                (addr.bank as usize - 0x80) * 0x8000 + (addr.offset as usize - 0x8000),
            ),
        },
        0xC0..=0xFF => match addr.offset {
            0x0000..=0x7FFF => MemoryBlock::Unmapped,
            0x8000..=0xFFFF => MemoryBlock::Rom(
                (addr.bank as usize - 0x80) * 0x8000 + (addr.offset as usize - 0x8000),
            ),
        },
    }
}

#[inline]
fn hirom_memory_map(addr: AddressU24) -> MemoryBlock {
    match addr.bank {
        0x00..=0x2F => match addr.offset {
            0x0000..=0x1FFF => MemoryBlock::Ram(addr.offset as usize),
            0x2000..=0x5FFF => MemoryBlock::Register,
            0x6000..=0x7FFF => MemoryBlock::Unmapped,
            0x8000..=0xFFFF => {
                MemoryBlock::Rom(addr.bank as usize * 0x10000 + (addr.offset as usize))
            }
        },
        0x30..=0x3F => match addr.offset {
            0x0000..=0x1FFF => MemoryBlock::Ram(addr.offset as usize),
            0x2000..=0x5FFF => MemoryBlock::Register,
            0x6000..=0x7FFF => MemoryBlock::Sram(
                (addr.bank as usize - 0x30) * 0x2000 + addr.offset as usize - 0x6000,
            ),
            0x8000..=0xFFFF => {
                MemoryBlock::Rom(addr.bank as usize * 0x10000 + (addr.offset as usize))
            }
        },
        0x40..=0x7D => MemoryBlock::Unmapped,
        0x7E..=0x7F => {
            MemoryBlock::Ram((addr.bank as usize - 0x7E) * 0x10000 + addr.offset as usize)
        }
        0x80..=0xBF => match addr.offset {
            0x0000..=0x1FFF => MemoryBlock::Ram(addr.offset as usize),
            0x2000..=0x5FFF => MemoryBlock::Register,
            0x6000..=0x7FFF => MemoryBlock::Unmapped,
            0x8000..=0xFFFF => {
                MemoryBlock::Rom((addr.bank as usize - 0x80) * 0x10000 + (addr.offset as usize))
            }
        },
        0xC0..=0xFF => {
            MemoryBlock::Rom((addr.bank as usize - 0xC0) * 0x10000 + (addr.offset as usize))
        }
    }
}

#[cfg(test)]
impl MainBus for crate::common::test_bus::TestBus<AddressU24> {
    fn consume_nmi_interrupt(&mut self) -> bool {
        false
    }

    fn consume_timer_interrupt(&mut self) -> bool {
        false
    }

    fn interrupt_pending(&self) -> bool {
        false
    }

    fn clock_info(&self) -> ClockInfo {
        ClockInfo::default()
    }
}

#[cfg(test)]
mod tests {
    use std::path::Path;
    use std::path::PathBuf;

    use image::Rgba;
    use image::RgbaImage;

    use super::*;

    fn test_dir() -> PathBuf {
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("src/main_bus")
    }

    fn compare_to_golden(image: &RgbaImage, path_prefix: &Path) {
        let golden_path = path_prefix.with_extension("png");
        if golden_path.exists() {
            let golden: RgbaImage = image::open(&golden_path).unwrap().into_rgba8();
            if golden != *image {
                let actual_path = golden_path.with_extension("actual.png");
                image.save(&actual_path).unwrap();
                panic!("Image does not match golden. See {:?}", actual_path);
            }
        } else {
            image.save(golden_path).unwrap();
        }
    }

    pub fn gradient(color: [u8; 4], value: usize, max_value: usize) -> Rgba<u8> {
        let value = value.min(max_value);
        let factor = (value as f32 / max_value as f32) * 0.8 + 0.2;
        Rgba([
            (color[0] as f32 * factor) as u8,
            (color[1] as f32 * factor) as u8,
            (color[2] as f32 * factor) as u8,
            color[3],
        ])
    }

    const RED: [u8; 4] = [0xFF, 0x00, 0x00, 0xFF];
    const GREEN: [u8; 4] = [0x00, 0xFF, 0x00, 0xFF];
    const BLUE: [u8; 4] = [0x00, 0x00, 0xFF, 0xFF];
    const BLACK: [u8; 4] = [0x00, 0x00, 0x00, 0xFF];
    const GREY: [u8; 4] = [0x44, 0x44, 0x44, 0xFF];

    fn test_memory_map(memory_map: fn(AddressU24) -> MemoryBlock, path_prefix: &Path) {
        let mut image = RgbaImage::new(0xFF, 0xFF);
        for bank in 0..0xFF {
            for offset in 0..0xFF {
                let color = match memory_map(AddressU24::new(bank, offset * 0x100)) {
                    MemoryBlock::Ram(idx) => gradient(BLUE, idx, 0x20000),
                    MemoryBlock::Rom(idx) => gradient(GREEN, idx, 0x3E8000),
                    MemoryBlock::Sram(idx) => gradient(RED, idx, 0x78000),
                    MemoryBlock::Register => Rgba(GREY),
                    MemoryBlock::Unmapped => Rgba(BLACK),
                };
                image.put_pixel(bank as u32, offset as u32, color);
            }
        }
        compare_to_golden(&image, path_prefix);
    }

    #[test]
    pub fn test_lorom_memory_map_image() {
        test_memory_map(lorom_memory_map, &test_dir().join("lorom_memory_map"));
    }

    #[test]
    pub fn test_hirom_memory_map_image() {
        test_memory_map(hirom_memory_map, &test_dir().join("hirom_memory_map"));
    }

    #[test]
    pub fn test_hirom_rom_ranges() {
        // Check main ROM location
        assert_eq!(hirom_memory_map(0xC00000.into()), MemoryBlock::Rom(0x00));
        assert_eq!(
            hirom_memory_map(0xFFFFFF.into()),
            MemoryBlock::Rom(0x3FFFFF)
        );

        // Check ROM mirror at bank 0x80-0xBF
        assert_eq!(
            hirom_memory_map(0x808000.into()),
            MemoryBlock::Rom(0x008000)
        );
        assert_eq!(
            hirom_memory_map(0xBFFFFF.into()),
            MemoryBlock::Rom(0x3FFFFF)
        );

        // Check ROM mirror at bank 0x00-0x3F
        assert_eq!(
            hirom_memory_map(0x008000.into()),
            MemoryBlock::Rom(0x008000)
        );
        assert_eq!(
            hirom_memory_map(0x3FFFFF.into()),
            MemoryBlock::Rom(0x3FFFFF)
        );
    }

    #[test]
    fn memory_maps_stay_within_rom_and_wram_bounds() {
        for map in [lorom_memory_map, hirom_memory_map] {
            for bank in 0..=0xFFu8 {
                for offset in [
                    0x0000u16, 0x1FFF, 0x2000, 0x5FFF, 0x6000, 0x7FFF, 0x8000, 0xFFFF,
                ] {
                    match map(AddressU24::new(bank, offset)) {
                        MemoryBlock::Ram(idx) => {
                            assert!(
                                idx < WRAM_SIZE,
                                "RAM OOB at ${bank:02X}{offset:04X}: {idx:#X}"
                            )
                        }
                        MemoryBlock::Rom(idx) => {
                            assert!(
                                idx < ROM_SIZE,
                                "ROM OOB at ${bank:02X}{offset:04X}: {idx:#X}"
                            )
                        }
                        _ => {}
                    }
                }
            }
        }
    }

    #[test]
    fn main_bus_sizes_and_clamps_oversized_rom() {
        use crate::common::debug_events::noop_collector;
        use crate::components::ppu::Ppu;

        let mut oversized_rom = vec![0xAA; ROM_SIZE + 0x1000];
        oversized_rom[0] = 0x11;
        oversized_rom[ROM_SIZE - 1] = 0x22;
        oversized_rom[ROM_SIZE] = 0xFF;

        let cartridge = Cartridge::with_program(&oversized_rom);
        let bus = MainBusImpl::new(&cartridge, Ppu::new(), Ppu::new(), noop_collector());

        assert_eq!(bus.rom.len(), ROM_SIZE);
        assert_eq!(bus.wram.len(), WRAM_SIZE);
        assert_eq!(bus.rom[0], 0x11);
        assert_eq!(bus.rom[ROM_SIZE - 1], 0x22);
    }

    #[test]
    fn sram_zero_length_returns_safe_defaults() {
        use crate::common::debug_events::noop_collector;
        use crate::components::ppu::Ppu;

        for (mode, addrs) in [
            (
                MappingMode::LoRom,
                [AddressU24::new(0x70, 0x0000), AddressU24::new(0x7D, 0x7FFF)],
            ),
            (
                MappingMode::HiRom,
                [AddressU24::new(0x30, 0x6000), AddressU24::new(0x3F, 0x7FFF)],
            ),
        ] {
            let mut cartridge = Cartridge::with_program(&[]);
            cartridge.header.mapping_mode = mode;
            assert!(cartridge.sram.is_empty());

            let mut bus = MainBusImpl::new(&cartridge, Ppu::new(), Ppu::new(), noop_collector());
            for addr in addrs {
                assert_eq!(bus.bus_peek(addr), None);
                assert_eq!(bus.bus_read(addr), 0);
                bus.bus_write(addr, 0xAB);
                assert_eq!(bus.bus_peek(addr), None);
                assert_eq!(bus.bus_read(addr), 0);
            }
        }
    }

    #[test]
    fn sram_mirrored_access_wraps_modulo_len() {
        use crate::common::debug_events::noop_collector;
        use crate::components::ppu::Ppu;

        for (mode, base_addr, mirror_addr, bank_mirror_addr) in [
            (
                MappingMode::LoRom,
                AddressU24::new(0x70, 0x0005),
                AddressU24::new(0x70, 0x0805),
                AddressU24::new(0x71, 0x0005),
            ),
            (
                MappingMode::HiRom,
                AddressU24::new(0x30, 0x6005),
                AddressU24::new(0x30, 0x6805),
                AddressU24::new(0x31, 0x6005),
            ),
        ] {
            let mut cartridge = Cartridge::with_program(&[]);
            cartridge.header.mapping_mode = mode;
            cartridge.sram = vec![0; 0x800];

            let mut bus = MainBusImpl::new(&cartridge, Ppu::new(), Ppu::new(), noop_collector());
            bus.bus_write(mirror_addr, 0x5A);

            assert_eq!(bus.bus_peek(base_addr), Some(0x5A));
            assert_eq!(bus.bus_read(base_addr), 0x5A);
            assert_eq!(bus.bus_peek(mirror_addr), Some(0x5A));
            assert_eq!(bus.bus_read(bank_mirror_addr), 0x5A);
        }
    }
}
