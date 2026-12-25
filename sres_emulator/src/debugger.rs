//! `Debugger` breakpoints, log points, unimplemented hit counts, and a 16384-event `DebugEvent` ring.
//! `enable()`/`disable()` are the only writers of process-wide `DEBUG_EVENTS_ENABLED`.
//! `CpuMemoryWrite`/`Read` ranges with `end <= 0x10000` also match the offset on banks `$00–$3F` and `$80–$BF`.

use std::collections::HashMap;
use std::fmt::Display;
use std::fmt::UpperHex;
use std::ops::Range;
use std::str::FromStr;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::sync::Mutex;

use num_traits::PrimInt;

pub use crate::apu::ApuBusEvent;
pub use crate::apu::ApuDebug;
use crate::common::address::AddressU24;
use crate::common::debug_events::DebugErrorCollector;
use crate::common::debug_events::DebugEventCollector;
use crate::common::debug_events::DEBUG_EVENTS_ENABLED;
use crate::common::unimplemented::UnimplementedBehavior;
use crate::common::util::RingBuffer;
pub use crate::components::cpu::CpuEvent;
pub use crate::components::cpu::CpuState;
pub use crate::components::cpu::NativeVectorTable;
pub use crate::components::ppu::BackgroundId;
pub use crate::components::ppu::PpuDebug;
pub use crate::components::ppu::VramRenderSelection;
pub use crate::components::s_dsp::AudioRingBuffer;
pub use crate::components::s_dsp::Flg;
pub use crate::components::s_dsp::GainMode;
pub use crate::components::s_dsp::SDspDebug;
pub use crate::components::s_dsp::Voice;
pub use crate::components::s_dsp::OUTX_BUFFER_SIZE;
pub use crate::components::spc700::Spc700Event;
pub use crate::components::spc700::Spc700State;
pub use crate::main_bus::mmio_register_address;
pub use crate::main_bus::mmio_register_name;
pub use crate::main_bus::MainBusEvent;

/// One logged CPU or SPC700 instruction step from the debugger trace buffer.
#[derive(Clone, Debug, PartialEq)]
pub enum TraceStep {
    Cpu(CpuState),
    Spc700(Spc700State),
}

impl std::fmt::Display for TraceStep {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            TraceStep::Cpu(state) => write!(f, "{state}"),
            TraceStep::Spc700(state) => write!(f, "{state}"),
        }
    }
}

#[derive(Clone, Debug, PartialEq, strum::Display)]
pub enum DebugEvent {
    Cpu(CpuEvent),
    MainBus(MainBusEvent),
    ApuBus(ApuBusEvent),
    Spc700(Spc700Event),
    Error(String),
    Unimplemented(UnimplementedBehavior),
}

#[derive(Clone, PartialEq, Debug)]
pub enum EventFilter {
    CpuProgramCounter(Range<u32>),
    CpuInstruction(String),
    CpuMemoryRead(Range<u32>),
    CpuStep,
    CpuMemoryWrite(Range<u32>),
    ExecutionError,
    Interrupt(Option<NativeVectorTable>),
    Spc700Step,
    Spc700ProgramCounter(Range<u16>),
    Spc700MemoryRead(Range<u16>),
    Spc700MemoryWrite(Range<u16>),
    Unimplemented,
}

/// 24-bit match, plus 16-bit register ranges on SNES MMIO mirror banks.
/// `$7E2100` (WRAM) does not match `0x2100..0x2140`.
fn cpu_memory_in_range(addr: AddressU24, range: &Range<u32>) -> bool {
    if range.contains(&u32::from(addr)) {
        return true;
    }
    range.end <= 0x10000
        && matches!(addr.bank, 0x00..=0x3F | 0x80..=0xBF)
        && range.contains(&(addr.offset as u32))
}

