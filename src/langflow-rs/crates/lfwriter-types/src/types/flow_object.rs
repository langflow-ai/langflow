//! [`FlowObject`]: representation of a JSON object.
//!
//! The representation uses
//! an array when there are
//! <= [`KV_ARRAY_SIZE`] key-value pairs,
//! because scanning the
//! array seems to be faster
//! than hashing up to that point.
//! When [`KV_ARRAY_SIZE`]
//! is exceeded, the representation
//! gets promoted to a hash map
//! for quicker lookups.
//!
//! Note the use of [`Arc`]:
//! it is used so that the server
//! can safely serialize the flow
//! while it is being written to.
//!
//! Concretely, the server could be
//! checkpointing the flow at revision N
//! (serialize the flow object and store
//! the payload in the database as "revision N").
//! At the same time, the engine could
//! be writing new updates (e.g., revisions N+1 to N+5)
//! to the same in-memory flow object.
//! Using Arc allows the checkpointer
//! to create an Arc clone of the in-memory
//! flow object under a lock. This allows
//! it to safely serialize the flow (which
//! is slower than cloning) outside the lock
//! because the ref-counts let the
//! writing thread know to copy
//! the allocations it is trying to modify.

use super::{FlowString, FlowValue};
use ahash::RandomState as State;
use indexmap::IndexMap;
use std::ops::Index;
use std::sync::Arc;

/// key-value pairs in an object
pub(crate) type KeyValuePair = (FlowString, FlowValue);

/// The maximum size
/// that is used to represent
/// a json-like object with an array.
/// Such array holds key-value tuples
/// representing the object's key-value pairs.
/// When exceeded, those pairs
/// are moved to a hash map.
const KV_ARRAY_SIZE: usize = 32;

/// Internal representation of
/// an object with <= `KV_ARRAY_SIZE`
/// key-value pairs
#[derive(Clone, Default, Debug)]
struct KVArray {
    /// array of key-value pars.
    items: [KeyValuePair; KV_ARRAY_SIZE],
    /// the number of entries
    /// in the array that are
    /// actually in use.
    len: usize,
}

enum KVArrayInsertResult {
    // the key-value pair was new
    // and successfully appended
    Append,
    // the old value held under the
    // provided key was replaced,
    // and it is returned in this variant
    Replace(FlowValue),
    // The key-value pair is new
    // but there is no more room left,
    // so the provided (and owned)
    // key-value pair is handed back to the caller
    NoRoom(FlowString, FlowValue),
}

/// Try not to expose
/// any methods which take
/// a mutable reference to self
/// without an Arc.
impl KVArray {
    /// a read-only slice of the occupied array entries
    fn as_slice(&self) -> &[KeyValuePair] {
        &self.items[..self.len]
    }
    /// the index in the array occupied by `key`, if found
    fn position(&self, key: &str) -> Option<usize> {
        self.as_slice().iter().position(|(k, _)| k.as_str() == key)
    }
    /// a reference to the value held under `key`, if found
    fn get(&self, key: &str) -> Option<&FlowValue> {
        self.as_slice()
            .iter()
            .find(|(k, _)| k.as_str() == key)
            .map(|(_, v)| v)
    }
    /// a reference to the key-value pair at index `i`, if `i` < `self.len`.
    fn get_pair(&self, i: usize) -> Option<(&FlowString, &FlowValue)> {
        if i < self.len {
            let (k, v) = &self.items[i];
            return Some((k, v));
        }
        None
    }
    /// a mutable reference to the value held under `key`, if found.
    fn get_mut(self: &mut Arc<Self>, key: &str) -> Option<&mut FlowValue> {
        let index = self.position(key)?;
        Some(&mut Arc::make_mut(self).items[index].1)
    }

    /// remove the entry identified by `key`
    /// while retaining the order of the remaining entries
    fn shift_remove(self: &mut Arc<Self>, key: &str) -> Option<FlowValue> {
        let index = self.position(key)?;
        let array = Arc::make_mut(self);
        // Move the removed pair to the last occupied slot.
        array.items[index..array.len].rotate_left(1);
        array.len -= 1;
        let (_, value) = std::mem::take(&mut array.items[array.len]);
        Some(value)
    }

