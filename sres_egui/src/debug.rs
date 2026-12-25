//! `DebugUi` shell: `DebugCommand` stepping, panels, and `InternalLink` routing into `debug/` windows.
//! Starts on `DebugCommand::Pause`; `run_emulator` is the only debug-mode `System` driver.

mod apu;
mod cpu;
mod event;
mod log_viewer;
mod memory;
mod ppu;
mod syntax;
mod unimplemented;

use std::fmt::Debug;
use std::time::Duration;

use apu::ApuDebugWindow;
use egui::Color32;
use egui::Context;
use egui::RichText;
use egui::Ui;
use log_viewer::LogViewer;
use memory::MemoryViewer;
use ppu::PpuDebugWindow;
use sres_emulator::common::address::AddressU16;
use sres_emulator::common::address::AddressU24;
use sres_emulator::common::util::RingBuffer;
use sres_emulator::debugger::BreakReason;
use sres_emulator::ExecutionResult;
use sres_emulator::System;
use unimplemented::UnimplementedViewer;

use crate::util::Instant;

pub struct DebugUi {
    command: DebugCommand,
    alert: Alert,
    ppu_debug: PpuDebugWindow,
    apu_debug: ApuDebugWindow,
    memory_viewer: MemoryViewer,
    past_emulation_times: RingBuffer<Duration, 60>,
    log_viewer: LogViewer,
    unimplemented_viewer: UnimplementedViewer,
    selected_memory_location: InternalLink,
    break_reason: Option<BreakReason>,
    event_filter_input: event::EventFilterInputState,
}

impl DebugUi {
    pub fn new(ctx: &Context) -> Self {
        DebugUi {
            command: DebugCommand::Pause,
            alert: Alert::default(),
            ppu_debug: PpuDebugWindow::new(ctx),
            apu_debug: ApuDebugWindow::new(),
            memory_viewer: MemoryViewer::new("CPU Bus"),
            log_viewer: LogViewer::new(),
            unimplemented_viewer: UnimplementedViewer::new(),
            past_emulation_times: RingBuffer::default(),
            selected_memory_location: InternalLink::None,
            break_reason: None,
            event_filter_input: event::EventFilterInputState::default(),
        }
    }

    fn run_command(
        &mut self,
        emulator: &mut System,
        command: DebugCommand,
        delta_t: f64,
    ) -> ExecutionResult {
        match command {
            DebugCommand::Pause => ExecutionResult::Normal,
            DebugCommand::Run => {
                let start = Instant::now();
                let result = emulator.execute_for_duration(delta_t);
                if let ExecutionResult::Normal = result {
                    self.past_emulation_times.push(start.elapsed());
                }
                result
            }
            DebugCommand::StepFrames(n) => {
                self.command = if n > 1 {
                    DebugCommand::StepFrames(n - 1)
                } else {
                    DebugCommand::Pause
                };
                emulator.execute_frames(1)
            }
            DebugCommand::StepScanlines(n) => {
                self.command = if n > 1 {
                    DebugCommand::StepScanlines(n - 1)
                } else {
                    DebugCommand::Pause
                };
                emulator.execute_scanlines(1)
            }
            DebugCommand::StepInstructions(n) => {
                self.command = if n > 1 {
                    DebugCommand::StepInstructions(n - 1)
                } else {
                    DebugCommand::Pause
                };
                emulator.execute_one_instruction()
            }
        }
    }

    pub fn run_emulator(&mut self, emulator: &mut System, delta_t: f64) {
        if !matches!(self.command, DebugCommand::Pause) {
            match self.run_command(emulator, self.command, delta_t) {
                ExecutionResult::Normal => (),
                ExecutionResult::Halt => {
                    self.alert.show("CPU Halted");
                    self.command = DebugCommand::Pause;
                }
                ExecutionResult::Break(reason) => {
                    self.break_reason = Some(reason);
                    self.command = DebugCommand::Pause;
                }
            }
        }
    }