impl EventFilter {
    pub fn matches(&self, event: &DebugEvent) -> bool {
        use DebugEvent::*;
        use EventFilter::*;
        match (self, event) {
            (CpuStep, Cpu(CpuEvent::Step(_))) => true,
            (CpuProgramCounter(range), Cpu(CpuEvent::Step(cpu))) => {
                range.contains(&u32::from(cpu.instruction.address))
            }
            (CpuInstruction(instr), Cpu(CpuEvent::Step(cpu))) => {
                instr == &cpu.instruction.operation
            }
            (CpuMemoryRead(range), MainBus(MainBusEvent::Read(addr, _, _))) => {
                cpu_memory_in_range(*addr, range)
            }
            (CpuMemoryWrite(range), MainBus(MainBusEvent::Write(addr, _, _))) => {
                cpu_memory_in_range(*addr, range)
            }
            (ExecutionError, Error(_)) => true,
            (Interrupt(expected_handler), Cpu(CpuEvent::Interrupt(handler))) => {
                if let Some(expected_handler) = expected_handler {
                    expected_handler == handler
                } else {
                    true
                }
            }
            (Spc700Step, Spc700(Spc700Event::Step(_))) => true,
            (Spc700ProgramCounter(range), Spc700(Spc700Event::Step(spc))) => {
                range.contains(&spc.instruction.address.0)
            }
            (Spc700MemoryRead(range), ApuBus(ApuBusEvent::Read(addr, _))) => {
                range.contains(&addr.0)
            }
            (Spc700MemoryWrite(range), ApuBus(ApuBusEvent::Write(addr, _))) => {
                range.contains(&addr.0)
            }
            (EventFilter::Unimplemented, DebugEvent::Unimplemented(_)) => true,

            _ => false,
        }
    }
}

impl FromStr for EventFilter {
    type Err = anyhow::Error;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        use EventFilter::*;
        let (key, arg) = s.split_once(' ').unwrap_or((s, ""));
        Ok(match key.to_lowercase().as_str() {
            "pc" => CpuProgramCounter(parse_range(arg)?),
            "irq" => Interrupt(if arg.is_empty() {
                None
            } else {
                Some(NativeVectorTable::from_str(arg)?)
            }),
            "r" => CpuMemoryRead(parse_range(arg)?),
            "w" => CpuMemoryWrite(parse_range(arg)?),
            "s-pc" => Spc700ProgramCounter(parse_range(arg)?),
            "step" => CpuStep,
            "s-step" => Spc700Step,
            "unimplemented" => Unimplemented,
            &_ => CpuInstruction(s.to_string()),
        })
    }
}

impl Display for EventFilter {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        use EventFilter::*;
        match self {
            CpuStep => write!(f, "step"),
            CpuProgramCounter(range) => write!(f, "pc{}", format_range(range)),
            CpuInstruction(s) => write!(f, "{s}"),
            CpuMemoryRead(range) => write!(f, "r{}", format_range(range)),
            CpuMemoryWrite(range) => write!(f, "w{}", format_range(range)),
            ExecutionError => write!(f, "error"),
            Interrupt(handler) => {
                if let Some(handler) = handler {
                    write!(f, "irq {handler}")
                } else {
                    write!(f, "irq")
                }
            }
            Spc700Step => write!(f, "s-step"),
            Spc700ProgramCounter(range) => write!(f, "spc-pc{}", format_range(range)),
            Spc700MemoryRead(range) => write!(f, "spc-r{}", format_range(range)),
            Spc700MemoryWrite(range) => write!(f, "spc-w{}", format_range(range)),
            Unimplemented => write!(f, "unimplemented"),
        }
    }
}

pub struct BreakReason {
    pub trigger: EventFilter,
    pub event: DebugEvent,
}

pub enum MemoryAccess {
    Read(AddressU24),
    Write(AddressU24, u8),
}

impl MemoryAccess {
    pub fn addr(&self) -> AddressU24 {
        match self {
            MemoryAccess::Read(addr) => *addr,
            MemoryAccess::Write(addr, _) => *addr,
        }
    }
}

#[allow(clippy::enum_variant_names)]
#[derive(Clone, PartialEq)]
pub enum Trigger {
    ProgramCounter(Range<u32>),
    CpuMemoryRead(Range<u32>),
    CpuMemoryWrite(Range<u32>),
    ExecutionError,
    Interrupt(NativeVectorTable),
}

pub type DebuggerRef = Arc<Mutex<Debugger>>;

/// The number of events the Debugger can store.
/// This has to be quite large, since during a DMA we can generate a lot of events
/// on a single CPU step.
pub const LOG_BUFFER_SIZE: usize = 16384;

