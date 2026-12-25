# `sres_emulator/src`

Library crate root: `System` orchestration, `StandardController` packing, and `Debugger`.

## Files

| File | Owns |
|------|------|
| `lib.rs` | `System`. Owns `Cpu<MainBusImpl<Ppu, Apu>>`, `DebuggerRef`, pending `Framebuffer`. |
| `controller.rs` | `StandardController`. `to_u16()` big-endian pack for `$4218`/`$4219`. |
| `debugger.rs` | `Debugger`, `EventFilter`, `TraceStep`, `DebuggerRef`, unimplemented hit counts. Off until `enable()`. |

## Behaviors & Gotchas

1. `Debugger` owns a per-instance `Arc<AtomicU32>` event-interest bitmask synced on `enable()`/`disable()` and filter mutations (`with_break_points_mut` / `with_log_points_mut`, `add_*`/`remove_*`); `disable()` clears only that instance's bitmask. Build component collectors via `Debugger::collector(&debugger)`.
2. `execute_until` returns `Halt` when `cpu.halted()` (`Stopped` / `stp`) is true at the start of a loop iteration, including after halt mid-run if the target is not yet met. `Waiting` (`wai`) is not halt. One `step()` may span many thousands of master cycles, so `execute_cycles` / `execute_for_audio_samples` can overshoot by up to two frames (`WAI_WAIT_CYCLE_BUDGET`). `execute_until_halt` uses `should_break = halted()`, so reaching halt during that call returns `Normal`.
3. `force_headless()` skips `draw_scanline`; PPU clock still advances.
4. Do not hold `SystemDebug` across `SystemDebug::trace_step_iter()` (borrow conflict). That call saves and replaces log points with `EventFilter::CpuStep`/`Spc700Step` and restores prior `enabled` and `log_points` on `Drop`; `pop_oldest_trace_step` panics on any other `DebugEvent`.
5. Frame swap latches on `Clock` vblank rise (`consume_vblank`) so a `Waiting` idle that spans vblank still captures the frame. A pending video frame not consumed by `swap_video_frame` is overwritten on the next vblank rise. `execute_frames(N)` stops when `f >= start+N` (typically `v≈0` of that frame), so `swap_video_frame` then yields visible frame `N-1`.
6. `collect_debug_event` is the only break and ring-log path for `DebugEvent` (`debugger.rs:448`). A new variant needs an `EventFilter` arm in `matches`; there is no parallel `break_on_*` field.

## Integration

- Frontends and tests construct `System` (`new` / `with_cartridge`).
- `System` owns `Cpu<MainBusImpl<Ppu, Apu>>`.
- `update_joypads` stores raw `u16` on `MainBusImpl` (`$4218`–`$421B`). Pack with `StandardController::to_u16()`.

## Gaps

- FastROM: unimplemented; see root.
- Serial joypad `$4016`/`$4017`: `SerialJoypadRead` / `SerialJoypadWrite` in `main_bus`. This layer packs auto-read `$4218`–`$421B` only.

## Tests

- Unit tests live in `lib.rs` (execution loops, `debug_until`, `trace_step_iter`/`cpu_step_iter` `Drop` restore, mid-run `reset()`, `execute_scanlines` wrap), `debugger.rs` (`EventFilter`, per-instance isolation, bitmask gating, unimplemented counts/break/`peek`), and `controller.rs`.
- `cargo nextest run -p sres_emulator --lib`
- Debugger-only: `cargo nextest run -p sres_emulator --lib -E 'test(debugger::)'`

## Subdirectories

| Directory | Purpose |
|-----------|---------|
| `common/` | Shared types, traits, utilities. |
| `components/` | Independent hardware: CPU, PPU, S-DSP, SPC700, cartridge, clock. |
| `apu/` | SPC700 + S-DSP orchestration. |
| `main_bus/` | Memory map, DMA, HDMA, interrupts. |