    pub fn modals(&mut self, ctx: &Context, emulator: &mut System) {
        self.alert.render(ctx);
        self.ppu_debug.show(ctx, emulator);
        self.apu_debug.show(ctx, emulator);
        self.log_viewer
            .show(ctx, emulator, &mut self.selected_memory_location);
        self.unimplemented_viewer.show(ctx, emulator);

        match self.selected_memory_location {
            InternalLink::None => (),
            InternalLink::CpuMemory(addr) => {
                self.memory_viewer.open_at(addr);
            }
            InternalLink::CpuProgramCounter(addr) => {
                self.memory_viewer.open_at(addr);
            }
            InternalLink::Spc700ProgramCounter(_) => (),
        }
        self.selected_memory_location = InternalLink::None;

        self.memory_viewer
            .show(ctx, |addr| emulator.debug().peek_u8(addr));
    }

    pub fn right_debug_panel(&mut self, ui: &mut Ui, emulator: &System) {
        self.perf_widget(ui);
        ui.separator();
        if let Some(command) = cpu::debug_controls_widget(ui, self.command) {
            self.command = command;
            self.break_reason = None;
        }

        if let Some(ref reason) = self.break_reason {
            ui.label(
                RichText::new(format!("Breakpoint: {}", reason.trigger))
                    .strong()
                    .color(Color32::RED),
            );
        }

        ui.separator();
        emulator.debugger().with_break_points_mut(|break_points| {
            event::event_filter_widget(ui, break_points, &mut self.event_filter_input);
        });
        ui.separator();
        cpu::cpu_state_widget(ui, emulator);
        ui.separator();
        cpu::disassembly_widget(ui, emulator, &mut self.selected_memory_location);
    }

    pub fn bottom_debug_panel(&mut self, ui: &mut Ui, _emulator: &System) {
        ui.horizontal(|ui| {
            if ui.button("PPU").clicked() {
                self.ppu_debug.toggle();
            }
            if ui.button("APU").clicked() {
                self.apu_debug.toggle();
            }
            if ui.button("Memory").clicked() {
                self.memory_viewer.toggle();
            }
            if ui.button("Log Viewer").clicked() {
                self.log_viewer.toggle();
            }
            if ui.button("Unimplemented").clicked() {
                self.unimplemented_viewer.toggle();
            }
        });
    }

    fn perf_widget(&self, ui: &mut Ui) {
        let avg_duration = self
            .past_emulation_times
            .iter()
            .map(|d| d.as_secs_f64())
            .sum::<f64>()
            / self.past_emulation_times.len() as f64;
        ui.label(format!("Emulation: {:.2}ms", avg_duration * 1000.0));
    }
}

#[derive(Debug, PartialEq, Copy, Clone)]
pub enum DebugCommand {
    Pause,
    Run,
    StepFrames(u32),
    StepInstructions(u32),
    StepScanlines(u32),
}

#[derive(Default)]
pub struct Alert {
    text: String,
    is_open: bool,
}

impl Alert {
    pub fn render(&mut self, ctx: &Context) {
        egui::Window::new("Error")
            .open(&mut self.is_open)
            .show(ctx, |ui| {
                ui.label(self.text.clone());
            });
    }

    pub fn show(&mut self, text: &str) {
        self.text = text.to_string();
        self.is_open = true;
    }
}

#[allow(dead_code)]
pub enum InternalLink {
    None,
    CpuMemory(AddressU24),
    CpuProgramCounter(AddressU24),
    Spc700ProgramCounter(AddressU16),
}

#[cfg(test)]
mod tests {
    use sres_emulator::debugger::EventFilter;
    use sres_emulator::Cartridge;

    use super::*;

