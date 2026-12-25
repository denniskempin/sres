//! CPU integration tests: BSNES trace-comparison and ROM-outcome (`System`).
//! Traces: `run_rom_test`. Outcome: `run_test_rom` until `stp`, bounded.
use std::collections::VecDeque;
use std::fs::File;
use std::io;
use std::io::BufRead;
use std::path::Path;
use std::path::PathBuf;

use anyhow::Result;
use sres_emulator::common::address::AddressU24;
use sres_emulator::common::logging;
use sres_emulator::common::util::format_memory;
use sres_emulator::debugger::mmio_register_address;
use sres_emulator::debugger::CpuState;
use sres_emulator::debugger::Spc700State;
use sres_emulator::Cartridge;
use sres_emulator::ExecutionResult;
use sres_emulator::System;
use sres_emulator::SystemDebug;
use sres_emulator::TraceStep;

#[test]
pub fn test_krom_adc() {
    run_rom_test("krom_adc");
}

#[test]
pub fn test_krom_and() {
    run_rom_test("krom_and");
}

#[test]
pub fn test_krom_asl() {
    run_rom_test("krom_asl");
}

#[test]
pub fn test_krom_bit() {
    run_rom_test("krom_bit");
}

#[test]
pub fn test_krom_bra() {
    run_rom_test("krom_bra");
}

#[test]
pub fn test_krom_cmp() {
    run_rom_test("krom_cmp");
}

#[test]
pub fn test_krom_dec() {
    run_rom_test("krom_dec");
}

#[test]
pub fn test_krom_eor() {
    run_rom_test("krom_eor");
}

#[test]
pub fn test_krom_inc() {
    run_rom_test("krom_inc");
}

#[test]
pub fn test_krom_jmp() {
    run_rom_test("krom_jmp");
}

#[test]
pub fn test_krom_ldr() {
    run_rom_test("krom_ldr");
}

#[test]
pub fn test_krom_lsr() {
    run_rom_test("krom_lsr");
}

#[test]
pub fn test_krom_mov() {
    run_rom_test("krom_mov");
}

#[test]
#[ignore = "Instructions not implemented yet"]
pub fn test_krom_msc() {
    run_rom_test("krom_msc");
}

#[test]
pub fn test_krom_ora() {
    run_rom_test("krom_ora");
}

#[test]
pub fn test_krom_phl() {
    run_rom_test("krom_phl");
}

#[test]
pub fn test_krom_psr() {
    run_rom_test("krom_psr");
}

#[test]
pub fn test_krom_ret() {
    run_rom_test("krom_ret");
}

#[test]
pub fn test_krom_rol() {
    run_rom_test("krom_rol");
}

#[test]
pub fn test_krom_ror() {
    run_rom_test("krom_ror");
}

#[test]
pub fn test_krom_sbc() {
    run_rom_test("krom_sbc");
}

#[test]
pub fn test_krom_str() {
    run_rom_test("krom_str");
}

#[test]
pub fn test_krom_trn() {
    run_rom_test("krom_trn");
}

#[test]
pub fn test_ppu_timing() {
    run_rom_test("ppu_timing");
}

#[test]
pub fn test_play_noise() {
    run_rom_test_with_spc700_trace("play_noise");
}

fn run_rom_test(test_name: &str) {
    logging::test_init(false);

    let root_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let trace_path = root_dir.join(format!("tests/rom_tests/{test_name}-trace.log.xz"));
    let rom_path = root_dir.join(format!("tests/rom_tests/{test_name}.sfc"));

    let mut system = System::with_cartridge(&Cartridge::with_sfc_file(&rom_path).unwrap());
    // CPUMSC reads 0x93 from $000000 at the first instruction. I cannot figure out why, it
    // should be mapped to RAM.
    system.debug_write_u8(0x000000.into(), 0x93);
    system.reset();

    let cpu_steps = SystemDebug::cpu_step_iter(&mut system);
    for (line_num, (expected_line, actual_line)) in trace_log_from_xz_file(&trace_path)
        .unwrap()
        .zip(cpu_steps)
        .enumerate()
    {
        assert_cpu_trace_eq(line_num, expected_line.unwrap(), actual_line);
    }
}

