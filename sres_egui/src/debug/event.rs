//! `event_filter_widget` parses `EventFilter` from text or toggles quick-add ranges.
//! Callers pass `break_points` or `log_points` plus owned `EventFilterInputState`.

use egui::TextStyle;
use egui::Ui;
use sres_emulator::debugger::EventFilter;

/// Persistent text-entry state for [`event_filter_widget`].
#[derive(Default)]
pub struct EventFilterInputState {
    breakpoint_text: String,
    error_message: Option<String>,
    show_help: bool,
}

pub fn event_filter_widget(
    ui: &mut Ui,
    event_filters: &mut Vec<EventFilter>,
    state: &mut EventFilterInputState,
) {
    ui.vertical(|ui| {
        event_filter_input_widget(ui, event_filters, state);
        event_filter_list_widget(ui, event_filters);
    });
}

fn event_filter_input_widget(
    ui: &mut Ui,
    event_filters: &mut Vec<EventFilter>,
    state: &mut EventFilterInputState,
) {
    ui.horizontal(|ui| {
        let response = ui.add(
            egui::TextEdit::singleline(&mut state.breakpoint_text)
                .hint_text("e.g. pc 8000, r 2100:213F, irq nmi, instr LDA"),
        );

        let enter_pressed = response.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter));

        if enter_pressed || ui.button("Add").clicked() {
            let input = state.breakpoint_text.trim().to_string();
            if !input.is_empty() {
                match input.parse::<EventFilter>() {
                    Ok(filter) => {
                        event_filters.push(filter);
                        state.breakpoint_text.clear();
                        state.error_message = None;
                    }
                    Err(e) => {
                        state.error_message = Some(format!("Error: {e}"));
                    }
                }
            }
        }

        if ui.button("?").clicked() {
            state.show_help = true;
        }
    });
    ui.collapsing("Events", |ui| {
        event_filter_quick_add(ui, event_filters);
    });
    event_filter_help_window(ui, &mut state.show_help);

    if let Some(ref error_msg) = state.error_message {
        ui.colored_label(egui::Color32::RED, error_msg);
    }
}

fn event_filter_quick_add(ui: &mut Ui, event_filters: &mut Vec<EventFilter>) {
    let mut log_point_button = |ui: &mut Ui, label: &str, filter: EventFilter| {
        if ui
            .add(egui::Button::new(label).selected(event_filters.contains(&filter)))
            .clicked()
        {
            if !event_filters.contains(&filter) {
                event_filters.push(filter);
            } else {
                event_filters.retain(|t| t != &filter)
            }
        }
    };
    let text_style = TextStyle::Monospace;
    let style = ui.style_mut();
    style.override_text_style = Some(text_style.clone());
    ui.horizontal(|ui| {
        ui.label("CPU:     ");
        log_point_button(ui, "Step", EventFilter::CpuProgramCounter(0..=u32::MAX));
        log_point_button(ui, "Irq", EventFilter::Interrupt(None));
        log_point_button(ui, "Err", EventFilter::ExecutionError);
        log_point_button(ui, "Unimpl", EventFilter::Unimplemented);
        ui.label("Bus");
        log_point_button(ui, "R", EventFilter::CpuMemoryRead(0..=u32::MAX));
        log_point_button(ui, "W", EventFilter::CpuMemoryWrite(0..=u32::MAX));
    });

    ui.horizontal(|ui| {
        ui.label("CPU MMIO:");
        ui.label("PPU");
        log_point_button(ui, "R", EventFilter::CpuMemoryRead(0x2100..=0x213F));
        log_point_button(ui, "W", EventFilter::CpuMemoryWrite(0x2100..=0x213F));
        ui.label("APU");
        log_point_button(ui, "R", EventFilter::CpuMemoryRead(0x2140..=0x2143));
        log_point_button(ui, "W", EventFilter::CpuMemoryWrite(0x2140..=0x2143));
        ui.label("WRAM");
        log_point_button(ui, "R", EventFilter::CpuMemoryRead(0x2180..=0x2183));
        log_point_button(ui, "W", EventFilter::CpuMemoryWrite(0x2180..=0x2183));
        ui.label("Other");
        log_point_button(ui, "R", EventFilter::CpuMemoryRead(0x4016..=0x43FF));
        log_point_button(ui, "W", EventFilter::CpuMemoryWrite(0x4016..=0x43FF));
    });

    ui.horizontal(|ui| {
        ui.label("SPC:     ");
        log_point_button(ui, "Step", EventFilter::Spc700ProgramCounter(0..=u16::MAX));
        ui.label("Bus");
        log_point_button(ui, "R", EventFilter::Spc700MemoryRead(0..=u16::MAX));
        log_point_button(ui, "W", EventFilter::Spc700MemoryWrite(0..=u16::MAX));
    });

    ui.horizontal(|ui| {
        ui.label("SPC MMIO:");
        ui.label("Ctrl");
        log_point_button(ui, "R", EventFilter::Spc700MemoryRead(0x00F1..=0x00F1));
        log_point_button(ui, "W", EventFilter::Spc700MemoryWrite(0x00F1..=0x00F1));
        ui.label("CPU");
        log_point_button(ui, "R", EventFilter::Spc700MemoryRead(0x00F4..=0x00F7));
        log_point_button(ui, "W", EventFilter::Spc700MemoryWrite(0x00F4..=0x00F7));
        ui.label("DSP");
        log_point_button(ui, "R", EventFilter::Spc700MemoryRead(0x00F2..=0x00F3));
        log_point_button(ui, "W", EventFilter::Spc700MemoryWrite(0x00F2..=0x00F3));
        ui.label("Timer");
        log_point_button(ui, "R", EventFilter::Spc700MemoryRead(0x00FA..=0x00FF));
        log_point_button(ui, "W", EventFilter::Spc700MemoryWrite(0x00FA..=0x00FF));
    });
}