    fn test_system(program: &[u8]) -> System {
        let mut rom = vec![0u8; 0x8000];
        rom[..program.len()].copy_from_slice(program);
        rom[0x7FFC] = 0x00;
        rom[0x7FFD] = 0x80;
        let mut system = System::with_cartridge(&Cartridge::with_program(&rom));
        system.force_headless();
        system
    }

    #[test]
    fn run_emulator_steps_pauses_breaks_and_alerts_on_halt() {
        let ctx = Context::default();
        let mut debug_ui = DebugUi::new(&ctx);
        // $8000: NOP; NOP; STP
        let mut system = test_system(&[0xEA, 0xEA, 0xDB]);

        // Starts paused: run_emulator does not advance PC.
        assert_eq!(debug_ui.command, DebugCommand::Pause);
        debug_ui.run_emulator(&mut system, 0.016);
        assert_eq!(
            system.debug().cpu().state().instruction.address.offset,
            0x8000
        );

        // StepInstructions(2) steps once and decrements to StepInstructions(1), then pauses.
        debug_ui.command = DebugCommand::StepInstructions(2);
        debug_ui.run_emulator(&mut system, 0.016);
        assert_eq!(debug_ui.command, DebugCommand::StepInstructions(1));
        assert_eq!(
            system.debug().cpu().state().instruction.address.offset,
            0x8001
        );

        debug_ui.run_emulator(&mut system, 0.016);
        assert_eq!(debug_ui.command, DebugCommand::Pause);
        assert_eq!(
            system.debug().cpu().state().instruction.address.offset,
            0x8002
        );

        // Next step hits STP -> Run pauses and opens halt alert.
        debug_ui.command = DebugCommand::Run;
        debug_ui.run_emulator(&mut system, 0.016);
        assert_eq!(debug_ui.command, DebugCommand::Pause);
        assert!(debug_ui.alert.is_open);
        assert_eq!(debug_ui.alert.text, "CPU Halted");

        // Breakpoint during Run pauses and records break_reason.
        let mut loop_sys = test_system(&[0xEA, 0x80, 0xFD]); // NOP; BRA -3
        let bp = EventFilter::CpuProgramCounter(0x008001..=0x008001);
        loop_sys.debugger().enable();
        loop_sys.debugger().add_break_point(bp.clone());
        debug_ui.command = DebugCommand::Run;
        debug_ui.run_emulator(&mut loop_sys, 0.016);
        assert_eq!(debug_ui.command, DebugCommand::Pause);
        assert_eq!(debug_ui.break_reason.as_ref().unwrap().trigger, bp);

        // StepScanlines(1) and StepFrames(1) advance and return to Pause.
        loop_sys.debugger().remove_break_point(&bp);
        let v0 = loop_sys.clock_info().total_scanlines();
        debug_ui.command = DebugCommand::StepScanlines(1);
        debug_ui.run_emulator(&mut loop_sys, 0.016);
        assert_eq!(debug_ui.command, DebugCommand::Pause);
        assert!(loop_sys.clock_info().total_scanlines() > v0);

        let f0 = loop_sys.clock_info().f;
        debug_ui.command = DebugCommand::StepFrames(1);
        debug_ui.run_emulator(&mut loop_sys, 0.016);
        assert_eq!(debug_ui.command, DebugCommand::Pause);
        assert!(loop_sys.clock_info().f > f0);
    }

    #[test]
    fn modals_routes_internal_link_and_renders_headless() {
        let ctx = Context::default();
        let mut debug_ui = DebugUi::new(&ctx);
        let mut system = test_system(&[0xEA, 0x80, 0xFD]);
        debug_ui.selected_memory_location = InternalLink::CpuMemory(AddressU24::new(0x00, 0x8000));
        debug_ui.alert.show("Test alert");

        let mut output = ctx.run_ui(egui::RawInput::default(), |ui| {
            debug_ui.modals(ui.ctx(), &mut system);
        });
        output.textures_delta.clear();
        assert!(matches!(
            debug_ui.selected_memory_location,
            InternalLink::None
        ));
    }
}