    fn insert(self: &mut Arc<Self>, key: FlowString, value: FlowValue) -> KVArrayInsertResult {
        // key already exists, so overwrite its data
        if let Some(old_value) = self.get_mut(key.as_str()) {
            return KVArrayInsertResult::Replace(std::mem::replace(old_value, value));
        }
        // key doesnt exist, so try appending
        if self.len < KV_ARRAY_SIZE {
            let array = Arc::make_mut(self);
            array.items[array.len] = (key, value);
            array.len += 1;
            return KVArrayInsertResult::Append;
        }
        // no room found, give back the owned key-value pair
        KVArrayInsertResult::NoRoom(key, value)
    }
}

/// Iterate over owned key-value pairs of a `Arc<KVArray>`.
/// Each yielded key-value pair is cloned.
///
/// This is cheap for keys as they are
/// [`FlowString`]s, which clone the
/// raw string when it is small
/// enough to be stored inline.
/// OTOH, long strings
/// are owned by [`triomphe::Arc`],
/// so a clone just creates a pointer
/// to the same allocation and bumps
/// the ref-count.
///
/// Similary for the values,
/// they are [`FlowValue`],
/// and each variant is either a small
/// primitive (where raw cloning is cheap)
/// or wrapped in an [`Arc`].
fn iter_kv_from_owned_arr(array: Arc<KVArray>) -> impl Iterator<Item = KeyValuePair> {
    (0..array.len).map(move |i| {
        let Some((key, value)) = array.get_pair(i) else {
            unreachable!(
                "object array is missing entry {i} inside its reported length {}",
                array.len
            )
        };
        (key.clone(), value.clone())
    })
}

type Map<K, V> = IndexMap<K, V, State>;

/// Iterate over owned key-value pairs
/// of a `Arc<Map<FlowString, FlowValue>>`.
/// Each yielded key-value pair is cloned.
/// See `iter_kv_from_owned_arr` for details
/// on cloning.
fn iter_kv_from_owned_map(
    map: Arc<Map<FlowString, FlowValue>>,
) -> impl Iterator<Item = KeyValuePair> {
    (0..map.len()).map(move |i| {
        let Some((key, value)) = map.get_index(i) else {
            unreachable!(
                "object map is missing entry {i} inside its reported length {}",
                map.len()
            )
        };
        (key.clone(), value.clone())
    })
}

#[derive(Debug, Clone)]
enum DataLayout {
    Array(Arc<KVArray>),
    Map(Arc<Map<FlowString, FlowValue>>),
}

impl Default for DataLayout {
    fn default() -> Self {
        Self::Array(Arc::new(KVArray::default()))
    }
}

/// Representation of a JSON object.
#[derive(Debug, Clone, Default)]
pub struct FlowObject {
    data: DataLayout,
}

impl FlowObject {
    /// An empty object.
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    /// An empty object with room for `capacity` keys.
    #[must_use]
    pub fn with_capacity(capacity: usize) -> Self {
        if capacity <= KV_ARRAY_SIZE {
            return Self::default();
        }
        let map = Map::with_capacity_and_hasher(capacity, State::default());
        Self {
            data: DataLayout::Map(Arc::new(map)),
        }
    }

    /// Build an object from key-value pairs in insertion order.
    #[must_use]
    pub fn from_pairs(pairs: impl ExactSizeIterator<Item = KeyValuePair>) -> Self {
        let mut object = Self::with_capacity(pairs.len());
        for (key, value) in pairs {
            object.insert(key, value);
        }
        object
    }

    /// The number of keys.
    #[must_use]
    pub fn len(&self) -> usize {
        match &self.data {
            DataLayout::Array(v) => v.len,
            DataLayout::Map(v) => v.len(),
        }
    }

    /// Whether the object has no keys.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// The value at `key`.
    #[must_use]
    pub fn get(&self, key: &str) -> Option<&FlowValue> {
        match &self.data {
            DataLayout::Array(v) => v.get(key),
            DataLayout::Map(v) => v.get(key),
        }
    }

