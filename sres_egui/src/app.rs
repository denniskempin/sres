//! `EmulatorApp` (`eframe::App::ui`): home screen until a cartridge is loaded, then `emulator_ui`.
//! `load_cartridge` builds `System::with_cartridge` with the debugger disabled (zero-cost playback).
//! File drops load `.sfc` from `ui()` (native path/bytes, WASM `bytes_async`).
//! Debugger-off run uses `execute_for_audio_samples` when audio is playing, else `execute_for_duration`.

use std::ffi::OsStr;
use std::time::Duration;

use eframe::CreationContext;
use eframe::Frame;
use egui::Color32;
use egui::ColorImage;
use egui::DroppedFileHandle;
use egui::FontId;
use egui::Image;
use egui::InputState;
use egui::Key;
use egui::Layout;
use egui::Sense;
use egui::TextureHandle;
use egui::TextureOptions;
use egui::Ui;
use sres_emulator::Cartridge;
use sres_emulator::Framebuffer;
use sres_emulator::StandardController;
use sres_emulator::System;

use self::input_recorder::InputRecorder;
use crate::audio::AudioOutput;
use crate::debug::DebugUi;
use crate::home;
use crate::util::EguiImageImpl;
use crate::util::Instant;
use crate::util::RingBuffer;

pub struct EmulatorApp {
    emulator: System,
    loaded_cartridge: Option<Cartridge>,
    framebuffer_texture: TextureHandle,
    debug_ui: DebugUi,
    past_frame_times: RingBuffer<Duration, 60>,
    audio_output: AudioOutput,
    video_frame_buffer: Framebuffer,
    input_recorder: InputRecorder,
    #[cfg(target_arch = "wasm32")]
    pending_dropped_rom: std::sync::Arc<std::sync::Mutex<Option<Vec<u8>>>>,
}

impl EmulatorApp {
    /// Called once before the first frame.
    pub fn new(cc: &CreationContext<'_>, cartridge: Option<Cartridge>) -> Self {
        egui_extras::install_image_loaders(&cc.egui_ctx);
        cc.egui_ctx.set_visuals(egui::Visuals::dark());
        let mut app = EmulatorApp {
            emulator: System::new(),
            loaded_cartridge: None,
            framebuffer_texture: cc.egui_ctx.load_texture(
                "Framebuffer",
                ColorImage::filled([32, 32], Color32::BLACK),
                Default::default(),
            ),
            debug_ui: DebugUi::new(&cc.egui_ctx),
            past_frame_times: RingBuffer::default(),
            audio_output: AudioOutput::new(),
            video_frame_buffer: Framebuffer::default(),
            input_recorder: InputRecorder::default(),
            #[cfg(target_arch = "wasm32")]
            pending_dropped_rom: std::sync::Arc::new(std::sync::Mutex::new(None)),
        };

        if let Some(rom) = cartridge {
            app.load_cartridge(rom);
        }
        app
    }

    pub fn load_cartridge(&mut self, cartridge: Cartridge) {
        self.emulator = System::with_cartridge(&cartridge);
        self.loaded_cartridge = Some(cartridge);
        // Start audio output when a cartridge is loaded
        self.audio_output.start();
    }

    fn consume_dropped_rom(&mut self, ui: &Ui) {
        let dropped = ui.input(|input| input.raw.dropped_files.first().cloned());
        if let Some(drop) = dropped {
            self.load_dropped_file(&drop);
        }
        #[cfg(target_arch = "wasm32")]
        self.load_pending_dropped_rom();
    }

