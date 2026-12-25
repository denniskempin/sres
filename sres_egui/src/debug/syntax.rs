//! Syntax-colored `cpu_disassembly_line` and `log_line` for every `DebugEvent` variant.
//! CPU clicks write `InternalLink::CpuMemory` / `CpuProgramCounter`; `mmio_register_name` names MMIO.
//! `ApuBus` rows use `label_addr` without setting `InternalLink`.

use egui::Color32;
use egui::CursorIcon;
use egui::RichText;
use egui::Ui;
use sres_emulator::common::address::AddressU16;
use sres_emulator::common::address::AddressU24;
use sres_emulator::common::address::InstructionMeta;
use sres_emulator::debugger::mmio_register_name;
use sres_emulator::debugger::ApuBusEvent;
use sres_emulator::debugger::CpuEvent;
use sres_emulator::debugger::CpuState;
use sres_emulator::debugger::DebugEvent;
use sres_emulator::debugger::MainBusEvent;
use sres_emulator::debugger::Spc700Event;
use sres_emulator::debugger::Spc700State;

use crate::debug::InternalLink;

pub fn cpu_disassembly_line(
    ui: &mut Ui,
    meta: InstructionMeta<AddressU24>,
    current: bool,
    selected: &mut InternalLink,
) {
    ui.horizontal(|ui| {
        if current {
            ui.label("> ");
        } else {
            ui.label("  ");
        };
        label_cpu_disassembly(ui, &meta, selected);
    });
}

/// Widget to display a single log line with syntax highlighting, hover info and the ability
/// to click addresses.
pub fn log_line(ui: &mut Ui, event: &DebugEvent, selected: &mut InternalLink) {
    use DebugEvent::*;
    ui.horizontal(|ui| {
        match event {
            MainBus(MainBusEvent::Read(addr, value, master_clock)) => {
                label_cpu(ui);
                label_read(ui, "R");
                label_cpu_effective_addr(ui, *addr, selected);
                label_normal(ui, format!("= {value:02X} @{master_clock}"));
            }
            MainBus(MainBusEvent::Write(addr, value, master_clock)) => {
                label_cpu(ui);
                label_write(ui, "W");
                label_cpu_effective_addr(ui, *addr, selected);
                label_normal(ui, format!("= {value:02X} @{master_clock}"));
            }
            Cpu(CpuEvent::Interrupt(interrupt)) => {
                label_cpu(ui);
                label_normal(ui, format!("IRQ: {interrupt:?}"));
            }
            Error(reason) => {
                label_error(ui, format!("Error: {reason:?}"));
            }
            Unimplemented(behavior) => {
                label_error(ui, format!("Unimplemented: {behavior}"));
            }
            Cpu(CpuEvent::Step(state)) => {
                label_cpu(ui);
                cpu_log_line(ui, state, selected);
            }
            Spc700(Spc700Event::Step(state)) => {
                spc700_log_line(ui, state, selected);
            }
            ApuBus(ApuBusEvent::Read(addr, value)) => {
                label_spc(ui);
                label_read(ui, "R");
                label_addr(ui, addr.to_string());
                label_normal(ui, format!("= {value:02X}"));
            }
            ApuBus(ApuBusEvent::Write(addr, value)) => {
                label_spc(ui);
                label_write(ui, "W");
                label_addr(ui, addr.to_string());
                label_normal(ui, format!("= {value:02X}"));
            }
        };
    });
}

pub fn cpu_log_line(ui: &mut Ui, state: &CpuState, selected: &mut InternalLink) {
    label_cpu_disassembly(ui, &state.instruction, selected);
    label_strong(ui, "A");
    label_normal(ui, format!("{:04X}", state.a));
    label_strong(ui, "X");
    label_normal(ui, format!("{:04X}", state.x));
    label_strong(ui, "Y");
    label_normal(ui, format!("{:04X}", state.y));
    label_strong(ui, "S");
    label_normal(ui, format!("{:04X}", state.s));
    label_strong(ui, "D");
    label_normal(ui, format!("{:04X}", state.d));
    label_strong(ui, "DB");
    label_normal(ui, format!("{:02X}", state.db));
    label_strong(ui, state.status.to_string());
}

