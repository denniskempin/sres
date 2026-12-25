//! `System` orchestration: `Cpu<MainBusImpl<Ppu, Apu>>`, `DebuggerRef`, and pending `Framebuffer`.
//! `execute_*` runs `step()` and latches the framebuffer on vblank rise (`consume_vblank`).
mod apu;
pub mod common;
#[cfg(any(test, feature = "test_util"))]
pub mod components;
#[cfg(not(any(test, feature = "test_util")))]
mod components;
pub mod controller;
pub mod debugger;
mod main_bus;

use std::ops::Deref;
use std::sync::MutexGuard;

pub use apu::AudioBuffer;
pub use apu::APU_SAMPLE_RATE;
pub use components::cartridge::Cartridge;
pub use components::ppu::Framebuffer;
pub use controller::StandardController;
pub use debugger::TraceStep;

use crate::apu::Apu;
use crate::apu::ApuDebug;
use crate::common::address::AddressU24;
use crate::common::address::InstructionMeta;
use crate::common::bus::Bus;
use crate::common::clock::ClockInfo;
use crate::components::cpu::Cpu;
use crate::components::cpu::CpuState;
use crate::components::cpu::MainBus;
use crate::components::ppu::Ppu;
use crate::components::ppu::PpuDebug;
use crate::debugger::BreakReason;
use crate::debugger::Debugger;
use crate::debugger::DebuggerRef;
use crate::debugger::EventFilter;
use crate::main_bus::MainBusImpl;

pub enum ExecutionResult {
    Normal,
    Halt,
    Break(BreakReason),
}

/// Iterates CPU and SPC700 trace steps in chronological order from the debugger log.
/// When the log has no steps, runs one CPU instruction (see [`System::execute_one_instruction`]).
///
/// Created with [`SystemDebug::trace_step_iter`].
pub struct TraceStepIter<'a> {
    system: &'a mut System,
    was_enabled: bool,
    saved_log_points: Vec<EventFilter>,
}

impl Drop for TraceStepIter<'_> {
    fn drop(&mut self) {
        let mut debugger = self.system.debugger();
        debugger.with_log_points_mut(|lp| {
            *lp = std::mem::take(&mut self.saved_log_points);
        });
        if self.was_enabled {
            debugger.enable();
        } else {
            debugger.disable();
        }
    }
}

impl Iterator for TraceStepIter<'_> {
    type Item = TraceStep;

    fn next(&mut self) -> Option<Self::Item> {
        loop {
            if let Some(step) = self.system.debugger().pop_oldest_trace_step() {
                return Some(step);
            }
            if self.system.cpu.halted() {
                return None;
            }
            self.system.execute_one_instruction();
        }
    }
}

pub struct System {
    cpu: Cpu<MainBusImpl<Ppu, Apu>>,
    debugger: DebuggerRef,
    has_pending_video_frame: bool,
    pending_video_frame: Framebuffer,
}

impl System {
    #[allow(clippy::new_without_default)]
    pub fn new() -> Self {
        Self::with_cartridge(&Cartridge::default())
    }

    pub fn with_cartridge(cartridge: &Cartridge) -> Self {
        let debugger = Debugger::new();
        Self::with_cpu(
            Cpu::new(
                MainBusImpl::new(
                    cartridge,
                    Ppu::with_collector(Debugger::collector(&debugger)),
                    Apu::new(
                        Debugger::collector(&debugger),
                        Debugger::collector(&debugger),
                        Debugger::collector(&debugger),
                    ),
                    Debugger::collector(&debugger),
                ),
                Debugger::collector(&debugger),
            ),
            debugger,
        )
    }

    pub(crate) fn with_cpu(cpu: Cpu<MainBusImpl<Ppu, Apu>>, debugger: DebuggerRef) -> Self {
        let mut system = System {
            cpu,
            debugger,
            has_pending_video_frame: false,
            pending_video_frame: Framebuffer::default(),
        };
        system.cpu.reset();
        system
    }