    fn load_dropped_file(&mut self, drop: &DroppedFileHandle) {
        let path = drop.path();
        if path.extension().and_then(OsStr::to_str) != Some("sfc") {
            log::warn!("Ignoring dropped file {path:?}: not an .sfc ROM");
            return;
        }

        #[cfg(not(target_arch = "wasm32"))]
        {
            let result = if path.is_file() {
                Cartridge::with_sfc_file(path)
            } else {
                match drop.bytes() {
                    Ok(bytes) => Cartridge::with_sfc_data(&bytes, None),
                    Err(err) => {
                        log::error!("Failed to read dropped file {path:?}: {err}");
                        return;
                    }
                }
            };
            match result {
                Ok(cartridge) => self.load_cartridge(cartridge),
                Err(err) => log::error!("Failed to load dropped ROM {path:?}: {err}"),
            }
        }

        #[cfg(target_arch = "wasm32")]
        {
            let pending = self.pending_dropped_rom.clone();
            let drop = drop.clone();
            wasm_bindgen_futures::spawn_local(async move {
                match drop.bytes_async().await {
                    Ok(bytes) => *pending.lock().unwrap() = Some(bytes),
                    Err(err) => log::error!("Failed to read dropped file: {err}"),
                }
            });
        }
    }

    #[cfg(target_arch = "wasm32")]
    fn load_pending_dropped_rom(&mut self) {
        // Take bytes first so the MutexGuard drops before `&mut self` in `load_cartridge`.
        let Some(bytes) = self.pending_dropped_rom.lock().unwrap().take() else {
            return;
        };
        match Cartridge::with_sfc_data(&bytes, None) {
            Ok(cartridge) => self.load_cartridge(cartridge),
            Err(err) => log::error!("Failed to load dropped ROM: {err}"),
        }
    }

    fn update_keys(&mut self, input: &InputState) {
        let joy1 = StandardController {
            right: input.key_down(Key::ArrowRight),
            left: input.key_down(Key::ArrowLeft),
            up: input.key_down(Key::ArrowUp),
            down: input.key_down(Key::ArrowDown),
            b: input.key_down(Key::Z),
            a: input.key_down(Key::X),
            y: input.key_down(Key::A),
            x: input.key_down(Key::S),
            start: input.key_down(Key::Enter),
            select: input.key_down(Key::Backspace),
            ..Default::default()
        };
        let joy1_bits = joy1.to_u16();
        self.input_recorder
            .record(self.emulator.clock_info().f, joy1_bits);
        self.emulator.update_joypads(joy1_bits, 0)
    }

    fn menu_bar(&mut self, ui: &mut Ui) {
        ui.columns(2, |columns| {
            columns[0].with_layout(Layout::left_to_right(egui::Align::Min), |ui| {
                if ui.link("Super Rust Entertainment System").clicked() {
                    // Unload cartridge to return to home screen
                    self.loaded_cartridge = None;
                }
            });
            columns[1].with_layout(Layout::right_to_left(egui::Align::Min), |ui| {
                let avg_duration = self
                    .past_frame_times
                    .iter()
                    .map(|d| d.as_secs_f64())
                    .sum::<f64>()
                    / self.past_frame_times.len() as f64;
                ui.label(format!("{:.2}ms", avg_duration * 1000.0));

                if ui.button("Debug").clicked() {
                    if self.emulator.debugger().enabled() {
                        self.emulator.debugger().disable()
                    } else {
                        self.emulator.debugger().enable()
                    }
                }
                self.input_recorder.ui(ui);
            });
        });
    }

    fn main_display(&mut self, ui: &mut Ui) {
        if self.emulator.swap_video_frame(&mut self.video_frame_buffer) {
            let video_frame = self.video_frame_buffer.to_rgba::<EguiImageImpl>();
            self.framebuffer_texture
                .set(video_frame, TextureOptions::default());
        }

        let desired_size = ui.available_size();
        let (whole_rect, _) =
            ui.allocate_exact_size(desired_size, Sense::focusable_noninteractive());
        Image::new((
            self.framebuffer_texture.id(),
            self.framebuffer_texture.resolution_vec2(),
        ))
        .paint_at(ui, whole_rect);
    }

