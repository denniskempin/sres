//! Shared types used by every emulator layer. This file only declares submodules.

pub mod address;
pub mod bus;
pub mod clock;
pub mod debug_events;
pub mod image;
pub mod logging;
pub mod test_bus;
#[cfg(any(test, feature = "test_util"))]
pub mod test_util;
pub mod uint;
pub mod unimplemented;
pub mod util;