    fn execute_until<F>(&mut self, should_break: F) -> ExecutionResult
    where
        F: Fn(&Cpu<MainBusImpl<Ppu, Apu>>) -> bool,
    {
        loop {
            if self.cpu.halted() {
                return ExecutionResult::Halt;
            }

            self.step();

            if let Some(break_reason) = self.debugger().take_break_reason() {
                return ExecutionResult::Break(break_reason);
            }

            if should_break(&self.cpu) {
                return ExecutionResult::Normal;
            }
        }
    }

    pub fn execute_one_instruction(&mut self) -> ExecutionResult {
        self.execute_until(|_| true)
    }

    pub fn execute_until_halt(&mut self) -> ExecutionResult {
        self.execute_until(|cpu| cpu.halted())
    }

    pub fn execute_frames(&mut self, count: u64) -> ExecutionResult {
        let target_frame = self.cpu.bus.clock_info().f + count;
        self.execute_until(|cpu| cpu.bus.clock_info().f >= target_frame)
    }

    pub fn execute_scanlines(&mut self, count: u64) -> ExecutionResult {
        let target_scanline = self.cpu.bus.clock_info().total_scanlines() + count;
        self.execute_until(|cpu| cpu.bus.clock_info().total_scanlines() >= target_scanline)
    }

    pub fn execute_cycles(&mut self, count: u64) -> ExecutionResult {
        let target_master_clock = self.cpu.bus.clock_info().master_clock + count;
        self.execute_until(|cpu| cpu.bus.clock_info().master_clock >= target_master_clock)
    }

    pub fn execute_for_audio_samples(&mut self, count: usize) -> ExecutionResult {
        let target_sample_count = self.cpu.bus.apu.sample_buffer_size() + count;
        self.execute_until(|cpu| cpu.bus.apu.sample_buffer_size() >= target_sample_count)
    }

    pub fn execute_for_duration(&mut self, seconds: f64) -> ExecutionResult {
        use crate::apu::MASTER_CLOCK_FREQUENCY;
        let target_cycles = (seconds * MASTER_CLOCK_FREQUENCY as f64) as u64;
        self.execute_cycles(target_cycles)
    }

    pub fn clock_info(&self) -> ClockInfo {
        self.cpu.bus.clock_info()
    }

    pub fn update_joypads(&mut self, joy1: u16, joy2: u16) {
        self.cpu.bus.update_joypads(joy1, joy2);
    }

    pub fn swap_video_frame(&mut self, buffer: &mut Framebuffer) -> bool {
        if self.has_pending_video_frame {
            std::mem::swap(&mut self.pending_video_frame, buffer);
            self.has_pending_video_frame = false;
            true
        } else {
            false
        }
    }

    pub fn swap_audio_buffer(&mut self, buffer: &mut AudioBuffer) {
        self.cpu.bus.apu.swap_audio_buffer(buffer)
    }

    pub fn force_headless(&mut self) {
        self.cpu.bus.ppu.force_headless();
    }

    pub fn save_ppu_state(&self) -> Vec<u8> {
        self.cpu.bus.ppu.save_state()
    }

    pub fn reset(&mut self) {
        self.cpu.reset();
        self.has_pending_video_frame = false;
        self.pending_video_frame = Framebuffer::default();
    }

    pub fn debug_until(&mut self, event: EventFilter) -> ExecutionResult {
        let was_enabled = self.debugger().enabled();
        let had_break_point = self.debugger().has_break_point(&event);
        self.debugger().enable();
        self.debugger().add_break_point(event.clone());
        let result = loop {
            if self.cpu.halted() {
                break ExecutionResult::Halt;
            }

            self.step();

            if let Some(break_reason) = self.debugger().take_break_reason() {
                if break_reason.trigger == event {
                    break ExecutionResult::Normal;
                } else {
                    break ExecutionResult::Break(break_reason);
                }
            }
        };
        if !had_break_point {
            self.debugger().remove_break_point(&event);
        }
        if !was_enabled {
            self.debugger().disable();
        }

        result
    }

    fn step(&mut self) {
        self.cpu.step();

        if self.cpu.bus.consume_vblank() {
            self.cpu
                .bus
                .ppu
                .swap_framebuffer(&mut self.pending_video_frame);
            self.has_pending_video_frame = true;
        }
    }

    /// Writes a byte directly to the main bus without advancing the clock.
    #[cfg(any(test, feature = "test_util"))]
    pub fn debug_write_u8(&mut self, addr: AddressU24, value: u8) {
        self.cpu.bus.bus_write(addr, value);
    }

