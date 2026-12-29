//! [`OrderedMap`]: a map that preserves insert order.
//! We considered using the
//! well known `IndexMap` crate,
//! but deletions that preserve
//! order are O(n). We
//! build a simplified version
//! of an order-preserving map,
//! which can delete entries
//! in O(1) time on average.
//! It preserves order
//! by retaining deleted entries
//! and by marking them as deleted,
//! and discards them
//! later rather than eagerly.
//!
//! The tradeoff is that
//! this map does not support
//! contiguous indexing
//! of its entries as `IndexMap`
//! (e.g., in the backing list,
//! there are no gaps between entries)
//! but an interface that mimics
//! similar behavior can be
//! implemented in the future.
use std::borrow::Borrow;
use std::hash::Hash;

use hashbrown::HashTable;
use hashbrown::hash_table;

use crate::data_structures::hash::State;
use crate::types::FlowString;

/// Map preserving insert order.
/// Deleted `Entry`s stay in `data`
/// until they outnumber non-deleted `Entry`s.
#[derive(Debug, Clone)]
pub struct OrderedMap<K, V> {
    /// The map's actual data
    data: Vec<Entry<K, V>>,
    /// Stores values
    /// by finding where the hashed
    /// key points to and finding the
    /// "next" available slot.
    /// The Values we store in
    /// this table are `usize` integers
    /// pointing to an index in `data`
    /// where the actual value lives.
    index: HashTable<usize>,
    /// The random state used to compute hashes.
    state: State,
}
#[derive(Debug, Clone)]
struct Entry<K, V> {
    /// The hash of the key.
    /// Used to rebuild the table
    /// after clearing garbage in
    /// [`OrderedMap::clear_garbage`]
    /// without re-computing the hashes again.
    hash: u64,
    /// The actual key
    key: K,
    /// The actual value.
    /// Set to None once deleted.
    /// Cleaned up in [`OrderedMap::clear_garbage`].
    value: Option<V>,
}

/// A key in an ordered map that may or may not have a value.
#[derive(Debug)]
pub struct MapEntry<'a, K, V> {
    map: &'a mut OrderedMap<K, V>,
    key: K,
}

impl<'a, K: Hash + Eq, V> MapEntry<'a, K, V> {
    /// Insert the value or replace it in place, returning the occupied entry.
    pub fn insert_entry(self, value: V) -> OccupiedEntry<'a, V> {
        OccupiedEntry(self.map.slot_for_insert(self.key).insert(value))
    }
}

/// An entry holding a value in an ordered map.
#[derive(Debug)]
pub struct OccupiedEntry<'a, V>(&'a mut V);

impl<'a, V> OccupiedEntry<'a, V> {
    /// Consume the entry and borrow its value for the lifetime of the map borrow.
    #[must_use]
    pub fn into_mut(self) -> &'a mut V {
        self.0
    }
}

/// The hash of the entry at position `i`.
fn hash_at<K, V>(data: &[Entry<K, V>]) -> impl Fn(&usize) -> u64 {
    move |&i| data[i].hash
}

/// Whether the entry at position `i` has `key`.
fn has_key<'a, K: Borrow<Q>, V, Q: Eq + ?Sized>(
    data: &'a [Entry<K, V>],
    key: &'a Q,
) -> impl Fn(&usize) -> bool {
    move |&i| data[i].key.borrow() == key
}

impl<K, V> OrderedMap<K, V> {
    pub(super) fn new() -> Self {
        Self {
            data: Vec::new(),
            index: HashTable::new(),
            state: State::default(),
        }
    }

    /// The number of values.
    #[must_use]
    pub fn len(&self) -> usize {
        self.index.len()
    }

    /// Whether the map has no live entries.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
    /// Get the data held under `key`
    pub fn get<Q: Hash + Eq + ?Sized>(&self, key: &Q) -> Option<&V>
    where
        K: Borrow<Q>,
    {
        let i = self.get_index_of(key)?;
        self.data[i].value.as_ref()
    }

    /// Get a mutable reference to the data held under `key`.
    pub fn get_mut<Q: Hash + Eq + ?Sized>(&mut self, key: &Q) -> Option<&mut V>
    where
        K: Borrow<Q>,
    {
        let i = self.get_index_of(key)?;
        self.data[i].value.as_mut()
    }

    /// Whether the map contains `key`.
    pub fn contains_key<Q: Hash + Eq + ?Sized>(&self, key: &Q) -> bool
    where
        K: Borrow<Q>,
    {
        self.get_index_of(key).is_some()
    }

    /// The position of `key`.
    pub fn get_index_of<Q: Hash + Eq + ?Sized>(&self, key: &Q) -> Option<usize>
    where
        K: Borrow<Q>,
    {
        let hash = self.state.hash_one(key);
        self.index.find(hash, has_key(&self.data, key)).copied()
    }

    /// Get an entry for `key` without changing the map.
    pub fn entry(&mut self, key: K) -> MapEntry<'_, K, V>
    where
        K: Hash + Eq,
    {
        MapEntry { map: self, key }
    }

    /// Add a key or replace its value in place.
    /// Return the old value, if any.
    pub(super) fn insert(&mut self, key: K, value: V) -> Option<V>
    where
        K: Hash + Eq,
    {
        self.slot_for_insert(key).replace(value)
    }

    /// Find or append a slot. The caller must fill it before returning.
    fn slot_for_insert(&mut self, key: K) -> &mut Option<V>
    where
        K: Hash + Eq,
    {
        let hash = self.state.hash_one(&key);
        let entry = self
            .index
            .entry(hash, has_key(&self.data, &key), hash_at(&self.data));
        let position = match entry {
            hash_table::Entry::Occupied(slot) => *slot.get(),
            hash_table::Entry::Vacant(slot) => {
                let position = self.data.len();
                self.data.push(Entry {
                    hash,
                    key,
                    value: None,
                });
                slot.insert(position);
                position
            }
        };
        &mut self.data[position].value
    }

