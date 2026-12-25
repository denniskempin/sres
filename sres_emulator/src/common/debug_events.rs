//! `DebugEventCollectorRef` for components to emit debugger events.
//! `on_event`/`on_event_with`/`on_error`/`on_unimplemented` no-op unless their per-instance `event_mask` bit is set.
//! `on_event_with` builds the event only when the corresponding interest bit is active.
use std::ops::Deref;
use std::sync::atomic::AtomicU32;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::sync::Mutex;

use crate::common::unimplemented::UnimplementedBehavior;

/// Per-instance event-interest bitmask flags stored in `Arc<AtomicU32>`.
pub mod event_mask {
    pub const NONE: u32 = 0;
    pub const CPU_STEP: u32 = 1 << 0;
    pub const CPU_INTERRUPT: u32 = 1 << 1;
    pub const MAIN_BUS_READ: u32 = 1 << 2;
    pub const MAIN_BUS_WRITE: u32 = 1 << 3;
    pub const SPC700_STEP: u32 = 1 << 4;
    pub const APU_BUS_READ: u32 = 1 << 5;
    pub const APU_BUS_WRITE: u32 = 1 << 6;
    pub const ERROR: u32 = 1 << 7;
    pub const UNIMPLEMENTED: u32 = 1 << 8;
    pub const ALL: u32 = (1 << 9) - 1;
}

pub trait DebugErrorCollector {
    fn on_error(&mut self, message: String);
    fn on_unimplemented(&mut self, behavior: UnimplementedBehavior);
}

pub trait DebugEventCollector<EventT>: DebugErrorCollector {
    fn on_event(&mut self, event: EventT);
}

/// Wrapper to a dyn trait reference of a DebugEventCollector paired with its per-instance
/// event-interest bitmask.
///
/// This is used by emulator components to generate events, which can then be
/// collected by the debugger without global state or lock contention on the hot path.
#[derive(Clone)]
pub struct DebugEventCollectorRef<EventT> {
    collector: Arc<Mutex<dyn DebugEventCollector<EventT> + Send>>,
    interest: Arc<AtomicU32>,
}

impl<EventT> DebugEventCollectorRef<EventT> {
    pub fn new(
        collector: Arc<Mutex<dyn DebugEventCollector<EventT> + Send>>,
        interest: Arc<AtomicU32>,
    ) -> Self {
        Self {
            collector,
            interest,
        }
    }

    #[inline(always)]
    pub fn on_event(&self, mask: u32, event: EventT) {
        if (self.interest.load(Ordering::Relaxed) & mask) != 0 {
            self.dispatch_event(event);
        }
    }

    #[inline(always)]
    pub fn on_event_with(&self, mask: u32, make: impl FnOnce() -> EventT) {
        if (self.interest.load(Ordering::Relaxed) & mask) != 0 {
            self.dispatch_event(make());
        }
    }

    #[inline(always)]
    pub fn on_error(&self, message: String) {
        if (self.interest.load(Ordering::Relaxed) & event_mask::ERROR) != 0 {
            self.dispatch_error(message);
        }
    }

    #[inline(always)]
    pub fn on_unimplemented(&self, behavior: UnimplementedBehavior) {
        if (self.interest.load(Ordering::Relaxed) & event_mask::UNIMPLEMENTED) != 0 {
            self.dispatch_unimplemented(behavior);
        }
    }

    #[cold]
    fn dispatch_event(&self, event: EventT) {
        self.collector.deref().lock().unwrap().on_event(event);
    }

    #[cold]
    fn dispatch_error(&self, message: String) {
        self.collector.deref().lock().unwrap().on_error(message);
    }

    #[cold]
    fn dispatch_unimplemented(&self, behavior: UnimplementedBehavior) {
        self.collector
            .deref()
            .lock()
            .unwrap()
            .on_unimplemented(behavior);
    }
}

/// Collector that drops events, errors, and unimplemented reports.
pub fn noop_collector<EventT>() -> DebugEventCollectorRef<EventT> {
    DebugEventCollectorRef::new(
        Arc::new(Mutex::new(NoopDebugEventCollector {})),
        Arc::new(AtomicU32::new(event_mask::NONE)),
    )
}

struct NoopDebugEventCollector {}

impl DebugErrorCollector for NoopDebugEventCollector {
    fn on_error(&mut self, _message: String) {}
    fn on_unimplemented(&mut self, _behavior: UnimplementedBehavior) {}
}

impl<EventT> DebugEventCollector<EventT> for NoopDebugEventCollector {
    fn on_event(&mut self, _event: EventT) {}
}

#[cfg(test)]
pub mod test {
    use super::*;

    pub fn mock_collector<EventT>() -> DebugEventCollectorRef<EventT> {
        noop_collector()
    }
}
