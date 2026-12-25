//! Frontend helpers: `RingBuffer`, `EguiImageImpl` (`Image` → egui `ColorImage`), and `Instant`.
//! `Instant` is `std::time::Instant` natively and `performance.now()` microseconds on WASM.

use std::collections::vec_deque::Iter;
use std::collections::VecDeque;
use std::ops::Add;
use std::ops::AddAssign;
use std::ops::Sub;
use std::ops::SubAssign;
use std::sync::Arc;
use std::time::Duration;

use egui::Color32;
use egui::ColorImage;
use egui::ImageData;
use sres_emulator::common::image::Image;
use sres_emulator::common::image::Rgba32;
#[cfg(target_arch = "wasm32")]
use wasm_bindgen::prelude::*;

#[derive(Clone)]
pub struct RingBuffer<T, const N: usize> {
    pub stack: VecDeque<T>,
}

impl<T, const N: usize> RingBuffer<T, N> {
    pub fn is_empty(&self) -> bool {
        self.stack.is_empty()
    }
    pub fn pop(&mut self) -> T {
        self.stack.pop_front().unwrap()
    }

    pub fn push(&mut self, data: T) {
        self.stack.push_front(data);
        self.stack.truncate(N);
    }

    pub fn iter(&self) -> Iter<'_, T> {
        self.stack.iter()
    }

    pub fn len(&self) -> usize {
        self.stack.len()
    }
}

impl<T, const N: usize> Default for RingBuffer<T, N> {
    fn default() -> Self {
        Self {
            stack: Default::default(),
        }
    }
}
pub struct EguiImageImpl {
    inner: ColorImage,
}

impl Image for EguiImageImpl {
    fn new(width: u32, height: u32) -> Self {
        EguiImageImpl {
            inner: ColorImage::filled([width as usize, height as usize], Color32::TRANSPARENT),
        }
    }

    fn set_pixel(&mut self, index: (u32, u32), value: Rgba32) {
        self.inner[(index.0 as usize, index.1 as usize)] =
            Color32::from_rgba_premultiplied(value.0[0], value.0[1], value.0[2], value.0[3]);
    }
}

impl From<EguiImageImpl> for ImageData {
    fn from(value: EguiImageImpl) -> Self {
        ImageData::Color(Arc::new(value.inner))
    }
}

#[cfg(not(target_arch = "wasm32"))]
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Instant(std::time::Instant);
#[cfg(not(target_arch = "wasm32"))]
impl Instant {
    pub fn now() -> Self {
        Self(std::time::Instant::now())
    }
    pub fn duration_since(&self, earlier: Instant) -> Duration {
        self.0.duration_since(earlier.0)
    }
    pub fn elapsed(&self) -> Duration {
        self.0.elapsed()
    }
    pub fn checked_add(&self, duration: Duration) -> Option<Self> {
        self.0.checked_add(duration).map(Self)
    }
    pub fn checked_sub(&self, duration: Duration) -> Option<Self> {
        self.0.checked_sub(duration).map(Self)
    }
}

#[cfg(target_arch = "wasm32")]
#[wasm_bindgen]
extern "C" {
    #[wasm_bindgen(js_namespace = performance, js_name = now)]
    fn performance_now() -> f64;
}

#[cfg(any(target_arch = "wasm32", test))]
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
struct MicrosInstant(u64);

#[cfg(any(target_arch = "wasm32", test))]
impl MicrosInstant {
    fn from_millis_f64(millis: f64) -> Self {
        Self((millis.max(0.0) * 1000.0) as u64)
    }

    fn duration_since(&self, earlier: Self) -> Duration {
        Duration::from_micros(self.0.saturating_sub(earlier.0))
    }

    fn checked_add(&self, duration: Duration) -> Option<Self> {
        let micros: u64 = duration.as_micros().try_into().ok()?;
        self.0.checked_add(micros).map(Self)
    }

    fn checked_sub(&self, duration: Duration) -> Option<Self> {
        let micros: u64 = duration.as_micros().try_into().ok()?;
        self.0.checked_sub(micros).map(Self)
    }
}

#[cfg(target_arch = "wasm32")]
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Instant(MicrosInstant);
#[cfg(target_arch = "wasm32")]
impl Instant {
    pub fn now() -> Self {
        Self(MicrosInstant::from_millis_f64(performance_now()))
    }
    pub fn duration_since(&self, earlier: Instant) -> Duration {
        self.0.duration_since(earlier.0)
    }
    pub fn elapsed(&self) -> Duration {
        Self::now().duration_since(*self)
    }
    pub fn checked_add(&self, duration: Duration) -> Option<Self> {
        self.0.checked_add(duration).map(Self)
    }
    pub fn checked_sub(&self, duration: Duration) -> Option<Self> {
        self.0.checked_sub(duration).map(Self)
    }
}

impl Add<Duration> for Instant {
    type Output = Instant;
    fn add(self, other: Duration) -> Instant {
        self.checked_add(other).unwrap()
    }
}
impl Sub<Duration> for Instant {
    type Output = Instant;
    fn sub(self, other: Duration) -> Instant {
        self.checked_sub(other).unwrap()
    }
}
impl Sub<Instant> for Instant {
    type Output = Duration;
    fn sub(self, other: Instant) -> Duration {
        self.duration_since(other)
    }
}
impl AddAssign<Duration> for Instant {
    fn add_assign(&mut self, other: Duration) {
        *self = *self + other;
    }
}
impl SubAssign<Duration> for Instant {
    fn sub_assign(&mut self, other: Duration) {
        *self = *self - other;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wasm_instant_duration_since_saturates_on_backward_step() {
        let earlier = MicrosInstant::from_millis_f64(100.5);
        let later = MicrosInstant::from_millis_f64(102.25);
        assert_eq!(later.duration_since(earlier), Duration::from_micros(1750));
        assert_eq!(earlier.duration_since(later), Duration::ZERO);
    }

    #[test]
    fn wasm_instant_clamps_negative_millis_and_checks_arithmetic() {
        assert_eq!(MicrosInstant::from_millis_f64(-5.0), MicrosInstant(0));
        let t = MicrosInstant(1_000);
        assert_eq!(
            t.checked_add(Duration::from_micros(500)),
            Some(MicrosInstant(1_500))
        );
        assert_eq!(
            t.checked_sub(Duration::from_micros(500)),
            Some(MicrosInstant(500))
        );
        assert_eq!(t.checked_sub(Duration::from_micros(1_001)), None);
        assert_eq!(
            MicrosInstant(u64::MAX).checked_add(Duration::from_micros(1)),
            None
        );
    }
}
