//! `RingBuffer` (newest-first, capacity `N`), `EdgeDetector`, and hex memory dumps.
//! `consume_rise`/`consume_fall` clear the latched edge.
use std::collections::vec_deque::Iter;
use std::collections::VecDeque;
use std::io::BufWriter;
use std::io::Write;

use bitcode::Decode;
use bitcode::Encode;

#[derive(Clone, Debug, PartialEq)]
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

    pub fn drain(&mut self) -> impl Iterator<Item = T> + '_ {
        self.stack.drain(..)
    }
}

impl<T, const N: usize> Default for RingBuffer<T, N> {
    fn default() -> Self {
        Self {
            stack: Default::default(),
        }
    }
}

/// A simple edge detector that can be used to detect rising and falling edges of a signal.
/// Used to simplify detection of start/end of vblank, timers, etc.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Encode, Decode)]
pub struct EdgeDetector {
    pub value: bool,
    pub rise_triggered: bool,
    pub fall_triggered: bool,
}

impl EdgeDetector {
    pub fn new() -> Self {
        Self {
            value: false,
            rise_triggered: false,
            fall_triggered: false,
        }
    }

    pub fn update_signal(&mut self, value: bool) {
        if value && !self.value {
            self.rise_triggered = true;
        }
        if !value && self.value {
            self.fall_triggered = true;
        }
        self.value = value;
    }

    pub fn consume_rise(&mut self) -> bool {
        let rise_triggered = self.rise_triggered;
        self.rise_triggered = false;
        rise_triggered
    }
    pub fn consume_fall(&mut self) -> bool {
        let fall_triggered = self.fall_triggered;
        self.fall_triggered = false;
        fall_triggered
    }
}

impl Default for EdgeDetector {
    fn default() -> Self {
        Self::new()
    }
}

pub fn format_memory(memory: &[u8]) -> String {
    let mut writer = BufWriter::new(Vec::new());
    for chunks in memory.chunks(16) {
        for chunk in chunks {
            write!(&mut writer, "{:02X} ", *chunk).unwrap();
        }
        writeln!(&mut writer).unwrap();
    }

    let bytes = writer.into_inner().unwrap();
    String::from_utf8(bytes).unwrap()
}

pub fn format_memory_u16(memory: &[u16]) -> String {
    let mut writer = BufWriter::new(Vec::new());
    for chunks in memory.chunks(16) {
        for chunk in chunks {
            write!(&mut writer, "{:04X} ", *chunk).unwrap();
        }
        writeln!(&mut writer).unwrap();
    }

    let bytes = writer.into_inner().unwrap();
    String::from_utf8(bytes).unwrap()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ring_buffer_push_truncates_and_orders_newest_first() {
        let mut buf: RingBuffer<u32, 3> = RingBuffer::default();
        assert!(buf.is_empty());
        assert_eq!(buf.len(), 0);

        buf.push(1);
        buf.push(2);
        buf.push(3);
        buf.push(4); // evicts 1
        assert!(!buf.is_empty());
        assert_eq!(buf.len(), 3);
        assert_eq!(buf.iter().copied().collect::<Vec<_>>(), vec![4, 3, 2]);
        assert_eq!(buf.pop(), 4);
        assert_eq!(buf.drain().collect::<Vec<_>>(), vec![3, 2]);
        assert!(buf.is_empty());
    }

    #[test]
    fn edge_detector_latches_rise_and_fall_once() {
        let mut edge = EdgeDetector::new();
        assert!(!edge.consume_rise());
        assert!(!edge.consume_fall());

        // Low -> High sets rise once.
        edge.update_signal(true);
        edge.update_signal(true);
        assert!(edge.consume_rise());
        assert!(!edge.consume_rise());
        assert!(!edge.consume_fall());

        // High -> Low sets fall once.
        edge.update_signal(false);
        edge.update_signal(false);
        assert!(edge.consume_fall());
        assert!(!edge.consume_fall());
        assert!(!edge.consume_rise());
    }

    #[test]
    fn format_memory_renders_hex_rows() {
        assert_eq!(format_memory(&[0x01, 0xAB, 0xFF]), "01 AB FF \n");
        assert_eq!(format_memory_u16(&[0x0001, 0xABCD]), "0001 ABCD \n");
    }
}