fn event_filter_help_window(ui: &mut Ui, show: &mut bool) {
    egui::Window::new("Event Filter Help")
        .open(show)
        .resizable(true)
        .default_width(500.0)
        .show(ui.ctx(), |ui| {
            let text_style = egui::TextStyle::Monospace;
            let style = ui.style_mut();
            style.override_text_style = Some(text_style.clone());

            ui.heading("Supported Event Filter Formats");
            ui.separator();

            ui.label("Event Types:");
            ui.label("  step                 - CPU instruction step");
            ui.label("  pc [address/range]   - CPU program counter");
            ui.label("  r [address/range]    - CPU memory read");
            ui.label("  w [address/range]    - CPU memory write");
            ui.label("  instr <mnemonic>     - CPU instruction (e.g. instr LDA, instr JMP)");
            ui.label("  irq [type]           - Interrupt (optional type: nmi, irq, brk, cop)");
            ui.label("  error                - Execution error");
            ui.label("  s-step               - SPC700 instruction step");
            ui.label("  spc-pc [addr/range]  - SPC700 program counter (alias: s-pc)");
            ui.label("  spc-r [addr/range]   - SPC700 memory read (alias: s-r)");
            ui.label("  spc-w [addr/range]   - SPC700 memory write (alias: s-w)");
            ui.label(
                "  unimplemented        - unimplemented hardware (pane checkbox and Unimpl quick-add)",
            );
            ui.separator();

            ui.label("Address formats:");
            ui.label("  Addresses are in hexadecimal (no 0x prefix needed)");
            ui.label("  Single address: 8000");
            ui.label("  Range: 8000:8FFF (inclusive on both ends)");
            ui.label("  Open range: 8000: or :8FFF");
            ui.separator();

            ui.label("Examples:");
            ui.label("  pc 8000              - Trigger when PC reaches $8000");
            ui.label("  pc 8000:8FFF         - Trigger when PC is in range $8000-$8FFF");
            ui.label("  r 2100:213F          - Trigger on reads to PPU registers");
            ui.label("  w 2100               - Trigger on writes to INIDISP register");
            ui.label("  instr LDA            - Trigger on any LDA instruction");
            ui.label("  irq nmi              - Trigger on NMI interrupt");
            ui.label("  spc-pc 200:2FF       - Trigger when SPC700 PC is in range $200-$2FF");
        });
}

fn event_filter_list_widget(ui: &mut Ui, event_filters: &mut Vec<EventFilter>) {
    let mut to_remove = Vec::new();
    for (i, event_filter) in event_filters.iter().enumerate() {
        ui.horizontal(|ui| {
            ui.label(format!("{event_filter}"));
            if ui.button("x").clicked() {
                to_remove.push(i);
            }
        });
    }
    for &i in to_remove.iter().rev() {
        event_filters.remove(i);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn event_filter_widget_renders_filters_and_error_state_headless() {
        let ctx = egui::Context::default();
        let mut filters = vec![
            EventFilter::CpuProgramCounter(0x8000..=0x8000),
            EventFilter::CpuMemoryWrite(0x2100..=0x213F),
            EventFilter::Unimplemented,
        ];
        let mut state = EventFilterInputState {
            breakpoint_text: "pc ZZZ".to_string(),
            error_message: Some("Error: Invalid range".to_string()),
            show_help: true,
        };

        let mut output = ctx.run_ui(egui::RawInput::default(), |ui| {
            event_filter_widget(ui, &mut filters, &mut state);
        });
        output.textures_delta.clear();
        assert_eq!(filters.len(), 3);
    }
}