pub struct Debugger {
    pub log_points: Vec<EventFilter>,
    pub break_points: Vec<EventFilter>,
    pub log: RingBuffer<DebugEvent, LOG_BUFFER_SIZE>,
    break_reason: Option<BreakReason>,
    enabled: bool,
    unimplemented_counts: HashMap<UnimplementedBehavior, u64>,
}

impl Debugger {
    pub fn new() -> DebuggerRef {
        Arc::new(Mutex::new(Debugger {
            log_points: Vec::new(),
            break_points: Vec::new(),
            log: RingBuffer::default(),
            break_reason: None,
            enabled: false,
            unimplemented_counts: HashMap::new(),
        }))
    }

    pub fn enabled(&self) -> bool {
        self.enabled
    }

    pub fn enable(&mut self) {
        self.enabled = true;
        DEBUG_EVENTS_ENABLED.store(true, Ordering::Relaxed);
    }

    pub fn disable(&mut self) {
        self.enabled = false;
        DEBUG_EVENTS_ENABLED.store(false, Ordering::Relaxed);
    }

    /// Frontend facing API
    pub fn cpu_trace(&self) -> impl Iterator<Item = &CpuState> {
        self.log.iter().filter_map(|line| match line {
            DebugEvent::Cpu(CpuEvent::Step(cpu)) => Some(cpu),
            _ => None,
        })
    }

    /// Removes matching events from the log (in order) and returns them. Events for which
    /// `select` returns `None` are kept in the log.
    pub fn drain_events<T>(&mut self, mut select: impl FnMut(&DebugEvent) -> Option<T>) -> Vec<T> {
        let mut out = Vec::new();
        self.log.stack.retain(|event| match select(event) {
            Some(value) => {
                out.push(value);
                false
            }
            None => true,
        });
        out
    }

    pub fn drain_cpu_steps(&mut self) -> Vec<CpuState> {
        self.drain_events(|e| match e {
            DebugEvent::Cpu(CpuEvent::Step(state)) => Some(state.clone()),
            _ => None,
        })
    }

    pub fn drain_spc700_steps(&mut self) -> Vec<Spc700State> {
        self.drain_events(|e| match e {
            DebugEvent::Spc700(Spc700Event::Step(state)) => Some(state.clone()),
            _ => None,
        })
    }

    /// Removes the **oldest** logged trace event. The ring buffer stores newest events at the
    /// front (`push_front`), so this uses `pop_back`.
    pub fn pop_oldest_trace_step(&mut self) -> Option<TraceStep> {
        let event = self.log.stack.pop_back()?;
        Some(match event {
            DebugEvent::Cpu(CpuEvent::Step(state)) => TraceStep::Cpu(state),
            DebugEvent::Spc700(Spc700Event::Step(state)) => TraceStep::Spc700(state),
            _ => {
                panic!(
                    "pop_oldest_trace_step: unexpected DebugEvent (enable only CpuStep and Spc700Step log points)"
                );
            }
        })
    }

    pub fn take_break_reason(&mut self) -> Option<BreakReason> {
        self.break_reason.take()
    }

    pub fn has_break_point(&self, trigger: &EventFilter) -> bool {
        self.break_points.iter().any(|t| t == trigger)
    }

    pub fn add_break_point(&mut self, trigger: EventFilter) {
        if !self.has_break_point(&trigger) {
            self.break_points.push(trigger);
        }
    }

    pub fn remove_break_point(&mut self, trigger: &EventFilter) {
        self.break_points.retain(|t| t != trigger)
    }

    pub fn toggle_break_point(&mut self, trigger: EventFilter) {
        if self.has_break_point(&trigger) {
            self.remove_break_point(&trigger)
        } else {
            self.add_break_point(trigger)
        }
    }

    pub fn has_log_point(&self, trigger: &EventFilter) -> bool {
        self.log_points.iter().any(|t| t == trigger)
    }

    pub fn add_log_point(&mut self, trigger: EventFilter) {
        if !self.has_log_point(&trigger) {
            self.log_points.push(trigger);
        }
    }

    pub fn clear_log_points(&mut self) {
        self.log_points.clear();
    }

    pub fn remove_log_point(&mut self, trigger: &EventFilter) {
        self.log_points.retain(|t| t != trigger)
    }

