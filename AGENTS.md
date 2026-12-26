# AGENTS.md

SRES is a SNES emulator in Rust.

## Services

| Component | Run Command |
|---|---|
| `sres_emulator` | Library crate |
| `sres_egui` (native) | `cargo run` or `cargo run -- rom.sfc` |
| `sres_egui` (WASM) | `cd sres_egui && trunk serve` |

## Commands

Run build, lint, test, and check commands inside the Nix dev shell (`nix develop` or `direnv` via `.envrc`). Do not install system packages manually.

- Build: `nix develop --command cargo build`
- Run (headless): `DISPLAY=:1 nix develop --command cargo run`
- Lint: `cargo clippy --workspace --all-targets --locked`
- Supply chain: `cargo deny check` and `cargo vet --locked`
- Format: `cargo fmt --all -- --check`
- Test: `cargo nextest run --workspace --locked` (or `cargo test`)
- Full check: `nix develop --command ./check-all.sh` (same commands as CI; subset: `fmt`, `clippy`, `deny`, `vet`, `test`, `wasm`)
- Fix: `nix develop --command ./fix-all.sh`
- CI: `.github/workflows/postsubmit.yml` (`health`/`test`/`wasm` on PRs and `main`; Pages `deploy` on `main` after `required`). Jobs run `check-all.sh` inside `nix develop`.

## Architecture Overview

### Layer Structure (top to bottom)

**`sres_egui`** — Native egui or WASM frontend. Playback uses the public `System` API (see Entry Point Call Chain). Cartridge load and debugger panels also import `components/`, `apu/`, `main_bus/`, `debugger`, and `common/`.

**`sres_emulator` (`lib.rs`)** — System orchestration. `System` owns `Cpu<MainBusImpl<Ppu, Apu>>`, `DebuggerRef`, and the pending framebuffer.

**`main_bus/`** — 65816 memory map, LoRom/HiRom address decoding, 8-channel DMA and HDMA, hardware multiply/divide, and NMI/IRQ delegation to `Clock`. Connects CPU to all devices.

**`apu/`** — APU integration layer. Orchestrates `Spc700` + `S-DSP`. `ApuBus` provides APU RAM, IPL ROM, timers, and APUIO ports. Outputs 32 kHz `AudioBuffer`.

**`components/`** — Independent hardware components. They import only from `common/`; never from each other. All integration happens above in `main_bus/`, `apu/`, and `lib.rs`.

| Component | Hardware | Notes |
|---|---|---|
| `cpu/` | W65C816 | 256-op table, generic `BusT`, 8/16-bit `UInt` dispatch |
| `ppu/` | Ricoh 5C77 | Scanline renderer, VRAM/CGRAM/OAM |
| `spc700/` | Sony SPC700 | Audio CPU |
| `s_dsp/` | Sony S-DSP | 8-voice BRR sample playback, 32 kHz output |
| `cartridge` | ROM/SRAM | LoRom/HiRom header parsing |
| `clock` | Timer/IRQ | NMI, H/V timer IRQs, HDMA trigger latches |

**`common/`** — Foundational types used by all layers: `AddressU24/U16/U15`, `Bus` trait, `UInt` (u8/u16 generic), `ClockInfo`, `DebugEventCollector`, `Rgb15/Rgba32/Image`.

### Key Design Patterns

- **Lazy APU catch-up**: SPC700 is not stepped every master cycle. `Apu::update_clock` catch-up-steps to the current master clock on every CPU bus cycle.
- **Generic CPU bus**: `Cpu<BusT: MainBus>` and `Spc700<BusT: Spc700Bus>` — bus injected at compile time.
- **8/16-bit dispatch**: CPU instructions generic over `T: UInt`; dispatch by M/X status flags at runtime.
- **PPU scanline renderer**: Draws one scanline at a time; new frame available only on vblank rise.
- **Zero-cost debug**: `DebugEventCollectorRef` is guarded by a per-instance `Arc<AtomicU32>` event-interest bitmask (`event_mask::*`, `Ordering::Relaxed`); `#[cold]` dispatch (`on_event` / `on_event_with` / `on_error` / `on_unimplemented`).
- **Save states**: `PpuState` encoded with `bitcode`. APU and CPU are not snapshotted.

