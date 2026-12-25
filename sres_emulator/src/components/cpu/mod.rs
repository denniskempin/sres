//! W65C816 CPU (`Cpu`). `step()` runs one instruction then polls NMI/IRQ; idles while `Waiting`.
//! `MainBus` is `Bus<AddressU24>` plus `consume_nmi_interrupt` / `consume_timer_interrupt` / `interrupt_pending`.
mod debug;
mod instructions;
mod opcode_table;
mod operands;
mod status;
mod test;

use intbits::Bits;
use log::info;
use log::warn;

pub use self::debug::CpuDebug;
pub use self::debug::CpuEvent;
pub use self::debug::CpuState;
use self::opcode_table::build_opcode_table;
use self::opcode_table::Instruction;
use self::status::StatusFlags;
use crate::common::address::AddressU24;
use crate::common::address::Wrap;
use crate::common::bus::Bus;
use crate::common::clock::ClockInfo;
use crate::common::debug_events::event_mask;
use crate::common::debug_events::DebugEventCollectorRef;
use crate::common::uint::UInt;
use crate::common::uint::UIntSize;
use crate::common::unimplemented::UnimplementedBehavior;

/// Two-frame master-cycle budget for a `Waiting` idle inside `step()`.
const WAI_WAIT_CYCLE_BUDGET: u64 = 2 * 262 * 1364;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum ExecutionState {
    Running,
    Waiting,
    Stopped,
}

pub struct Cpu<BusT: MainBus> {
    pub bus: BusT,
    pc: AddressU24,
    a: VariableLengthRegister,
    x: VariableLengthRegister,
    y: VariableLengthRegister,
    s: u16,
    d: u16,
    db: u8,
    status: StatusFlags,
    emulation_mode: bool,
    execution_state: ExecutionState,
    instruction_table: [Instruction<BusT>; 256],
    debug_event_collector: DebugEventCollectorRef<CpuEvent>,
}

const STACK_BASE: u16 = 0;

impl<BusT: MainBus> Cpu<BusT> {
    pub fn new(bus: BusT, debug_event_collector: DebugEventCollectorRef<CpuEvent>) -> Self {
        Self {
            bus,
            a: Default::default(),
            x: Default::default(),
            y: Default::default(),
            s: 0x1FF,
            d: 0,
            db: 0,
            status: StatusFlags::default(),
            pc: AddressU24::default(),
            emulation_mode: true,
            execution_state: ExecutionState::Running,
            instruction_table: build_opcode_table(),
            debug_event_collector,
        }
    }

    pub fn halted(&self) -> bool {
        self.execution_state == ExecutionState::Stopped
    }

    pub fn reset(&mut self) {
        self.execution_state = ExecutionState::Running;
        self.emulation_mode = true;
        self.status = StatusFlags::default();
        self.d = 0;
        self.db = 0;
        self.s = 0x01FF;
        self.update_register_sizes();
        self.bus.reset();
        self.pc = AddressU24 {
            bank: 0,
            offset: self
                .bus
                .peek_u16(
                    AddressU24::new(0, EmuVectorTable::Reset as u16),
                    Wrap::NoWrap,
                )
                .unwrap_or_default(),
        };
    }

    pub fn step(&mut self) {
        if self.execution_state == ExecutionState::Waiting {
            let start = self.bus.clock_info().master_clock;
            let mut io_cycles = 0u64;
            while !self.bus.interrupt_pending() {
                let elapsed_master = self.bus.clock_info().master_clock.saturating_sub(start);
                // TestBus does not advance master_clock; MainBusImpl::cycle_io is 6 master cycles.
                let elapsed = elapsed_master.max(io_cycles.saturating_mul(6));
                if elapsed >= WAI_WAIT_CYCLE_BUDGET {
                    self.debug_event_collector
                        .on_error("WAI wait exceeded two-frame cycle budget".to_string());
                    warn!("WAI wait exceeded two-frame cycle budget");
                    break;
                }
                self.bus.cycle_io();
                io_cycles += 1;
            }
            self.execution_state = ExecutionState::Running;
            self.poll_interrupts();
            return;
        }

        let opcode = self.bus.cycle_read_u8(self.pc);
        self.debug_event_collector
            .on_event_with(event_mask::CPU_STEP, || {
                CpuEvent::Step(self.debug().state())
            });
        if log::log_enabled!(target: "cpu_step", log::Level::Info) {
            info!(target: "cpu_step", "{}", self.debug().state());
        }
        (self.instruction_table[opcode as usize].execute)(self);
        self.poll_interrupts();
    }

    fn poll_interrupts(&mut self) {
        if self.execution_state == ExecutionState::Waiting && self.bus.interrupt_pending() {
            self.execution_state = ExecutionState::Running;
        }
        if self.bus.consume_nmi_interrupt() {
            self.interrupt(NativeVectorTable::Nmi);
        }
        if !self.status.irq_disable && self.bus.consume_timer_interrupt() {
            self.interrupt(NativeVectorTable::Irq);
        }
    }