    pub fn toggle_log_point(&mut self, trigger: EventFilter) {
        if self.has_log_point(&trigger) {
            self.remove_log_point(&trigger)
        } else {
            self.add_log_point(trigger)
        }
    }

    pub fn unimplemented_hits(&self) -> Vec<(UnimplementedBehavior, u64)> {
        let mut hits: Vec<_> = self
            .unimplemented_counts
            .iter()
            .map(|(behavior, count)| (*behavior, *count))
            .collect();
        hits.sort_by(|a, b| {
            b.1.cmp(&a.1)
                .then_with(|| a.0.to_string().cmp(&b.0.to_string()))
        });
        hits
    }

    pub fn clear_unimplemented_counts(&mut self) {
        self.unimplemented_counts.clear();
    }

    fn collect_debug_event(&mut self, event: DebugEvent) {
        let break_trigger = self
            .break_points
            .iter()
            .find(|log_filter| log_filter.matches(&event));
        if let Some(break_trigger) = break_trigger {
            self.break_reason = Some(BreakReason {
                event: event.clone(),
                trigger: break_trigger.clone(),
            });
        }

        if self
            .log_points
            .iter()
            .any(|log_filter| log_filter.matches(&event))
        {
            self.log.push(event);
        }
    }
}

impl DebugErrorCollector for Debugger {
    #[cold]
    fn on_error(&mut self, message: String) {
        self.collect_debug_event(DebugEvent::Error(message));
    }

    #[cold]
    fn on_unimplemented(&mut self, behavior: UnimplementedBehavior) {
        *self.unimplemented_counts.entry(behavior).or_insert(0) += 1;
        self.collect_debug_event(DebugEvent::Unimplemented(behavior));
    }
}

impl DebugEventCollector<ApuBusEvent> for Debugger {
    #[cold]
    fn on_event(&mut self, event: ApuBusEvent) {
        self.collect_debug_event(DebugEvent::ApuBus(event));
    }
}

impl DebugEventCollector<Spc700Event> for Debugger {
    #[cold]
    fn on_event(&mut self, event: Spc700Event) {
        self.collect_debug_event(DebugEvent::Spc700(event));
    }
}

impl DebugEventCollector<CpuEvent> for Debugger {
    #[cold]
    fn on_event(&mut self, event: CpuEvent) {
        self.collect_debug_event(DebugEvent::Cpu(event));
    }
}

impl DebugEventCollector<MainBusEvent> for Debugger {
    #[cold]
    fn on_event(&mut self, event: MainBusEvent) {
        self.collect_debug_event(DebugEvent::MainBus(event));
    }
}

impl DebugEventCollector<()> for Debugger {
    #[cold]
    fn on_event(&mut self, _event: ()) {}
}

/// Parses a hex 1234:5678 range string into a Range<u32>
fn parse_range<T: PrimInt + UpperHex>(s: &str) -> anyhow::Result<Range<T>> {
    let split = s.split_once(':');
    if let Some((left, right)) = split {
        let start = if left.is_empty() {
            T::zero()
        } else {
            T::from_str_radix(left, 16).map_err(|_| anyhow::anyhow!("Invalid range"))?
            // TODO: better error message
        };
        let end = if right.is_empty() {
            T::max_value()
        } else {
            T::one() + T::from_str_radix(right, 16).map_err(|_| anyhow::anyhow!("Invalid range"))?
        };
        Ok(Range { start, end })
    } else if s.is_empty() {
        Ok(Range {
            start: T::zero(),
            end: T::max_value(),
        })
    } else {
        let value = T::from_str_radix(s, 16).map_err(|_| anyhow::anyhow!("Invalid range"))?;
        Ok(Range {
            start: value,
            end: value + T::one(),
        })
    }
}

/// Formats a Range<UInt> into the same format as [parse_range]
fn format_range<T: PrimInt + UpperHex>(range: &Range<T>) -> String {
    if range.start == T::zero() && range.end == T::max_value() {
        "".to_string()
    } else if range.start + T::one() == range.end {
        format!(" {:X}", range.start)
    } else if range.start == T::zero() {
        format!(" :{:X}", range.end - T::one())
    } else if range.end == T::max_value() {
        format!(" {:X}:", range.start)
    } else {
        format!(" {:X}:{:X}", range.start, range.end - T::one())
    }
}