    /// The value at `key`, to change it.
    pub fn get_mut(&mut self, key: &str) -> Option<&mut FlowValue> {
        match &mut self.data {
            DataLayout::Array(v) => v.get_mut(key),
            DataLayout::Map(v) => Arc::make_mut(v).get_mut(key),
        }
    }

    /// Whether the object has `key`.
    #[must_use]
    pub fn contains_key(&self, key: &str) -> bool {
        self.get(key).is_some()
    }

    /// Insert the `key`-`value` pair.
    /// If `key` already exists,
    /// its existing value will be
    /// replaced and returned.
    pub fn insert(&mut self, key: FlowString, value: FlowValue) -> Option<FlowValue> {
        let array = match &mut self.data {
            DataLayout::Array(array) => array,
            DataLayout::Map(map) => return Arc::make_mut(map).insert(key, value),
        };
        match array.insert(key, value) {
            KVArrayInsertResult::Append => None,
            KVArrayInsertResult::Replace(old_value) => Some(old_value),
            KVArrayInsertResult::NoRoom(key, value) => {
                let mut map = Map::with_capacity_and_hasher(KV_ARRAY_SIZE * 2, State::default());
                map.extend(array.items.iter().map(|(k, v)| (k.clone(), v.clone())));
                map.insert(key, value);
                self.data = DataLayout::Map(Arc::new(map));
                None
            }
        }
    }

    /// Remove a key, keeping the order of the others.
    pub fn remove(&mut self, key: &str) -> Option<FlowValue> {
        match &mut self.data {
            DataLayout::Array(array) => array.shift_remove(key),
            DataLayout::Map(v) => Arc::make_mut(v).shift_remove(key),
        }
    }

    /// The keys and values, in order.
    ///
    /// # Panics
    /// Panics if the internal map length and entry indices disagree.
    pub fn iter(&self) -> impl Iterator<Item = (&FlowString, &FlowValue)> {
        (0..self.len()).map(|index| match &self.data {
            DataLayout::Array(array) => {
                let (key, value) = &array.items[index];
                (key, value)
            }
            DataLayout::Map(map) => map
                .get_index(index)
                .expect("object iterator only visits indexes below the map's length"),
        })
    }

    /// Visit disjoint mutable values in insertion order.
    pub(crate) fn for_each_mut<'a>(
        &'a mut self,
        mut visit: impl FnMut(&FlowString, &'a mut FlowValue),
    ) {
        match &mut self.data {
            DataLayout::Array(array) => {
                let array = Arc::make_mut(array);
                for (key, value) in &mut array.items[..array.len] {
                    visit(key, value);
                }
            }
            DataLayout::Map(map) => {
                for (key, value) in Arc::make_mut(map) {
                    visit(key, value);
                }
            }
        }
    }

    /// The keys, in order.
    pub fn keys(&self) -> impl Iterator<Item = &FlowString> {
        self.iter().map(|(key, _)| key)
    }

    /// The values, in order.
    pub fn values(&self) -> impl Iterator<Item = &FlowValue> {
        self.iter().map(|(_, value)| value)
    }

    /// Consume this object
    /// and return its
    /// collection of key-value
    /// pairs if there are
    /// no other `Arc` pointers
    /// to its allocation.
    #[doc(hidden)]
    #[must_use]
    pub fn into_inner(self) -> Option<Box<dyn Send + 'static>> {
        match self.data {
            DataLayout::Array(v) => {
                let arr = Arc::into_inner(v)?;
                Some(Box::new(arr))
            }
            DataLayout::Map(v) => {
                let map = Arc::into_inner(v)?;
                Some(Box::new(map))
            }
        }
    }

    /// The address of the inner object as `usize`
    #[must_use]
    pub fn as_ptr(&self) -> usize {
        match &self.data {
            DataLayout::Array(v) => Arc::as_ptr(v) as usize,
            DataLayout::Map(v) => Arc::as_ptr(v) as usize,
        }
    }
}