pub fn spc700_log_line(ui: &mut Ui, state: &Spc700State, selected: &mut InternalLink) {
    label_spc(ui);
    label_spc700_pc(ui, state.instruction.address, selected);
    label_normal(ui, " ");
    label_strong(ui, format!("{:<5}", state.instruction.operation));
    label_strong(
        ui,
        format!(
            "{:<11}",
            state.instruction.operand_str.as_deref().unwrap_or("")
        ),
    );
    label_strong(ui, "A");
    label_normal(ui, format!("{:02X}", state.a));
    label_strong(ui, "X");
    label_normal(ui, format!("{:02X}", state.x));
    label_strong(ui, "Y");
    label_normal(ui, format!("{:02X}", state.y));
    label_strong(ui, "SP");
    label_normal(ui, format!("{:02X}", state.sp.0));
    label_strong(ui, "P");
    label_normal(ui, state.status.to_string());
}

pub fn label_cpu_disassembly(
    ui: &mut Ui,
    meta: &InstructionMeta<AddressU24>,
    selected: &mut InternalLink,
) {
    label_cpu_pc(ui, meta.address, selected);
    label_strong(ui, meta.operation.clone());
    if let Some(operand_str) = &meta.operand_str {
        label_operand(ui, operand_str);
    } else {
        ui.label("         ");
    }
    if let Some(effective_addr) = meta.effective_addr {
        label_cpu_effective_addr(ui, effective_addr, selected);
    } else {
        ui.label("             ");
    }
}

pub fn label_addr(ui: &mut Ui, text: impl Into<String>) -> egui::Response {
    ui.label(RichText::new(text.into()).color(Color32::LIGHT_BLUE))
        .on_hover_cursor(CursorIcon::PointingHand)
}

pub fn label_cpu_effective_addr(
    ui: &mut Ui,
    addr: AddressU24,
    selected: &mut InternalLink,
) -> egui::Response {
    let response = if let Some(name) = mmio_register_name(addr) {
        let hover_text = addr.to_string();
        let label_text = format!("[{name}]");
        label_addr(ui, format!("{label_text:<13}")).on_hover_text(hover_text)
    } else {
        let label_text = format!("[{addr}]");
        label_addr(ui, format!("{label_text:<13}"))
    };
    if response.clicked() {
        *selected = InternalLink::CpuMemory(addr);
    }
    response
}

pub fn label_cpu_pc(ui: &mut Ui, addr: AddressU24, selected: &mut InternalLink) {
    if label_addr(ui, addr.to_string()).clicked() {
        *selected = InternalLink::CpuProgramCounter(addr);
    }
}

pub fn label_spc700_pc(ui: &mut Ui, addr: AddressU16, selected: &mut InternalLink) {
    if label_addr(ui, addr.to_string()).clicked() {
        *selected = InternalLink::Spc700ProgramCounter(addr);
    }
}

pub fn label_cpu(ui: &mut Ui) -> egui::Response {
    ui.label(RichText::new("CPU:").color(Color32::LIGHT_GREEN))
}

pub fn label_spc(ui: &mut Ui) -> egui::Response {
    ui.label(RichText::new("SPC:").color(Color32::LIGHT_YELLOW))
}

pub fn label_read(ui: &mut Ui, text: impl Into<String>) -> egui::Response {
    ui.label(RichText::new(text.into()).color(Color32::LIGHT_GRAY))
}

pub fn label_write(ui: &mut Ui, text: impl Into<String>) -> egui::Response {
    ui.label(RichText::new(text.into()).color(Color32::LIGHT_RED))
}

pub fn label_operand(ui: &mut Ui, operand_str: impl Into<String>) -> egui::Response {
    let operand_str = operand_str.into();
    let mut text = RichText::new(format!("{:<9}", operand_str.clone())).strong();
    if operand_str.starts_with('$') || operand_str.starts_with('[') || operand_str.starts_with('(')
    {
        text = text.color(Color32::LIGHT_YELLOW);
    } else if operand_str.starts_with('#') {
        text = text.color(Color32::LIGHT_GREEN);
    } else if operand_str.starts_with('+') | operand_str.starts_with('-') {
        text = text.color(Color32::LIGHT_RED);
    }
    ui.label(text)
}

