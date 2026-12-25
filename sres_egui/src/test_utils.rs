//! Headless `egui_software_backend` widget snapshot helpers.
//! `widget_snapshot` compares a widget to a PNG under `tests/snapshots/` (`UPDATE_SNAPSHOTS=1` to write).

use std::path::PathBuf;

use egui::style::ScrollAnimation;
use egui::Pos2;
use egui::Rect;
use egui::Vec2;
use egui::ViewportId;
use egui_software_backend::BufferMutRef;
use egui_software_backend::ColorFieldOrder;
use egui_software_backend::EguiSoftwareRender;

const CHANNEL_TOLERANCE: u8 = 2;

/// Render a stateless UI widget in a headless `egui::Context`, size the window to fit the widget,
/// and compare the result to a stored PNG under `sres_egui/tests/snapshots/`.
///
/// # First run
/// When no snapshot exists yet (or after intentional visual changes), run with `UPDATE_SNAPSHOTS=1`:
///
/// ```sh
/// UPDATE_SNAPSHOTS=1 cargo test -p sres_egui
/// ```
///
/// # Panics
/// Panics if the rendered image does not match the stored snapshot.
pub fn widget_snapshot(name: &str, mut ui_fn: impl FnMut(&mut egui::Ui)) {
    let ctx = egui::Context::default();
    ctx.set_theme(egui::Theme::Dark);
    ctx.set_os(egui::os::OperatingSystem::Nix);
    ctx.all_styles_mut(|style| {
        style.visuals.text_cursor.blink = false;
        style.scroll_animation = ScrollAnimation::none();
        style.animation_time = 0.0;
    });

    let mut screen_rect = Rect::from_min_size(Pos2::ZERO, Vec2::new(800.0, 600.0));
    let mut textures_delta = egui::TexturesDelta::default();

    let mut run_step =
        |textures_delta: &mut egui::TexturesDelta, screen_rect: Rect, sizing_pass: bool| {
            let mut input = egui::RawInput {
                screen_rect: Some(screen_rect),
                predicted_dt: 0.25,
                ..Default::default()
            };
            if let Some(vp) = input.viewports.get_mut(&ViewportId::ROOT) {
                vp.native_pixels_per_point = Some(1.0);
            }
            let mut panel_rect = None;
            let mut output = ctx.run_ui(input, |ui| {
                let mut builder = egui::UiBuilder::new();
                builder.sizing_pass = Some(sizing_pass);
                let resp = ui.scope_builder(builder, |ui| {
                    egui::Frame::central_panel(ui.style())
                        .outer_margin(8.0)
                        .inner_margin(0.0)
                        .show(ui, &mut ui_fn);
                });
                panel_rect = Some(resp.response.rect);
            });
            textures_delta.append(std::mem::take(&mut output.textures_delta));
            (output, panel_rect)
        };

    // Initial pass + sizing pass to match egui_kittest::Harness::fit_contents().
    let _ = run_step(&mut textures_delta, screen_rect, false);
    let (_, panel_rect) = run_step(&mut textures_delta, screen_rect, true);
    if let Some(mut used) = panel_rect {
        ctx.memory(|mem| {
            mem.areas()
                .visible_layer_ids()
                .into_iter()
                .filter(|layer_id| layer_id.order != egui::Order::Background)
                .filter_map(|layer_id| mem.area_rect(layer_id.id))
                .for_each(|area_rect| used |= area_rect);
        });
        screen_rect = Rect::from_min_size(Pos2::ZERO, used.size());
    }

    let mut last_output = None;
    for _ in 0..4 {
        let (output, _) = run_step(&mut textures_delta, screen_rect, false);
        let repaint_now = output
            .viewport_output
            .get(&ViewportId::ROOT)
            .is_some_and(|v| v.repaint_delay.is_zero());
        last_output = Some(output);
        if !repaint_now {
            break;
        }
    }

    let output = last_output.expect("at least one pass");
    let pixels_per_point = output.pixels_per_point;
    let size = ctx.content_rect().size() * pixels_per_point;
    let width = size.x.round().max(1.0) as usize;
    let height = size.y.round().max(1.0) as usize;
    let paint_jobs = ctx.tessellate(output.shapes, pixels_per_point);

    let mut buffer = vec![[0u8; 4]; width * height];
    let mut buffer_ref = BufferMutRef::new(&mut buffer, width, height);
    let mut renderer = EguiSoftwareRender::new(ColorFieldOrder::Rgba);
    renderer.render(
        &mut buffer_ref,
        &paint_jobs,
        &textures_delta,
        pixels_per_point,
    );
    textures_delta.clear();

    let actual = image::RgbaImage::from_raw(
        width as u32,
        height as u32,
        buffer.into_iter().flatten().collect(),
    )
    .expect("build RgbaImage from software buffer");

    compare_snapshot(name, &actual);
}

fn compare_snapshot(name: &str, actual: &image::RgbaImage) {
    let base = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("snapshots")
        .join(name);
    let snapshot_path = base.with_extension("png");
    let update = std::env::var_os("UPDATE_SNAPSHOTS").is_some_and(|v| v == "1" || v == "true");

    if update || !snapshot_path.exists() {
        if let Some(parent) = snapshot_path.parent() {
            std::fs::create_dir_all(parent).unwrap();
        }
        actual.save(&snapshot_path).unwrap();
        if !update {
            panic!(
                "Snapshot {snapshot_path:?} did not exist; wrote new snapshot. Re-run to verify."
            );
        }
        return;
    }

    let expected = image::open(&snapshot_path).unwrap().to_rgba8();
    if expected.dimensions() != actual.dimensions() {
        let new_path = base.with_extension("new.png");
        actual.save(&new_path).unwrap();
        panic!(
            "Snapshot '{name}' dimensions mismatch: expected {:?}, got {:?}. Wrote {new_path:?}",
            expected.dimensions(),
            actual.dimensions()
        );
    }

    let (w, h) = expected.dimensions();
    let diff_pixels = expected
        .pixels()
        .zip(actual.pixels())
        .filter(|(e, a)| {
            e.0.iter()
                .zip(a.0.iter())
                .any(|(&ec, &ac)| ec.abs_diff(ac) > CHANNEL_TOLERANCE)
        })
        .count();
    if diff_pixels > 0 {
        let new_path = base.with_extension("new.png");
        actual.save(&new_path).unwrap();
        panic!("Snapshot '{name}' ({w}x{h}) differed by {diff_pixels} pixels. Wrote {new_path:?}");
    }
}