    /// Exposes debug information for investigating the system state.
    pub fn debug(&self) -> SystemDebug<'_> {
        SystemDebug { cpu: &self.cpu }
    }

    /// Exposes an interactive debugger to set break and log points.
    pub fn debugger(&self) -> MutexGuard<'_, Debugger> {
        self.debugger.deref().lock().unwrap()
    }
}

pub struct SystemCpuDebug<'a>(&'a Cpu<MainBusImpl<Ppu, Apu>>);

impl SystemCpuDebug<'_> {
    pub fn state(&self) -> CpuState {
        self.0.debug().state()
    }

    pub fn peek_next_operations(
        &self,
        count: usize,
    ) -> impl Iterator<Item = InstructionMeta<AddressU24>> + '_ {
        self.0.debug().peek_next_operations(count)
    }
}

pub struct SystemDebug<'a> {
    cpu: &'a Cpu<MainBusImpl<Ppu, Apu>>,
}

impl<'a> SystemDebug<'a> {
    pub fn cpu(&'a self) -> SystemCpuDebug<'a> {
        SystemCpuDebug(self.cpu)
    }

    pub fn peek_u8(&self, addr: AddressU24) -> Option<u8> {
        self.cpu.bus.peek_u8(addr)
    }

    pub fn ppu(&'a self) -> PpuDebug<'a> {
        self.cpu.bus.ppu.debug()
    }

    pub fn apu(&'a self) -> ApuDebug<'a> {
        self.cpu.bus.apu.debug()
    }

    /// Yields [`TraceStep`] events logged for [`EventFilter::CpuStep`] and [`EventFilter::Spc700Step`],
    /// oldest first. When the debugger log has no such events, advances emulation by one CPU instruction.
    ///
    /// Call this with `&mut` to the same [`System`] you use for [`System::debug`]; do not hold a
    /// [`SystemDebug`] from that system across this call (borrow conflict).
    pub fn trace_step_iter(system: &mut System) -> TraceStepIter<'_> {
        let (was_enabled, saved_log_points) = {
            let mut debugger = system.debugger();
            let was_enabled = debugger.enabled();
            let saved_log_points = debugger.log_points().to_vec();
            debugger.enable();
            debugger.clear_log_points();
            debugger.add_log_point(EventFilter::CpuStep);
            debugger.add_log_point(EventFilter::Spc700Step);
            (was_enabled, saved_log_points)
        };
        TraceStepIter {
            system,
            was_enabled,
            saved_log_points,
        }
    }

    pub fn cpu_step_iter(system: &mut System) -> impl Iterator<Item = CpuState> + '_ {
        let (was_enabled, saved_log_points) = {
            let mut debugger = system.debugger();
            let was_enabled = debugger.enabled();
            let saved_log_points = debugger.log_points().to_vec();
            debugger.enable();
            debugger.clear_log_points();
            debugger.add_log_point(EventFilter::CpuStep);
            (was_enabled, saved_log_points)
        };
        TraceStepIter {
            system,
            was_enabled,
            saved_log_points,
        }
        .map(|step| match step {
            TraceStep::Cpu(cpu) => cpu,
            TraceStep::Spc700(_) => panic!("Spc700 step in CPU step iterator"),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::common::address::AddressU24;
    use crate::common::bus::Bus;
    use crate::components::spc700::Spc700Bus;

    fn nop_loop_system() -> System {
        let mut rom = vec![0; 0x8000];
        // $8000: NOP; BRA -3
        rom[0] = 0xEA;
        rom[1] = 0x80;
        rom[2] = 0xFD;
        // LoRom reset vector ($00:FFFC -> ROM offset $7FFC) = $8000
        rom[0x7FFC] = 0x00;
        rom[0x7FFD] = 0x80;
        System::with_cartridge(&Cartridge::with_program(&rom))
    }

    #[test]
    fn mid_run_reset_clears_apu_and_multiplication_without_underflow() {
        let mut system = nop_loop_system();
        system.force_headless();

        // Advance one full frame so master_clock, APU samples, and SPC700 state are non-zero.
        system.execute_frames(1);
        assert!(system.clock_info().master_clock > 300_000);
        assert!(system.cpu.bus.apu.sample_buffer_size() > 0);
        let pre_reset_spc_cycle = system.cpu.bus.apu.spc700.bus.spc_cycle();
        assert!(pre_reset_spc_cycle > 1000);

        // Dirty multiplication, APUIO, DSP FLG, and APU $F0 TEST registers.
        system.cpu.bus.bus_write(AddressU24::new(0, 0x4202), 7);
        system.cpu.bus.bus_write(AddressU24::new(0, 0x4203), 9);
        assert_eq!(system.cpu.bus.peek_u8(AddressU24::new(0, 0x4216)), Some(63));
        system.cpu.bus.bus_write(AddressU24::new(0, 0x2140), 0xCC);
        system.cpu.bus.apu.spc700.bus.dsp.write_register(0x6C, 0x00);
        system.cpu.bus.apu.spc700.bus.ram[0x00F0] = 0xFF;

        // Mid-run reset must not underflow and must clear pending frame, multiplication, APU, and DSP.
        system.reset();
        let mut frame = Framebuffer::default();
        assert!(!system.swap_video_frame(&mut frame));
        assert_eq!(system.cpu.bus.peek_u8(AddressU24::new(0, 0x4216)), Some(0));
        assert_eq!(system.cpu.bus.peek_u8(AddressU24::new(0, 0x4217)), Some(0));
        assert_eq!(system.cpu.bus.apu.sample_buffer_size(), 0);
        assert_eq!(system.cpu.bus.apu.spc700.bus.channel_in, [0; 4]);
        assert_eq!(system.cpu.bus.apu.spc700.bus.channel_out, [0; 4]);
        assert_eq!(system.cpu.bus.apu.spc700.bus.ram[0x00F0], 0x0A);
        assert_eq!(system.debug().apu().dsp().flags().0, 0xE0);
        assert!(system.cpu.bus.apu.spc700.bus.spc_cycle() < pre_reset_spc_cycle);

        // Stepping another frame after reset must generate samples and advance the SPC700 again.
        let post_reset_spc_cycle = system.cpu.bus.apu.spc700.bus.spc_cycle();
        system.execute_frames(1);
        assert!(system.cpu.bus.apu.sample_buffer_size() > 0);
        assert!(system.cpu.bus.apu.spc700.bus.spc_cycle() > post_reset_spc_cycle);
    }

    #[test]
    fn execute_scanlines_wraps_across_frame_boundary() {
        let mut system = nop_loop_system();
        system.force_headless();

        assert!(matches!(
            system.execute_scanlines(261),
            ExecutionResult::Normal
        ));
        assert_eq!(system.clock_info().f, 0);
        assert_eq!(system.clock_info().v, 261);

        // Wrapping 261 -> 0 must not hang.
        assert!(matches!(
            system.execute_scanlines(1),
            ExecutionResult::Normal
        ));
        assert_eq!(system.clock_info().f, 1);
        assert_eq!(system.clock_info().v, 0);

        // Multi-frame scanline step also wraps cleanly.
        assert!(matches!(
            system.execute_scanlines(265),
            ExecutionResult::Normal
        ));
        assert_eq!(system.clock_info().f, 2);
        assert_eq!(system.clock_info().v, 3);
    }

    fn halt_after_two_nops_system() -> System {
        let mut rom = vec![0; 0x8000];
        // $8000: NOP; NOP; STP ($DB)
        rom[0] = 0xEA;
        rom[1] = 0xEA;
        rom[2] = 0xDB;
        rom[0x7FFC] = 0x00;
        rom[0x7FFD] = 0x80;
        System::with_cartridge(&Cartridge::with_program(&rom))
    }

    #[test]
    fn execute_one_instruction_and_until_halt() {
        let mut system = halt_after_two_nops_system();
        assert!(matches!(
            system.execute_one_instruction(),
            ExecutionResult::Normal
        ));
        assert_eq!(
            system.debug().cpu().state().instruction.address.offset,
            0x8001
        );

        // Reaching STP during execute_until_halt returns Normal.
        assert!(matches!(
            system.execute_until_halt(),
            ExecutionResult::Normal
        ));
        // Already halted returns Halt immediately.
        assert!(matches!(system.execute_until_halt(), ExecutionResult::Halt));
    }

    #[test]
    fn execute_cycles_duration_audio_samples_and_video_frame_swap() {
        let mut system = nop_loop_system();
        system.force_headless();

        let start = system.clock_info().master_clock;
        assert!(matches!(
            system.execute_cycles(500),
            ExecutionResult::Normal
        ));
        assert!(system.clock_info().master_clock >= start + 500);

        let before_dur = system.clock_info().master_clock;
        assert!(matches!(
            system.execute_for_duration(0.0001),
            ExecutionResult::Normal
        ));
        assert!(system.clock_info().master_clock > before_dur);

        let before_samples = system.cpu.bus.apu.sample_buffer_size();
        assert!(matches!(
            system.execute_for_audio_samples(4),
            ExecutionResult::Normal
        ));
        assert!(system.cpu.bus.apu.sample_buffer_size() >= before_samples + 4);

        let mut audio = AudioBuffer::new();
        system.swap_audio_buffer(&mut audio);
        assert!(audio.len() >= 4);

        assert!(matches!(system.execute_frames(1), ExecutionResult::Normal));
        let mut frame = Framebuffer::default();
        assert!(system.swap_video_frame(&mut frame));
        assert!(!system.swap_video_frame(&mut frame));
    }

    #[test]
    fn execute_until_breaks_and_debug_until_restores_state() {
        let mut system = nop_loop_system();
        let target = EventFilter::CpuProgramCounter(0x008001..=0x008001);

        // Debugger starts disabled.
        assert!(!system.debugger().enabled());
        assert!(matches!(
            system.debug_until(target.clone()),
            ExecutionResult::Normal
        ));
        // debug_until restores disabled state and removes temporary breakpoint.
        assert!(!system.debugger().enabled());
        assert!(!system.debugger().has_break_point(&target));
        assert_eq!(system.debugger().interest_mask(), 0);

        // Pre-existing breakpoint causes execute_until to return ExecutionResult::Break.
        system.debugger().enable();
        system.debugger().add_break_point(target.clone());
        match system.execute_cycles(1000) {
            ExecutionResult::Break(reason) => assert_eq!(reason.trigger, target),
            _ => panic!("expected ExecutionResult::Break"),
        }

        // debug_until preserves pre-existing breakpoint and enabled state.
        let other = EventFilter::CpuProgramCounter(0x008000..=0x008000);
        assert!(matches!(
            system.debug_until(other.clone()),
            ExecutionResult::Normal
        ));
        assert!(system.debugger().enabled());
        assert!(system.debugger().has_break_point(&target));
        assert!(!system.debugger().has_break_point(&other));
    }

    #[test]
    fn step_iterators_restore_debugger_state_on_early_drop() {
        use crate::common::debug_events::event_mask;

        let mut system = nop_loop_system();
        system.debugger().add_log_point(EventFilter::ExecutionError);
        assert!(!system.debugger().enabled());

        // Early drop after .take(2) must restore disabled state and saved log points.
        let cpu_steps: Vec<_> = SystemDebug::cpu_step_iter(&mut system).take(2).collect();
        assert_eq!(cpu_steps.len(), 2);
        assert_eq!(cpu_steps[0].instruction.address.offset, 0x8000);
        assert_eq!(cpu_steps[1].instruction.address.offset, 0x8001);
        assert!(!system.debugger().enabled());
        assert_eq!(
            system.debugger().log_points(),
            &[EventFilter::ExecutionError]
        );
        assert_eq!(system.debugger().interest_mask(), event_mask::NONE);

        // When enabled before iteration, early drop restores enabled state and recomputes interest.
        system.debugger().enable();
        let trace_steps: Vec<_> = SystemDebug::trace_step_iter(&mut system).take(2).collect();
        assert_eq!(trace_steps.len(), 2);
        assert!(system.debugger().enabled());
        assert_eq!(
            system.debugger().log_points(),
            &[EventFilter::ExecutionError]
        );
        assert_eq!(
            system.debugger().interest_mask(),
            event_mask::UNIMPLEMENTED | event_mask::ERROR
        );
    }
}
