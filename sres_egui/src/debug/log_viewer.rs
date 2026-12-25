//! `LogViewer`: `event_filter_widget` on `debugger.log_points`, then `log_line` over `log.stack` reversed (oldest first).
//! Vertical scroll sticks to bottom; address clicks write `InternalLink`.

use egui::Context;
use egui::ScrollArea;
use egui::TextStyle;
use sres_emulator::System;

use super::event::event_filter_widget;
use super::event::EventFilterInputState;
use super::syntax::log_line;
use crate::debug::InternalLink;

pub struct LogViewer {
    is_open: bool,
    event_filter_input: EventFilterInputState,
}

impl LogViewer {
    pub fn new() -> Self {
        Self {
            is_open: false,
            event_filter_input: EventFilterInputState::default(),
        }
    }

    pub fn toggle(&mut self) {
        self.is_open = !self.is_open;
    }

    pub fn show(&mut self, ctx: &Context, emulator: &System, selected: &mut InternalLink) {
        let Self {
            is_open,
            event_filter_input,
        } = self;
        egui::Window::new("Log Viewer")
            .open(is_open)
            .show(ctx, |ui| {
                let mut debugger = emulator.debugger();
                debugger.with_log_points_mut(|log_points| {
                    event_filter_widget(ui, log_points, event_filter_input);
                });

                ui.separator();

                let text_style = TextStyle::Monospace;
                let style = ui.style_mut();
                style.override_text_style = Some(text_style.clone());

                let num_rows = debugger.log.len();
                let row_height = ui.text_style_height(&text_style);

                ScrollArea::vertical()
                    .auto_shrink(false)
                    .stick_to_bottom(true)
                    .show_rows(ui, row_height, num_rows, |ui, row_range| {
                        for row in debugger
                            .log
                            .stack
                            .iter()
                            .rev()
                            .skip(row_range.start)
                            .take(row_range.end - row_range.start)
                        {
                            log_line(ui, row, selected);
                        }
                    });
            });
    }
}

#[cfg(test)]
mod tests {
    use sres_emulator::common::debug_events::event_mask;
    use sres_emulator::debugger::EventFilter;

    use super::*;

    #[test]
    fn log_viewer_toggle_and_headless_render_with_events() {
        let mut viewer = LogViewer::new();
        assert!(!viewer.is_open);
        viewer.toggle();
        assert!(viewer.is_open);

        let mut system = System::new();
        system.debugger().enable();
        system.debugger().with_log_points_mut(|lp| {
            lp.push(EventFilter::CpuStep);
        });
        assert_eq!(
            system.debugger().interest_mask(),
            event_mask::UNIMPLEMENTED | event_mask::CPU_STEP
        );
        system.execute_one_instruction();
        assert!(!system.debugger().log.is_empty());

        let ctx = Context::default();
        let mut selected = InternalLink::None;
        let mut output = ctx.run_ui(egui::RawInput::default(), |ui| {
            viewer.show(ui.ctx(), &system, &mut selected);
        });
        output.textures_delta.clear();
    }
}