    /// Remove `key` and leave its position empty.
    pub fn remove<Q: Hash + Eq + ?Sized>(&mut self, key: &Q) -> Option<V>
    where
        K: Borrow<Q>,
    {
        let hash = self.state.hash_one(key);
        let entry = self.index.find_entry(hash, has_key(&self.data, key)).ok()?;
        let (position, _) = entry.remove();
        self.data[position].value.take()
    }

    /// Clear deleted entries in `data`
    pub(super) fn clear_garbage(&mut self) {
        if self.data.len() - self.len() <= self.len() {
            return;
        }
        // clear the garbage
        self.data.retain(|entry| entry.value.is_some());
        // reduce allocated capacity
        // if 4x larger than current
        // number of stored items
        if self.data.capacity() > 4 * self.data.len().max(4) {
            self.data.shrink_to_fit();
        }
        self.index.clear();
        for (i, entry) in self.data.iter().enumerate() {
            self.index.insert_unique(entry.hash, i, hash_at(&self.data));
        }
    }

    /// The keys and values, in order.
    pub fn iter(&self) -> impl Iterator<Item = (&K, &V)> {
        self.data
            .iter()
            .filter_map(|entry| Some((&entry.key, entry.value.as_ref()?)))
    }

    /// Consume the map and yield its entries in insertion order.
    pub fn into_entries(self) -> impl Iterator<Item = (K, V)> {
        self.data
            .into_iter()
            .filter_map(|entry| Some((entry.key, entry.value?)))
    }

    /// Remove every entry and consume the values in order.
    pub(super) fn drain(&mut self) -> impl Iterator<Item = (K, V)> {
        self.index.clear();
        self.data
            .drain(..)
            .filter_map(|entry| Some((entry.key, entry.value?)))
    }

    /// Remove every entry. Does not reduce allocated capacity.
    pub(super) fn clear(&mut self) {
        self.index.clear();
        self.data.clear();
    }

    /// The number of entries `data` can hold without
    /// re-allocating.
    pub(super) fn capacity(&self) -> usize {
        self.data.capacity()
    }

    pub(super) fn shrink_to_fit(&mut self) {
        self.data.shrink_to_fit();
        self.index.shrink_to_fit(hash_at(&self.data));
    }
}

impl<V> FromIterator<(FlowString, V)> for OrderedMap<FlowString, V> {
    fn from_iter<I: IntoIterator<Item = (FlowString, V)>>(entries: I) -> Self {
        let mut positions = Self::new();
        for (key, value) in entries {
            positions.insert(key, value);
        }
        positions
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn insert_entry_returns_the_stored_value_and_preserves_order_on_replacement() {
        let mut map = OrderedMap::new();
        let value: &mut String = map.entry("a").insert_entry(String::from("one")).into_mut();
        value.push('!');
        assert_eq!(map.get("a").map(String::as_str), Some("one!"));

        map.insert("b", String::from("two"));
        let value = map
            .entry("a")
            .insert_entry(String::from("three"))
            .into_mut();
        value.push('?');
        assert!(
            map.iter()
                .map(|(&k, v)| (k, v.as_str()))
                .eq([("a", "three?"), ("b", "two")])
        );
    }

    #[test]
    fn compaction_keeps_small_maps_indexed_and_preserves_insertion_order() {
        let mut map = OrderedMap::new();
        map.insert(FlowString::from("a"), 1);
        assert_eq!(map.index.len(), 1);
        map.insert(FlowString::from("b"), 2);
        assert_eq!(map.remove("a"), Some(1));
        map.insert(FlowString::from("a"), 3);
        assert!(map.iter().map(|(_, value)| *value).eq([2, 3]));

        assert_eq!(map.remove("b"), Some(2));
        map.clear_garbage();
        assert_eq!(map.data.len(), 1);
        assert_eq!(map.index.len(), 1);
        assert_eq!(map.get("a"), Some(&3));
    }

    #[test]
    fn ordered_map_keeps_order_as_a_python_dict_does() {
        // A plain list with shifting removal is the order a
        // Python dict keeps.
        let mut positions = OrderedMap::new();
        let mut reference: Vec<(String, usize)> = Vec::new();
        let mut seed = 0x9e37_79b9_7f4a_7c15_u64;
        for step in 0..20_000 {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            let key = format!("k{}", seed % 97);
            if seed.is_multiple_of(3) {
                let removed = positions.remove(key.as_str());
                let position = reference.iter().position(|(k, _)| *k == key);
                assert_eq!(removed, position.map(|at| reference.remove(at).1));
            } else {
                positions.insert(FlowString::from(key.as_str()), step);
                match reference.iter_mut().find(|(k, _)| *k == key) {
                    Some(entry) => entry.1 = step,
                    None => reference.push((key, step)),
                }
            }
            if seed.is_multiple_of(5) {
                positions.clear_garbage();
            }
            assert_eq!(positions.len(), reference.len());
            assert!(
                positions.data.len() - positions.len() <= positions.len() + reference.len().max(64)
            );
        }
        let order: Vec<(String, usize)> = positions
            .iter()
            .map(|(k, v)| (k.as_str().to_owned(), *v))
            .collect();
        assert_eq!(order, reference);
        for (key, value) in &reference {
            assert_eq!(positions.get(key.as_str()), Some(value));
            assert_eq!(*positions.get(key.as_str()).unwrap(), *value);
        }
    }
}