#[cfg(test)]
mod test {
    use super::*;

    #[test]
    fn test_parse_range() {
        assert_eq!(parse_range("2:6").unwrap(), 2..7);
        assert_eq!(parse_range("2:").unwrap(), 2..u32::MAX);
        assert_eq!(parse_range(":6").unwrap(), 0..7);
        assert_eq!(parse_range("6").unwrap(), 6..7);
        assert_eq!(parse_range("").unwrap(), 0..u32::MAX);
    }

    #[test]
    fn test_format_range() {
        assert_eq!(format_range(&(0..0x10)), " :F");
        assert_eq!(format_range(&(0x6..0x7)), " 6");
        assert_eq!(format_range(&(0x6..0x10)), " 6:F");
        assert_eq!(format_range(&(0..u32::MAX)), "");
    }

    #[test]
    fn test_trace_filter_format() {
        let check_format = |filter: &str, expected: EventFilter| {
            assert_eq!(format!("{}", expected), filter);
            assert_eq!(filter.parse::<EventFilter>().unwrap(), expected);
        };

        use EventFilter::*;
        check_format("pc 0", CpuProgramCounter(0..1));
        check_format("jmp", CpuInstruction("jmp".to_string()));
        check_format("irq nmi", Interrupt(Some(NativeVectorTable::Nmi)));
        check_format("r 10:1F", CpuMemoryRead(0x10..0x20));
        check_format("w", CpuMemoryWrite(0..u32::MAX));
        check_format("unimplemented", Unimplemented);
    }

    #[test]
    fn cpu_memory_matches_ppu_register_mirrors() {
        let write_filter = EventFilter::CpuMemoryWrite(0x2100..0x2140);
        let read_filter = EventFilter::CpuMemoryRead(0x2100..0x2140);
        let write = |bank, offset| {
            DebugEvent::MainBus(MainBusEvent::Write(AddressU24::new(bank, offset), 0x00, 0))
        };
        let read = |bank, offset| {
            DebugEvent::MainBus(MainBusEvent::Read(AddressU24::new(bank, offset), 0x00, 0))
        };
        for event in [
            write(0x00, 0x2122),
            write(0x80, 0x2122),
            write(0x01, 0x2100),
        ] {
            assert!(write_filter.matches(&event));
        }
        for event in [read(0x00, 0x2122), read(0x80, 0x2122), read(0x01, 0x2100)] {
            assert!(read_filter.matches(&event));
        }
        assert!(!write_filter.matches(&write(0x7E, 0x2122)));
        assert!(!read_filter.matches(&read(0x7E, 0x2122)));
        assert!(!write_filter.matches(&write(0x00, 0x2140)));
        assert!(!read_filter.matches(&read(0x00, 0x2140)));
        assert!(!write_filter.matches(&write(0x00, 0x4200)));
        assert!(!read_filter.matches(&read(0x00, 0x4200)));

        let wram_write = EventFilter::CpuMemoryWrite(0x7E2100..0x7E2140);
        let wram_read = EventFilter::CpuMemoryRead(0x7E2100..0x7E2140);
        assert!(wram_write.matches(&write(0x7E, 0x2122)));
        assert!(wram_read.matches(&read(0x7E, 0x2122)));
        assert!(!wram_write.matches(&write(0x00, 0x2122)));
        assert!(!wram_read.matches(&read(0x00, 0x2122)));
    }

    #[test]
    fn unimplemented_hits_count_and_break() {
        let debugger = Debugger::new();
        let mut d = debugger.lock().unwrap();
        d.enable();
        d.on_unimplemented(UnimplementedBehavior::SerialJoypadRead);
        d.on_unimplemented(UnimplementedBehavior::SerialJoypadRead);
        d.on_unimplemented(UnimplementedBehavior::PpuStat77Read);
        assert_eq!(
            d.unimplemented_hits(),
            vec![
                (UnimplementedBehavior::SerialJoypadRead, 2),
                (UnimplementedBehavior::PpuStat77Read, 1),
            ]
        );
        assert!(d.take_break_reason().is_none());
        assert!(d
            .log
            .iter()
            .all(|e| !matches!(e, DebugEvent::Unimplemented(_))));

        d.add_break_point(EventFilter::Unimplemented);
        d.on_unimplemented(UnimplementedBehavior::PpuStat78Read);
        let reason = d.take_break_reason().expect("break on unimplemented");
        assert_eq!(reason.trigger, EventFilter::Unimplemented);
        assert_eq!(
            reason.event,
            DebugEvent::Unimplemented(UnimplementedBehavior::PpuStat78Read)
        );
        assert!(d
            .log
            .iter()
            .all(|e| !matches!(e, DebugEvent::Unimplemented(_))));
        d.disable();
    }