    fn emulator_ui(&mut self, ui: &mut Ui) {
        let start = Instant::now();

        egui::Panel::top("menu_bar").show(ui, |ui| {
            self.menu_bar(ui);
        });
        if self.loaded_cartridge.is_none() {
            return;
        }
        ui.input(|input| {
            self.update_keys(input);
        });

        let stable_dt = ui.input(|input| input.stable_dt as f64);

        if !self.emulator.debugger().enabled() {
            if self.audio_output.is_playing() {
                self.emulator.execute_for_audio_samples(
                    self.audio_output.samples_needed_to_maintain_buffer(),
                );
            } else {
                self.emulator.execute_for_duration(stable_dt);
            }
        } else {
            self.debug_ui.run_emulator(&mut self.emulator, stable_dt);

            egui::Panel::right("right_debug_panel")
                .resizable(false)
                .show(ui, |ui| {
                    ui.style_mut().override_font_id = Some(FontId::monospace(12.0));
                    self.debug_ui.right_debug_panel(ui, &self.emulator);
                });

            egui::Panel::bottom("bottom_debug_panel").show(ui, |ui| {
                self.debug_ui.bottom_debug_panel(ui, &self.emulator);
            });
        }

        // Update audio output with new samples from the APU
        self.audio_output.update(&mut self.emulator);

        // Render emulator display
        egui::CentralPanel::default().show(ui, |ui| {
            self.main_display(ui);
        });

        if self.emulator.debugger().enabled() {
            self.debug_ui.modals(ui.ctx(), &mut self.emulator);
        }

        self.past_frame_times.push(start.elapsed());

        // Always repaint to keep rendering at 60Hz.
        ui.ctx().request_repaint()
    }
}

impl eframe::App for EmulatorApp {
    fn ui(&mut self, ui: &mut Ui, _frame: &mut Frame) {
        self.consume_dropped_rom(ui);
        if self.loaded_cartridge.is_none() {
            home::home_screen(ui, |cartridge| {
                self.load_cartridge(cartridge);
            });
        } else {
            self.emulator_ui(ui);
        }
    }
}

#[cfg(not(target_arch = "wasm32"))]
mod input_recorder {
    use std::collections::HashMap;
    use std::path::Path;

    use egui::Ui;

    #[derive(Default)]
    pub struct InputRecorder {
        active: bool,
        last: u16,
        recording: HashMap<u64, u16>,
    }

    impl InputRecorder {
        pub fn record(&mut self, frame: u64, joy1: u16) {
            if self.active && joy1 != self.last {
                self.last = joy1;
                self.recording.insert(frame, joy1);
            }
        }

        pub fn ui(&mut self, ui: &mut Ui) {
            if self.active {
                if ui.button("Save Recording").clicked() {
                    self.active = false;
                    if let Err(err) =
                        save_input_recording(Path::new("input_recording.json"), &self.recording)
                    {
                        log::error!("Failed to save input recording: {err}");
                    }
                    self.recording.clear();
                }
            } else if ui.button("Record Input").clicked() {
                self.active = true;
                self.recording.clear();
            }
        }
    }

    fn save_input_recording(path: &Path, recording: &HashMap<u64, u16>) -> anyhow::Result<()> {
        let mut file = std::fs::File::create(path)?;
        serde_json::to_writer(&mut file, recording)?;
        Ok(())
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        #[test]
        fn save_input_recording_returns_err_on_invalid_path() {
            let recording = HashMap::from([(1_u64, 0x1234_u16)]);
            let bad_path = Path::new("/nonexistent_sres_dir_for_test/input_recording.json");
            assert!(save_input_recording(bad_path, &recording).is_err());
        }

        #[test]
        fn save_input_recording_writes_valid_json() {
            let recording = HashMap::from([(42_u64, 0x8000_u16)]);
            let path = std::env::temp_dir().join(format!(
                "sres_input_recording_test_{}.json",
                std::process::id()
            ));
            save_input_recording(&path, &recording).unwrap();
            let content = std::fs::read_to_string(&path).unwrap();
            let parsed: HashMap<u64, u16> = serde_json::from_str(&content).unwrap();
            assert_eq!(parsed, recording);
            let _ = std::fs::remove_file(&path);
        }
    }
}

#[cfg(target_arch = "wasm32")]
mod input_recorder {
    use egui::Ui;

    #[derive(Default)]
    pub struct InputRecorder;

    impl InputRecorder {
        pub fn record(&mut self, _frame: u64, _joy1: u16) {}
        pub fn ui(&mut self, _ui: &mut Ui) {}
    }
}