## Entry Point Call Chain

```
EmulatorApp::ui()                        // eframe::App
  → system.update_joypads(joy1, 0)       // joy2 is always 0
  → system.execute_for_audio_samples(n)  // audio-paced play; debugger / no stream: execute_for_duration
  → AudioOutput::update()                // UI thread: system.swap_audio_buffer()
  → system.swap_video_frame()            // true on vblank rise
cpal callback (sres_egui/src/audio.rs)
  → resample AudioBufferQueue to device rate  // does not touch System
```

`execute_*` → `execute_until` → `step()` → `cpu.step()` → `MainBusImpl::bus_read/write` → PPU/APU/DMA/Clock.

## Testing Strategy

| Test type | Location | Harness | Use for |
|---|---|---|---|
| Trace-comparison | `tests/rom_tests/` | `System` | CPU instruction correctness vs BSNES |
| ROM-outcome | `tests/rom_tests/` | `System` | DMA, memory behavior; inspect memory at `stp` |
| Golden-image | `tests/ppu_tests/` | `System` (ROM) / `Ppu` (snapshots + mid-frame writes) | PPU rendering correctness; diff against `.png` |
| Golden-WAV | `tests/apu_tests/` | `System` | SPC700/S-DSP vs `.wav` (`play_noise` is RAM/DSP, not WAV) |

Golden files are auto-created on first run; verify them before committing. Mismatches write `.actual.png` / `.actual.wav`.
Capture mid-frame MMIO with `Debugger` `EventFilter` log points, not a device-specific recorder.
`tests/rom_tests/`, `tests/ppu_tests/`, and `tests/apu_tests/` compile into one integration target `--test integration` (e.g. `cargo nextest run -p sres_emulator --test integration ppu_tests::`).

## Error Handling & Unimplemented Hardware

- **Unimplemented hardware**: known registers or features that are not emulated. Reads return `0`, writes are ignored. Sites call `on_unimplemented(UnimplementedBehavior)` (`common/unimplemented.rs`). `Debugger` increments per-variant counts. Break and ring-log use `EventFilter::Unimplemented` like other events. Never panic.
- **Unknown registers**: MMIO addresses not in the hardware register map (`docs/nesdev.org/mmio_register_table.md`, `docs/fullsnes/io_map.md`). Reads return `0`, writes are ignored. Sites call `on_error`. The `_` arm is `on_error`. PPU unknown I/O also `log::warn`. Never panic.
- **Unused/reserved MMIO**: bytes the I/O map lists as unused or reserved. List them as explicit match arms (no-op or store-and-readback). Do not send them through `_` or `on_unimplemented`.
- **Open bus**: not emulated; unmapped reads return `0` (known divergence from hardware, noted in test comments).
- **FastROM**: not implemented; banks `$80+` still use SLOW access (`TODO` in `main_bus/mod.rs`).
- **Panics** are reserved for internal logic errors (wrong operand type, CPU halt in wrong context) — never for unimplemented hardware.
- **Fuzz targets** in `sres_emulator/fuzz/` test that arbitrary input never panics (`program` and `sfc`).

## Reference