/// Two objects are equal when
/// they hold equal keys and values
/// in the same order.
impl PartialEq for FlowObject {
    fn eq(&self, other: &Self) -> bool {
        self.as_ptr() == other.as_ptr()
            || (self.len() == other.len() && self.iter().eq(other.iter()))
    }
}

impl Eq for FlowObject {}

impl IntoIterator for FlowObject {
    type Item = (FlowString, FlowValue);
    type IntoIter = Box<dyn Iterator<Item = Self::Item>>;

    /// Consume the object and yield its keys and values in order.
    fn into_iter(self) -> Self::IntoIter {
        match self.data {
            DataLayout::Array(arr) => Box::new(iter_kv_from_owned_arr(arr)),
            DataLayout::Map(map) => Box::new(iter_kv_from_owned_map(map)),
        }
    }
}

impl FromIterator<KeyValuePair> for FlowObject {
    fn from_iter<T: IntoIterator<Item = KeyValuePair>>(entries: T) -> Self {
        let pairs: Vec<_> = entries.into_iter().collect();
        Self::from_pairs(pairs.into_iter())
    }
}

/// `map[key]`: panics when the key is missing.
/// make sure only tests use this.
impl Index<&str> for FlowObject {
    type Output = FlowValue;
    fn index(&self, key: &str) -> &FlowValue {
        self.get(key).expect("no entry found for key")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A weak reference to a small object's keys and values.
    fn weak(map: &FlowObject) -> std::sync::Weak<KVArray> {
        match &map.data {
            DataLayout::Array(v) => Arc::downgrade(v),
            DataLayout::Map(_) => panic!("expected array storage"),
        }
    }

    #[test]
    fn consuming_shared_maps_never_destroys_their_payload() {
        let child = FlowObject::new();
        let weak = weak(&child);
        let mut map = FlowObject::new();
        map.insert("child".into(), FlowValue::Object(child));
        let shared = map.clone();
        assert!(map.into_inner().is_none());
        assert!(weak.upgrade().is_some());
        let payload = shared.into_inner().expect("the last owner takes the data");
        assert!(weak.upgrade().is_some());
        drop(payload);
        assert!(weak.upgrade().is_none());
    }

    #[test]
    fn concurrent_last_map_owners_take_at_most_one_payload() {
        let child = FlowObject::new();
        let weak = weak(&child);
        let mut map = FlowObject::new();
        map.insert("child".into(), FlowValue::Object(child));
        let other = map.clone();
        let barrier = Arc::new(std::sync::Barrier::new(2));
        let threads: Vec<_> = [map, other]
            .into_iter()
            .map(|map| {
                let barrier = barrier.clone();
                std::thread::spawn(move || {
                    barrier.wait();
                    map.into_inner()
                })
            })
            .collect();
        let payloads: Vec<_> = threads
            .into_iter()
            .map(|thread| thread.join().unwrap())
            .collect();
        assert!(payloads.iter().flatten().count() <= 1);
        drop(payloads);
        assert!(weak.upgrade().is_none());
    }

    #[test]
    fn objects_keep_their_order_and_take_the_last_repeated_value() {
        let map: FlowObject = [("b", 1_i64), ("a", 2), ("b", 3)]
            .into_iter()
            .map(|(key, value)| (key.into(), FlowValue::from(value)))
            .collect();
        assert!(map.keys().map(FlowString::as_str).eq(["b", "a"]));
        assert_eq!(map["b"], FlowValue::from(3_i64));
    }

    #[test]
    fn remove_returns_the_field_and_preserves_order_at_the_array_limit() {
        for size in [KV_ARRAY_SIZE - 1, KV_ARRAY_SIZE, KV_ARRAY_SIZE + 1] {
            let original = FlowObject::from_pairs(
                (0..size).map(|i| (format!("k{i}").into(), FlowValue::from(i as u64))),
            );
            for index in [0, size / 2, size - 1] {
                let mut map = original.clone();
                let key = format!("k{index}");
                assert_eq!(map.remove(&key), Some(FlowValue::from(index as u64)));
                assert_eq!(map.len(), size - 1);
                assert!(
                    map.iter()
                        .eq(original.iter().filter(|(k, _)| k.as_str() != key))
                );
            }
        }
    }

    #[test]
    fn remove_keeps_the_order() {
        let mut map = FlowObject::new();
        map.insert("".into(), FlowValue::Null);
        map.insert("b".into(), FlowValue::from(2_i64));
        map.insert("c".into(), FlowValue::from(3_i64));
        assert_eq!(map.remove(""), Some(FlowValue::Null));
        assert!(map.keys().map(FlowString::as_str).eq(["b", "c"]));
        let ptr = map.as_ptr();
        assert_eq!(map.insert("".into(), FlowValue::Null), None);
        assert_eq!(map.as_ptr(), ptr);
        assert!(map.keys().map(FlowString::as_str).eq(["b", "c", ""]));
    }

    #[test]
    fn objects_are_equal_only_with_their_entries_in_the_same_order() {
        let pairs = [
            ("a".into(), FlowValue::from(1_i64)),
            ("b".into(), FlowValue::from(2_i64)),
        ];
        let map: FlowObject = pairs.clone().into_iter().collect();
        assert_eq!(map, pairs.clone().into_iter().collect());
        assert_ne!(map, pairs.into_iter().rev().collect());
    }

    #[test]
    fn adaptive_objects_preserve_order_duplicate_and_cow_across_promotion() {
        for size in [1_usize, 4, 8, 9, 32, 33, 40] {
            let mut map = FlowObject::with_capacity(size);
            for i in 0..size {
                map.insert(format!("k{i}").into(), FlowValue::from(i as u64));
            }
            let original = map.clone();
            assert_eq!(
                map.insert("k0".into(), FlowValue::from(99i64)),
                Some(FlowValue::from(0i64))
            );
            assert_eq!(map.keys().next().unwrap().as_str(), "k0");
            assert_eq!(original.get("k0"), Some(&FlowValue::from(0i64)));
            map.insert("k0".into(), FlowValue::from(100i64));
            map.insert("added".into(), FlowValue::Bool(true));
            assert_eq!(map.len(), size + 1);
            map.remove("k0");
            let keys: Vec<_> = map.keys().map(FlowString::as_str).collect();
            let expected: Vec<_> = (1..size)
                .map(|i| format!("k{i}"))
                .chain(["added".to_owned()])
                .collect();
            assert_eq!(keys, expected);
            map.remove("added");
            for i in 1..size {
                *map.get_mut(&format!("k{i}")).unwrap() = FlowValue::Null;
            }
            assert!(map.values().all(FlowValue::is_null));
            assert_eq!(map.into_iter().count(), size - 1);
        }
        let mut map = FlowObject::new();
        for i in 0..KV_ARRAY_SIZE {
            map.insert(format!("k{i}").into(), FlowValue::Null);
        }
        assert!(matches!(&map.data, DataLayout::Array(_)));
        map.insert("k0".into(), FlowValue::Bool(true));
        assert!(matches!(&map.data, DataLayout::Array(_)));
        let original = map.clone();
        map.insert("one more".into(), FlowValue::Null);
        assert!(matches!(&map.data, DataLayout::Map(_)));
        assert_eq!(map.keys().last().unwrap().as_str(), "one more");
        assert!(original.iter().eq(map.iter().take(KV_ARRAY_SIZE)));
    }

    #[test]
    fn adaptive_iterators_report_remaining_length() {
        for size in [4_usize, 16, KV_ARRAY_SIZE + 1] {
            let mut map = FlowObject::with_capacity(size);
            for i in 0..size {
                map.insert(format!("k{i}").into(), FlowValue::from(i as u64));
            }
            {
                let mut entries = map.iter();
                assert_eq!(entries.size_hint(), (size, Some(size)));
                assert_eq!(entries.next().unwrap().0.as_str(), "k0");
                assert_eq!(entries.size_hint(), (size - 1, Some(size - 1)));
            }
            assert!(
                map.into_iter()
                    .eq((0..size).map(|i| (format!("k{i}").into(), FlowValue::from(i as u64))))
            );
        }
    }
}