pub fn label_error(ui: &mut Ui, text: impl Into<String>) -> egui::Response {
    ui.label(RichText::new(text.into()).color(Color32::RED))
}

pub fn label_normal(ui: &mut Ui, text: impl Into<String>) -> egui::Response {
    ui.label(RichText::new(text.into()))
}

pub fn label_strong(ui: &mut Ui, text: impl Into<String>) -> egui::Response {
    ui.label(RichText::new(text.into()).color(Color32::WHITE).strong())
}

#[cfg(test)]
mod tests {
    use sres_emulator::common::address::AddressU16;
    use sres_emulator::common::address::AddressU24;
    use sres_emulator::common::address::InstructionMeta;
    use sres_emulator::debugger::NativeVectorTable;
    use sres_emulator::debugger::Spc700State;

    use super::*;
    use crate::debug::InternalLink;

    /// One log_line row for every DebugEvent variant, covering all syntax-highlight paths.
    #[test]
    fn log_line_events() {
        let events: Vec<DebugEvent> = vec![
            // MainBus reads – one with a known address annotation, one plain hex
            DebugEvent::MainBus(MainBusEvent::Read(
                AddressU24::new(0x00, 0x2100), // annotated: INIDISP
                0x0F,
                1234,
            )),
            DebugEvent::MainBus(MainBusEvent::Read(
                AddressU24::new(0x7E, 0x0100), // plain hex address
                0xAB,
                5678,
            )),
            // MainBus write
            DebugEvent::MainBus(MainBusEvent::Write(
                AddressU24::new(0x00, 0x2118), // annotated: VMDATAL
                0x42,
                90,
            )),
            // CPU step without effective address
            DebugEvent::Cpu(CpuEvent::Step(CpuState {
                instruction: InstructionMeta {
                    address: AddressU24::new(0x00, 0x8010),
                    operation: "BPL".to_string(),
                    operand_str: Some("+5".to_string()),
                    effective_addr: None,
                },
                a: 0x0042,
                x: 0x0001,
                ..CpuState::default()
            })),
            // CPU step with effective address
            DebugEvent::Cpu(CpuEvent::Step(CpuState {
                instruction: InstructionMeta {
                    address: AddressU24::new(0x00, 0x8000),
                    operation: "LDA".to_string(),
                    operand_str: Some("$2100".to_string()),
                    effective_addr: Some(AddressU24::new(0x00, 0x2100)),
                },
                a: 0xFF00,
                ..CpuState::default()
            })),
            // CPU interrupt (NMI)
            DebugEvent::Cpu(CpuEvent::Interrupt(NativeVectorTable::Nmi)),
            // SPC700 step
            DebugEvent::Spc700(Spc700Event::Step(Spc700State {
                instruction: InstructionMeta {
                    address: AddressU16(0xFFC0),
                    operation: "mov".to_string(),
                    operand_str: Some("($00)+y,a".to_string()),
                    effective_addr: None,
                },
                a: 0x8F,
                x: 0xCC,
                y: 0xF9,
                sp: AddressU16(0x01EF),
                status: "N.....ZC".to_string(),
                spc_cycle: 0,
                master_cycle: 0,
            })),
            // APU bus read
            DebugEvent::ApuBus(ApuBusEvent::Read(AddressU16(0x00F2), 0x5D)),
            // APU bus write
            DebugEvent::ApuBus(ApuBusEvent::Write(AddressU16(0x00F3), 0x20)),
            // Error
            DebugEvent::Error("Unexpected opcode 0xFF at 00:8042".to_string()),
            DebugEvent::Unimplemented(
                sres_emulator::common::unimplemented::UnimplementedBehavior::SerialJoypadRead,
            ),
        ];

        crate::test_utils::widget_snapshot("syntax/syntax_widgets", |ui| {
            let mut selected = InternalLink::None;
            ui.vertical(|ui| {
                for event in &events {
                    log_line(ui, event, &mut selected);
                }
            });
        });
    }
}