    #[test]
    fn unimplemented_gated_by_debug_events_enabled() {
        use crate::common::debug_events::DebugEventCollectorRef;

        let debugger = Debugger::new();
        let collector: DebugEventCollectorRef<()> = DebugEventCollectorRef(debugger.clone());
        collector.on_unimplemented(UnimplementedBehavior::SerialJoypadRead);
        assert!(debugger.lock().unwrap().unimplemented_hits().is_empty());

        debugger.lock().unwrap().enable();
        collector.on_unimplemented(UnimplementedBehavior::SerialJoypadRead);
        assert_eq!(
            debugger.lock().unwrap().unimplemented_hits(),
            vec![(UnimplementedBehavior::SerialJoypadRead, 1)]
        );
        debugger.lock().unwrap().disable();
    }

    #[test]
    fn peek_does_not_count_unimplemented() {
        use crate::common::bus::Bus;

        let mut system = crate::System::new();
        system.debugger().enable();
        let addr = AddressU24::new(0x00, 0x4016);
        let _ = system.cpu.bus.peek_u8(addr);
        assert!(system.debugger().unimplemented_hits().is_empty());

        let _ = system.cpu.bus.bus_read(addr);
        assert_eq!(
            system.debugger().unimplemented_hits(),
            vec![(UnimplementedBehavior::SerialJoypadRead, 1)]
        );
        system.debugger().disable();
    }

    #[test]
    fn ppu_named_hits_and_stat77_peek_silent() {
        use crate::common::bus::BusDeviceU24;
        use crate::common::debug_events::DebugEventCollectorRef;
        use crate::components::ppu::Ppu;

        let debugger = Debugger::new();
        debugger.lock().unwrap().enable();
        let mut ppu = Ppu::with_collector(DebugEventCollectorRef(debugger.clone()));
        ppu.write(AddressU24::new(0, 0x2105), 4);
        let _ = ppu.peek(AddressU24::new(0, 0x213E));
        {
            let hits = debugger.lock().unwrap().unimplemented_hits();
            assert!(hits.contains(&(UnimplementedBehavior::PpuBgMode4, 1)));
            assert!(hits.contains(&(UnimplementedBehavior::PpuOffsetPerTile, 1)));
            assert!(!hits
                .iter()
                .any(|(b, _)| *b == UnimplementedBehavior::PpuStat77Read));
        }
        let _ = ppu.read(AddressU24::new(0, 0x213E));
        assert!(debugger
            .lock()
            .unwrap()
            .unimplemented_hits()
            .contains(&(UnimplementedBehavior::PpuStat77Read, 1)));
        debugger.lock().unwrap().disable();
    }

    #[test]
    fn clock_write_only_mmio_does_not_panic() {
        let mut system = crate::System::new();
        system.debugger().enable();
        system.debugger().add_log_point(EventFilter::ExecutionError);
        let _ = system.cpu.bus.bus_read(AddressU24::new(0, 0x4200));
        system.cpu.bus.bus_write(AddressU24::new(0, 0x4210), 0);
        assert!(system.debugger().unimplemented_hits().is_empty());
        assert!(system
            .debugger()
            .log
            .iter()
            .all(|e| !matches!(e, DebugEvent::Error(_))));
        system.debugger().disable();
    }

    #[test]
    fn unknown_register_is_error() {
        use crate::common::bus::Bus;

        let mut system = crate::System::new();
        system.debugger().enable();
        system.debugger().add_log_point(EventFilter::ExecutionError);
        let addr = AddressU24::new(0x00, 0x2200);

        let _ = system.cpu.bus.peek_u8(addr);
        assert!(system.debugger().unimplemented_hits().is_empty());
        assert!(system
            .debugger()
            .log
            .iter()
            .all(|e| !matches!(e, DebugEvent::Error(_))));

        let _ = system.cpu.bus.bus_read(addr);
        system.cpu.bus.bus_write(addr, 0);
        assert!(system.debugger().unimplemented_hits().is_empty());
        assert!(system
            .debugger()
            .log
            .iter()
            .any(|e| matches!(e, DebugEvent::Error(_))));
        system.debugger().disable();
    }