    pub fn debug(&self) -> CpuDebug<'_, BusT> {
        CpuDebug(self)
    }

    fn update_register_sizes(&mut self) {
        if self.status.index_register_size_or_break {
            self.x.value = self.x.get::<u8>() as u16;
            self.y.value = self.y.get::<u8>() as u16;
        }
    }

    fn interrupt(&mut self, handler: NativeVectorTable) {
        if self.emulation_mode {
            let behavior = match handler {
                NativeVectorTable::Nmi => UnimplementedBehavior::CpuEmulationModeNmi,
                NativeVectorTable::Irq => UnimplementedBehavior::CpuEmulationModeIrq,
                NativeVectorTable::Cop | NativeVectorTable::Break => {
                    UnimplementedBehavior::CpuEmulationModeBreakException
                }
            };
            self.debug_event_collector.on_unimplemented(behavior);
        }
        self.debug_event_collector
            .on_event(event_mask::CPU_INTERRUPT, CpuEvent::Interrupt(handler));
        self.stack_push_u24(u32::from(self.pc));
        self.stack_push_u8(u8::from(self.status));
        self.status.irq_disable = true;
        self.status.decimal = false;
        let address = self
            .bus
            .cycle_read_u16(AddressU24::new(0, handler as u16), Wrap::NoWrap);
        self.pc = AddressU24::new(0, address);
    }

    fn stack_push_u8(&mut self, value: u8) {
        self.bus.cycle_write_u8(AddressU24::new(0, self.s), value);
        self.s = self.s.wrapping_sub(1);
    }

    fn stack_push_u16(&mut self, value: u16) {
        let bytes = value.to_le_bytes();
        self.stack_push_u8(bytes[1]);
        self.stack_push_u8(bytes[0]);
    }

    fn stack_push_u24(&mut self, value: u32) {
        let bytes = value.to_le_bytes();
        self.stack_push_u8(bytes[2]);
        self.stack_push_u8(bytes[1]);
        self.stack_push_u8(bytes[0]);
    }

    fn stack_push<T: UInt>(&mut self, value: T) {
        match T::SIZE {
            UIntSize::U8 => {
                self.stack_push_u8(value.to_u8());
            }
            UIntSize::U16 => {
                self.stack_push_u16(value.to_u16());
            }
        }
    }

    fn stack_pop_u8(&mut self) -> u8 {
        self.s = self.s.wrapping_add(1);
        self.bus.cycle_read_u8(AddressU24::new(0, self.s))
    }

    fn stack_pop_u16(&mut self) -> u16 {
        u16::from_le_bytes([self.stack_pop_u8(), self.stack_pop_u8()])
    }

    fn stack_pop_u24(&mut self) -> u32 {
        u32::from_le_bytes([
            self.stack_pop_u8(),
            self.stack_pop_u8(),
            self.stack_pop_u8(),
            0,
        ])
    }

    fn stack_pop<T: UInt>(&mut self) -> T {
        match T::SIZE {
            UIntSize::U8 => T::from_u8(self.stack_pop_u8()),
            UIntSize::U16 => T::from_u16(self.stack_pop_u16()),
        }
    }

    fn update_negative_zero_flags<T: UInt>(&mut self, value: T) {
        self.status.negative = value.bit(T::N_BITS - 1);
        self.status.zero = value.is_zero();
    }
}

pub trait MainBus: Bus<AddressU24> {
    fn consume_nmi_interrupt(&mut self) -> bool;
    fn consume_timer_interrupt(&mut self) -> bool;
    fn interrupt_pending(&self) -> bool;
    fn clock_info(&self) -> ClockInfo;
}

#[derive(Clone, Copy, PartialEq, Debug, strum::Display, strum::EnumString)]
pub enum NativeVectorTable {
    #[strum(serialize = "cop")]
    Cop = 0xFFE4,
    #[strum(serialize = "break", serialize = "brk")]
    Break = 0xFFE6,
    #[strum(serialize = "nmi")]
    Nmi = 0xFFEA,
    #[strum(serialize = "irq")]
    Irq = 0xFFEE,
}

#[derive(Default)]
struct VariableLengthRegister {
    value: u16,
}

impl VariableLengthRegister {
    fn set<T: UInt>(&mut self, value: T) {
        match T::SIZE {
            UIntSize::U8 => {
                self.value.set_bits(0..8, value.to_u8() as u16);
            }
            UIntSize::U16 => {
                self.value = value.to_u16();
            }
        }
    }

    fn get<T: UInt>(&self) -> T {
        T::from_u16(self.value)
    }
}

#[allow(dead_code)]
enum EmuVectorTable {
    Cop = 0xFFF4,
    Break = 0xFFF6,
    Nmi = 0xFFFA,
    Reset = 0xFFFC,
    Irq = 0xFFFE,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    pub fn variable_length_register() {
        let mut reg = VariableLengthRegister { value: 0 };
        reg.set(0x1234_u16);
        assert_eq!(reg.get::<u8>(), 0x34);
        assert_eq!(reg.get::<u16>(), 0x1234);
        // Writing the register in u8 mode, will only overwrite the low byte
        reg.set(0xFF_u8);
        assert_eq!(reg.get::<u8>(), 0xFF);
        assert_eq!(reg.get::<u16>(), 0x12FF);
    }

    #[test]
    fn wai_wait_on_test_bus_hits_cycle_cap() {
        use crate::common::debug_events::test::mock_collector;
        use crate::common::test_bus::TestBus;

        let mut bus = TestBus::default();
        bus.memory.set(AddressU24::new(0, 0x8000), 0xCB);
        let mut cpu = Cpu::new(bus, mock_collector());
        cpu.pc = AddressU24::new(0, 0x8000);
        cpu.step();
        assert_eq!(cpu.execution_state, ExecutionState::Waiting);
        cpu.step();
        assert_eq!(cpu.execution_state, ExecutionState::Running);
    }
}