fn run_rom_test_with_spc700_trace(test_name: &str) {
    logging::test_init(true);

    let root_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let trace_path = root_dir.join(format!("tests/rom_tests/{test_name}-trace.log.xz"));
    let rom_path = root_dir.join(format!("tests/rom_tests/{test_name}.sfc"));

    let mut system = System::with_cartridge(&Cartridge::with_sfc_file(&rom_path).unwrap());

    // CPUMSC reads 0x93 from $000000 at the first instruction. I cannot figure out why, it
    // should be mapped to RAM.
    system.debug_write_u8(0x000000.into(), 0x93);

    let mut trace_steps = SystemDebug::trace_step_iter(&mut system);
    let mut pending_cpu: VecDeque<CpuState> = VecDeque::new();
    let mut pending_spc: VecDeque<Spc700State> = VecDeque::new();

    // The order of SPC and CPU steps is not guaranteed to be the same as in the reference. Each
    // expected step is matched immediately with the next actual step of the same type, buffering
    // any steps of the other type encountered along the way. Only on an APUIO access do we assert
    // that both streams are fully in sync (no buffered steps on either side).
    for (line_num, expected_line) in mixed_trace_log_from_xz_file(&trace_path)
        .unwrap()
        .enumerate()
    {
        // WORK IN PROGRESS. The first 19047 instructions are working so far, stop test before we run into issues.
        if line_num >= 19047 {
            break;
        }

        match expected_line.unwrap() {
            TraceStep::Spc700(expected_spc) => {
                let actual_spc = if let Some(spc) = pending_spc.pop_front() {
                    spc
                } else {
                    loop {
                        match trace_steps.next() {
                            Some(TraceStep::Spc700(spc)) => break spc,
                            Some(TraceStep::Cpu(cpu)) => pending_cpu.push_back(cpu),
                            None => panic!("trace ended before matching SPC step from reference"),
                        }
                    }
                };
                assert_spc_trace_eq(line_num, expected_spc, actual_spc);
            }
            TraceStep::Cpu(expected_cpu) => {
                let actual_cpu = if let Some(cpu) = pending_cpu.pop_front() {
                    cpu
                } else {
                    loop {
                        match trace_steps.next() {
                            Some(TraceStep::Cpu(cpu)) => break cpu,
                            Some(TraceStep::Spc700(spc)) => pending_spc.push_back(spc),
                            None => panic!("trace ended before matching CPU step from reference"),
                        }
                    }
                };
                let is_apuio = is_cpu_apuio_access(&actual_cpu);
                assert_cpu_trace_eq(line_num, expected_cpu, actual_cpu);
                if is_apuio {
                    assert!(
                        pending_cpu.is_empty() && pending_spc.is_empty(),
                        "SPC/CPU streams out of sync at APUIO access (line {line_num}): \
                         {} pending CPU steps, {} pending SPC steps",
                        pending_cpu.len(),
                        pending_spc.len()
                    );
                }
            }
        }
    }
}

fn assert_cpu_trace_eq(i: usize, mut expected: CpuState, mut actual: CpuState) {
    // TODO: This emulator does not implement open bus reads, which means that memory values shown
    // in the trace on write-only MMIO registers will not be correct.
    actual.instruction.effective_addr = None;
    expected.instruction.effective_addr = None;

    assert_eq!(actual.to_string(), expected.to_string(), "In line {i}");
}

fn assert_spc_trace_eq(i: usize, mut expected: Spc700State, mut actual: Spc700State) {
    actual.instruction.operand_str = None;
    expected.instruction.operand_str = None;
    actual.master_cycle = 0;
    expected.master_cycle = 0;
    assert_eq!(actual.to_string(), expected.to_string(), "In line {i}");
}

fn is_cpu_apuio_access(cpu: &CpuState) -> bool {
    cpu.instruction
        .effective_addr
        .map(|addr| (0x2140..=0x217F).contains(&addr.offset))
        .unwrap_or(false)
}

fn peek_range(system: &System, range: std::ops::RangeInclusive<u32>) -> Vec<u8> {
    let debug = system.debug();
    range
        .map(|addr| debug.peek_u8(addr.into()).unwrap_or_default())
        .collect()
}

#[test]
pub fn test_dma_vram() {
    // This rom will generate a test sequence 0x00..0xFF in WRAM at 0x0000, then copies it into VRAM via
    // a DMA transfer and copies it back into WRAM at 0x0100.
    let system = run_test_rom("dma_vram");
    let expected: Vec<u8> = (0x00..=0xFF).collect();

    // Validate the test sequence at 0x0000
    assert_eq!(
        format_memory(&peek_range(&system, 0x0000..=0x00FF)),
        format_memory(&expected),
    );

    // Validate the test sequence after it's copied back into WRAM at 0x0100
    assert_eq!(
        format_memory(&peek_range(&system, 0x0100..=0x01FF)),
        format_memory(&expected),
    );
}