    #[test]
    fn ppu_unknown_offset_is_error_not_unimplemented() {
        use crate::common::bus::BusDeviceU24;
        use crate::common::debug_events::DebugEventCollectorRef;
        use crate::components::ppu::Ppu;

        let debugger = Debugger::new();
        debugger.lock().unwrap().enable();
        debugger
            .lock()
            .unwrap()
            .add_log_point(EventFilter::ExecutionError);
        let mut ppu = Ppu::with_collector(DebugEventCollectorRef(debugger.clone()));

        for offset in 0x2100..=0x2133 {
            let _ = ppu.read(AddressU24::new(0, offset));
        }
        for offset in 0x2134..=0x213F {
            ppu.write(AddressU24::new(0, offset), 0xFF);
        }
        let _ = ppu.peek(AddressU24::new(0, 0x2000));
        {
            let mut d = debugger.lock().unwrap();
            assert!(d.unimplemented_hits().is_empty());
            assert!(d
                .drain_events(|e| match e {
                    DebugEvent::Error(_) => Some(()),
                    _ => None,
                })
                .is_empty());
        }

        let _ = ppu.read(AddressU24::new(0, 0x2000));
        ppu.write(AddressU24::new(0, 0x2140), 0);
        {
            let mut d = debugger.lock().unwrap();
            assert!(d.unimplemented_hits().is_empty());
            let errors = d.drain_events(|e| match e {
                DebugEvent::Error(msg) => Some(msg.clone()),
                _ => None,
            });
            assert_eq!(errors.len(), 2, "{errors:?}");
            assert!(errors.iter().any(|e| e.contains("2000")), "{errors:?}");
            assert!(errors.iter().any(|e| e.contains("2140")), "{errors:?}");
        }
        debugger.lock().unwrap().disable();
    }

    #[test]
    fn dsp_unused_is_not_unknown_or_unimplemented() {
        use crate::common::debug_events::DebugEventCollectorRef;
        use crate::components::s_dsp::SDsp;

        let debugger = Debugger::new();
        debugger.lock().unwrap().enable();
        debugger
            .lock()
            .unwrap()
            .add_log_point(EventFilter::ExecutionError);
        let mut s_dsp = SDsp::new(DebugEventCollectorRef(debugger.clone()));

        s_dsp.write_register(0x1D, 0xAB);
        s_dsp.write_register(0x0A, 0xCD);
        s_dsp.write_register(0x0B, 0xEF);
        s_dsp.write_register(0x0E, 0x11);
        {
            let mut d = debugger.lock().unwrap();
            assert!(d.unimplemented_hits().is_empty());
            assert!(d
                .drain_events(|e| match e {
                    DebugEvent::Error(_) => Some(()),
                    _ => None,
                })
                .is_empty());
        }

        s_dsp.write_register(0x0C, 0x00);
        {
            let mut d = debugger.lock().unwrap();
            assert_eq!(
                d.unimplemented_hits(),
                vec![(UnimplementedBehavior::DspMvol, 1)]
            );
            assert!(d
                .drain_events(|e| match e {
                    DebugEvent::Error(_) => Some(()),
                    _ => None,
                })
                .is_empty());
        }

        s_dsp.write_register(0x80, 0x34);
        let _ = s_dsp.read_register(0x80);
        {
            let mut d = debugger.lock().unwrap();
            assert_eq!(
                d.unimplemented_hits(),
                vec![(UnimplementedBehavior::DspMvol, 1)]
            );
            let errors = d.drain_events(|e| match e {
                DebugEvent::Error(msg) => Some(msg.clone()),
                _ => None,
            });
            assert_eq!(errors.len(), 2, "{errors:?}");
            assert!(
                errors
                    .iter()
                    .all(|e| e.contains("unknown S-DSP register $80")),
                "{errors:?}"
            );
        }
        debugger.lock().unwrap().disable();
    }
}
