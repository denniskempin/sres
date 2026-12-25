//! `SDsp` register read/write sanity.
#![cfg(test)]

use super::*;

#[test]
fn test_read_write_register() {
    let mut s_dsp = SDsp::default();
    s_dsp.write_register(0x0, 0x12);
    assert_eq!(s_dsp.read_register(0x0), 0x12);
}

#[test]
fn unused_registers_store_in_raw() {
    let mut s_dsp = SDsp::default();
    for reg in [
        0x1D, 0x0A, 0x1A, 0x2A, 0x3A, 0x4A, 0x5A, 0x6A, 0x7A, 0x0B, 0x1B, 0x2B, 0x3B, 0x4B, 0x5B,
        0x6B, 0x7B, 0x0E, 0x1E, 0x2E, 0x3E, 0x4E, 0x5E, 0x6E, 0x7E,
    ] {
        s_dsp.write_register(reg, 0xAB);
        assert_eq!(s_dsp.read_register(reg), 0xAB, "unused ${reg:02X}");
    }
}

#[test]
fn kon_is_only_4c() {
    let mut s_dsp = SDsp::default();
    s_dsp.write_register(0x4C, 0x01);
    assert!(s_dsp.voices[0].trigger_on);
    assert!(!s_dsp.voices[1].trigger_on);

    let mut s_dsp = SDsp::default();
    s_dsp.write_register(0x5C, 0xFF);
    assert!(s_dsp.voices.iter().all(|v| !v.trigger_on));
}

#[test]
fn unknown_register_does_not_hit_named_map() {
    let mut s_dsp = SDsp::default();
    s_dsp.write_register(0x00, 0x12);
    s_dsp.write_register(0x80, 0x34);
    assert_eq!(s_dsp.read_register(0x80), 0);
    assert_eq!(s_dsp.read_register(0x00), 0x12);
}

#[test]
fn noise_generator_resets_counter_between_updates() {
    let mut noise = NoiseGenerator::new();
    let initial = noise.bits;

    // Frequency 0 (disabled) never advances the shift register.
    for _ in 0..20 {
        assert_eq!(noise.generate(0), initial);
    }

    // Frequency $1C has divider 4 (8.0 kHz): updates every 4th sample only.
    for _ in 0..3 {
        assert_eq!(noise.generate(0x1C), initial);
    }
    let after_first = noise.generate(0x1C);
    assert_ne!(after_first, initial);

    // Next 3 calls must hold the value until the counter reaches 4 again.
    for _ in 0..3 {
        assert_eq!(noise.generate(0x1C), after_first);
    }
    let after_second = noise.generate(0x1C);
    assert_ne!(after_second, after_first);

    // Frequency $1F has divider 1 (32.0 kHz): updates on every call.
    let after_third = noise.generate(0x1F);
    let after_fourth = noise.generate(0x1F);
    assert_ne!(after_third, after_second);
    assert_ne!(after_fourth, after_third);
}

#[test]
fn flg_bitfields_and_reset_defaults() {
    let default_flg = Flg::default();
    assert_eq!(default_flg.0, 0xE0);
    assert!(default_flg.reset());
    assert!(default_flg.mute());
    assert!(default_flg.echo_disable());
    assert_eq!(default_flg.noise_frequency(), 0);

    let custom = Flg::from(0x1F);
    assert!(!custom.reset());
    assert!(!custom.mute());
    assert!(!custom.echo_disable());
    assert_eq!(custom.noise_frequency(), 0x1F);

    let mut s_dsp = SDsp::default();
    s_dsp.write_register(0x5D, 0x12);
    s_dsp.write_register(0x6C, 0x1F);
    s_dsp.write_register(0x3D, 0xFF);
    assert_eq!(s_dsp.debug().sample_directory(), 0x12);
    assert_eq!(s_dsp.debug().flags(), Flg(0x1F));
    assert_eq!(s_dsp.debug().noise_enable(), 0xFF);

    s_dsp.reset();
    assert_eq!(s_dsp.debug().sample_directory(), 0);
    assert_eq!(s_dsp.debug().flags(), Flg(0xE0));
    assert_eq!(s_dsp.debug().noise_enable(), 0);
}

#[test]
fn generate_sample_saturates_multi_voice_mix() {
    let mut s_dsp = SDsp::default();
    let ram = [0u8; 0x10000];
    // Configure all 8 voices for constant noise at max positive volume & fixed max gain.
    // NoiseGenerator initial bits = 0x4000 (bit 0 == 0 -> sample = -0x4000), so with
    // vol_l = vol_r = -128 or +127 across 8 voices, saturating_add hits i16::MIN/MAX.
    s_dsp.write_register(0x6C, 0x00); // noise freq 0 (constant bits = 0x4000)
    s_dsp.write_register(0x3D, 0xFF); // NON = all 8 voices
    for v in 0..8u8 {
        let base = v << 4;
        s_dsp.write_register(base, 0x7F); // VOLL = +127
        s_dsp.write_register(base + 1, 0x7F); // VOLR = +127
        s_dsp.write_register(base + 5, 0x00); // ADSR off
        s_dsp.write_register(base + 7, 0x7F); // GAIN = fixed 127
    }
    let mixed = s_dsp.generate_sample(&ram);
    assert_eq!(mixed, i16::MIN);
}