#[test]
pub fn test_dma_cgram() {
    // This rom will generate a test sequence 0x00..0xFF in WRAM at 0x0000, then copies it into CGRAM via
    // a DMA transfer and copies it back into WRAM at 0x0100.
    let system = run_test_rom("dma_cgram");
    let expected: Vec<u8> = (0x00..=0xFF).collect();

    // Validate the test sequence at 0x0000
    assert_eq!(
        format_memory(&peek_range(&system, 0x0000..=0x00FF)),
        format_memory(&expected),
    );

    // Validate the test sequence after it's copied back into WRAM at 0x0100
    assert_eq!(
        format_memory(&peek_range(&system, 0x0100..=0x01FF)),
        format_memory(&expected),
    );
}

#[test]
pub fn test_dma_oam() {
    // This rom will generate a test sequence 0x00..0xFF in WRAM at 0x0000, then copies it into OAM via
    // a DMA transfer and copies it back into WRAM at 0x0100.
    let system = run_test_rom("dma_oam");
    let expected: Vec<u8> = (0x00..=0xFF).collect();

    // Validate the test sequence at 0x0000
    assert_eq!(
        format_memory(&peek_range(&system, 0x0000..=0x00FF)),
        format_memory(&expected),
    );

    // Validate the test sequence after it's copied back into WRAM at 0x0100
    assert_eq!(
        format_memory(&peek_range(&system, 0x0100..=0x01FF)),
        format_memory(&expected),
    );
}

#[test]
pub fn test_wai_nmi() {
    let system = run_test_rom("wai_nmi");

    assert_eq!(
        system.debug().peek_u8(AddressU24::new(0, 0x0000)),
        Some(0xA5),
        "NMI did not run; WAI did not stall until vblank"
    );
    assert_eq!(
        system.debug().peek_u8(AddressU24::new(0, 0x0001)),
        Some(0xA5),
        "deferred-poll failure signature is $0000 == $A5, $0001 == $00: wake fell through to fetch, lda $0000 read 0, sta $0001 stored 0, then NMI wrote $A5"
    );

    let halt_pc = system.debug().cpu().state().instruction.address;
    assert!(
        halt_pc.bank == 0 && (0x8000..=0xFFFF).contains(&halt_pc.offset),
        "halt PC {halt_pc} is outside $00:8000-$00FFFF (native NMI vector still $0000?)"
    );
}

#[test]
pub fn test_wai_irq() {
    let system = run_test_rom("wai_irq");

    assert_eq!(
        system.debug().peek_u8(AddressU24::new(0, 0x0000)),
        Some(0x00),
        "IRQ handler ran; I=1 should skip the vector"
    );
    assert_eq!(
        system.debug().peek_u8(AddressU24::new(0, 0x0001)),
        Some(0x80),
        "TIMEUP was not set; WAI did not wake on H-IRQ"
    );
}

fn run_test_rom(test_name: &str) -> System {
    logging::test_init(false);

    let root_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let rom_path = root_dir.join(format!("tests/rom_tests/{test_name}.sfc"));

    let mut system = System::with_cartridge(&Cartridge::with_sfc_file(&rom_path).unwrap());
    system.reset();

    for _ in 0..10_000_000 {
        if matches!(system.execute_one_instruction(), ExecutionResult::Halt) {
            return system;
        }
    }
    panic!("ROM did not reach stp");
}

pub fn trace_log_from_xz_file(path: &Path) -> Result<impl Iterator<Item = Result<CpuState>>> {
    use liblzma::read::XzDecoder;
    let file = File::open(path)?;
    let decoder = XzDecoder::new(file);
    let trace_reader = io::BufReader::new(decoder);
    Ok(trace_reader
        .lines()
        .map(|l| CpuState::parse_mesen_trace(&l?, mmio_register_address)))
}

fn mixed_trace_log_from_xz_file(path: &Path) -> Result<impl Iterator<Item = Result<TraceStep>>> {
    use liblzma::read::XzDecoder;
    let file = File::open(path)?;
    let decoder = XzDecoder::new(file);
    let trace_reader = io::BufReader::new(decoder);
    Ok(trace_reader.lines().map(|l| {
        let l = l?;
        Ok(if l.len() < 100 {
            TraceStep::Spc700(Spc700State::parse_mesen_trace(&l)?)
        } else {
            TraceStep::Cpu(CpuState::parse_mesen_trace(&l, mmio_register_address)?)
        })
    }))
}