- `docs/index.md` — indexed hardware reference docs (fullsnes.txt extracts and nesdev.org articles). Covers PPU, APU, DMA, memory maps, CPU opcodes, timing, and controllers. Use keyword search within the index to find the relevant file.
- `.agents/skills/code-review/SKILL.md` — independent code-owner review via a readonly subagent. Checks: `.agents/skills/code-review/references/review-guide.md`.
- `.agents/skills/write-plan/SKILL.md` — 2-layer (L0 + L1) implementation plans and post-implementation semantic reviews via the dual-mode HTML Explorer.
- `.agents/skills/linear/SKILL.md` — Linear team, `SRES-#` identifiers, comments, and MCP tools.
- `.agents/skills/fix-linear-issue/SKILL.md` — end-to-end `/fix-linear-issue` workflow (intake/scout → L0+L1 plan & approve → implement, test & code-review → semantic review & Linear summary).
- `.agents/skills/write-agents-docs/SKILL.md` — follow it when editing any `AGENTS.md` or `//!` file header.
- `.agents/skills/agent-retro/SKILL.md` — only when the user asks to retro a conversation. Suggest only; apply `AGENTS.md` edits with `write-agents-docs`. Skip for implementation plans, issues, and ordinary coding.
- `.agents/skills/health-audit/SKILL.md` — periodic housekeeping: agent/skill files, crate/toolchain freshness, CI alignment and speed.

## Subdirectory AGENTS.md Files

Each module and test directory under `sres_emulator/` and `sres_egui/src` has its own `AGENTS.md` (`find . -name AGENTS.md`). Read the nearest one before editing. Directory files hold local facts and never restate this file.

## Environment Gotchas

- **Nightly Rust**: Required. `rust-toolchain.toml` specifies channel.
- **Nix dev shell**: `flake.nix` (and `.envrc` for `direnv`) provides `rustup`, `cargo-nextest`, `cargo-deny`, `cargo-vet`, `trunk`, `xvfb-run`, and Linux GUI/audio libraries (widget snapshots use `egui_software_backend` and need no GPU). Always use `nix develop` (or `nix develop --command ...`) instead of manually installing system packages.
- **Binary test assets**: `.sfc`, `.xz`, `.png`, `.wav` are committed directly to git (LFS was removed in `309c47b`). Missing files fail the test; Cargo does not reassemble.
- **bass**: Assembler for committed test ROM sources (`arch snes.cpu` / `arch snes.smp`). Test drivers load `.sfc` only.
- **cargo-deny / cargo-vet**: `deny.toml` checks advisories, licenses, bans, and sources (`cargo deny check`); `supply-chain/` tracks `safe-to-run` crate audits (`cargo vet --locked`).
- **Nix dev shell**: On Nix hosts where `cc` is not on default `PATH` (non-interactive shells skip `.envrc`), run Cargo and `./check-all.sh` inside a single `nix develop -c ...` invocation.
- **Git commits**: Agent shells lack an SSH/GPG signing agent; default to `git commit --no-gpg-sign`.
- **cargo-nextest**: Preferred runner. `-E` uses nextest expression syntax (`|` is OR, `+` is AND). Use `--show-progress=none --no-input-handler --failure-output=immediate-final` for full failure output in non-TTY/agent shells (built into `check-all.sh`).
- **trunk**: WASM bundler for `trunk serve` and Pages deploys (provided by `nix develop`). `./check-all.sh wasm` runs `cargo check --target wasm32-unknown-unknown`.

## Cursor Cloud specific instructions

- After the environment loads, update `main` from origin before branching: `git fetch origin main`, then `git pull --ff-only origin main` if already on `main`, otherwise create the work branch from `origin/main`. Snapshot checkouts lag the remote default branch. Stay on an existing PR branch if this run already has one.
- After a pull request is merged, delete its remote head branch: `git push origin --delete <branch>`. Never delete `main`.

## Important Agent Rules
- **Concise**: Speak concisely, drop conversational fillers, pleasantries, rambling explanations. Use simple and direct language.
- **Push back**: Do not blindly agree with inefficient, illogical or requests that lead to bad outcomes. Push back by stating the technical blocker in direct language.
- **Linear commit links**: Include the `SRES-N` issue identifier in commit messages for issue work (e.g. `Fix foo (SRES-46)`); normalize `SRE-N` to `SRES-N`. See `.agents/skills/linear/SKILL.md`.
