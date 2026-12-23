//! [`PendingMap`] stages writes to a map.

use std::borrow::Cow;
use std::convert::Infallible;

use super::ordered::OrderedMap;
use crate::types::FlowString;

/// When `GraphState` commits or discards a batch of node and edge
/// operations, it clears the pending maps. Release their storage
/// if their capacity exceeds this many entries.
const PENDING_MAP_MAX_CAPACITY: usize = 256;

/// A map that stages every
/// write to its base values.
/// Such writes are "pending".
/// Every read first looks up
/// the pending write to a key
/// and falls back to its base
/// value if there isn't one.
///
/// `V` is the type of the value.
/// `C` is the type of a change
/// to a base value. Omit `C`
/// if the map only adds, replaces
/// or deletes values.
#[derive(Debug)]
pub struct PendingMap<V, C = Infallible> {
    /// original base values
    base: OrderedMap<FlowString, V>,
    /// pending writes, one per key
    pending: OrderedMap<FlowString, Write<V, C>>,
}

/// A pending write to a key.
#[derive(Debug)]
enum Write<V, C> {
    /// Append a new key and its value.
    Add(V),
    /// Replace a base value in its original position.
    Set(V),
    /// Apply the change to the
    /// base value at commit.
    Change(C),
    /// Remove the key from the base map.
    Delete,
}

impl<V, C> From<OrderedMap<FlowString, V>> for PendingMap<V, C> {
    fn from(base: OrderedMap<FlowString, V>) -> Self {
        Self {
            base,
            pending: OrderedMap::new(),
        }
    }
}

impl<V, C> Default for PendingMap<V, C> {
    fn default() -> Self {
        OrderedMap::new().into()
    }
}

impl<V, C> PendingMap<V, C> {
    /// The base map before this batch.
    #[must_use]
    pub fn base(&self) -> &OrderedMap<FlowString, V> {
        &self.base
    }

    /// Take the base map after committing
    /// or dropping the pending writes.
    #[must_use]
    pub fn into_base(self) -> OrderedMap<FlowString, V> {
        debug_assert!(self.pending.is_empty());
        self.base
    }

    /// The value of `key` and its
    /// pending change, if any.
    /// After [`Self::change`], we return
    /// `(base_value, Some(change))`.
    /// Otherwise we return `(value, None)`
    /// where `value` is the added, replaced
    /// or unchanged value.
    ///
    /// Returns `None` if `key` was
    /// deleted or does not exist.
    #[must_use]
    pub fn get(&self, key: &str) -> Option<(&V, Option<&C>)> {
        match self.pending.get(key) {
            Some(Write::Add(value) | Write::Set(value)) => Some((value, None)),
            Some(Write::Change(change)) => Some((self.base.get(key)?, Some(change))),
            Some(Write::Delete) => None,
            None => Some((self.base.get(key)?, None)),
        }
    }

    /// Whether `self` contains `key`
    #[must_use]
    pub fn contains(&self, key: &str) -> bool {
        self.get(key).is_some()
    }

    /// The same pairs as [`Self::get`],
    /// in the order the keys will have
    /// after commit. Replacing a base value
    /// keeps the key in its original position.
    /// New keys follow in insert order.
    pub fn staged(&self) -> impl Iterator<Item = (&V, Option<&C>)> {
        let kept = self
            .base
            .iter()
            .filter_map(|(key, value)| match self.pending.get(key) {
                Some(Write::Set(new)) => Some((new, None)),
                Some(Write::Change(change)) => Some((value, Some(change))),
                Some(Write::Delete) => None,
                _ => Some((value, None)),
            });
        let added = self.pending.iter().filter_map(|(_, write)| match write {
            Write::Add(value) => Some((value, None)),
            _ => None,
        });
        kept.chain(added)
    }

    /// Add `key` with the given `value`.
    ///
    /// # Errors
    ///
    /// Returns `value` if either map
    /// already contains `key`. This includes
    /// a base key deleted in this batch.
    pub fn add(&mut self, key: FlowString, value: V) -> Result<(), V> {
        if self.base.contains_key(&key) || self.pending.contains_key(&key) {
            return Err(value);
        }
        self.pending.insert(key, Write::Add(value));
        Ok(())
    }

    /// Replace the base value of `key`
    /// and discard any pending write to it.
    ///
    /// # Errors
    ///
    /// Returns `value` if the base map
    /// does not contain `key`.
    pub fn set(&mut self, key: &str, value: V) -> Result<(), V> {
        if !self.base.contains_key(key) {
            return Err(value);
        }
        self.pending.insert(key.into(), Write::Set(value));
        Ok(())
    }

    /// A mutable reference to the pending
    /// change to the base value of `key`.
    /// The first call creates the change
    /// with `C::default()`.
    ///
    /// Returns `None` if `key` is missing
    /// or was added, replaced or deleted
    /// in this batch.
    pub fn change(&mut self, key: &str) -> Option<&mut C>
    where
        C: Default,
    {
        match self.write_mut(key, |_| Write::Change(C::default()))? {
            Write::Change(change) => Some(change),
            _ => None,
        }
    }

    /// Only the first write needs the base value.
    fn write_mut(
        &mut self,
        key: &str,
        first: impl FnOnce(&V) -> Write<V, C>,
    ) -> Option<&mut Write<V, C>> {
        if !self.pending.contains_key(key) {
            let write = first(self.base.get(key)?);
            self.pending.insert(key.into(), write);
        }
        self.pending.get_mut(key)
    }

    /// Drop the pending write to `key`.
    pub fn cancel(&mut self, key: &str) {
        self.pending.remove(key);
    }

    /// Remove `key` and return its value
    /// and pending change, if any.
    /// We borrow the base value so we
    /// can still drop the batch.
    /// If this batch added `key`,
    /// we just cancel the addition.
    ///
    /// Returns `None` if `key` is missing
    /// or was already deleted.
    pub fn delete(&mut self, key: &str) -> Option<(Cow<'_, V>, Option<C>)>
    where
        V: Clone,
    {
        let Some(base) = self.base.get(key) else {
            let Write::Add(value) = self.pending.remove(key)? else {
                unreachable!("only additions have no base entry");
            };
            return Some((Cow::Owned(value), None));
        };
        match self.pending.insert(key.into(), Write::Delete) {
            Some(Write::Set(value)) => Some((Cow::Owned(value), None)),
            Some(Write::Change(change)) => Some((Cow::Borrowed(base), Some(change))),
            Some(Write::Delete) => None,
            None => Some((Cow::Borrowed(base), None)),
            Some(Write::Add(_)) => unreachable!("a new key has no base entry"),
        }
    }

    /// Make the batch's changes part of the base map.
    /// For each pending change, `apply`
    /// writes it to the base value.
    /// `removed` takes each deleted value.
    ///
    /// # Panics
    ///
    /// A change or deletion has no
    /// corresponding key in the base map.
    pub fn commit_with(
        &mut self,
        mut apply: impl FnMut(&str, &mut V, C),
        mut removed: impl FnMut(V),
    ) {
        for (key, write) in self.pending.drain() {
            match write {
                Write::Add(value) | Write::Set(value) => {
                    self.base.insert(key, value);
                }
                Write::Change(change) => {
                    let value = self
                        .base
                        .get_mut(&key)
                        .expect("only base entries can be modified");
                    apply(&key, value, change);
                }
                Write::Delete => removed(
                    self.base
                        .remove(&key)
                        .expect("only base entries can be deleted"),
                ),
            }
        }
        self.base.clear_garbage();
        self.shrink_large_pending();
    }

    fn shrink_large_pending(&mut self) {
        if self.pending.capacity() > PENDING_MAP_MAX_CAPACITY {
            self.pending.shrink_to_fit();
        }
    }

    /// Drop the batch's changes.
    pub fn drop_pending(&mut self) {
        self.pending.clear();
        self.shrink_large_pending();
    }
}

impl<V> PendingMap<V> {
    /// Add a value, or replace the value of the same key.
    pub fn insert(&mut self, key: impl Into<FlowString>, value: V) {
        let key = key.into();
        let write = if self.base.contains_key(&key) {
            Write::Set(value)
        } else {
            Write::Add(value)
        };
        self.pending.insert(key, write);
    }

    /// [`Self::commit`] and pass each
    /// deleted value to `removed`.
    pub fn commit_removing(&mut self, removed: impl FnMut(V)) {
        self.commit_with(|_, _, never| match never {}, removed);
    }

    /// Make the batch's changes part of the base map.
    pub fn commit(&mut self) {
        self.commit_removing(drop);
    }
}

impl<V: Clone> PendingMap<V> {
    /// Set the value of `key` through
    /// the `writer` function.
    /// We copy the base value only
    /// on the first write to `key`.
    /// Returns `None` if `key` is not found.
    pub fn update<R>(&mut self, key: &str, writer: impl FnOnce(&mut V) -> R) -> Option<R> {
        match self.write_mut(key, |value| Write::Set(value.clone()))? {
            Write::Add(value) | Write::Set(value) => Some(writer(value)),
            _ => None,
        }
    }

    /// [`Self::update`] only if
    /// `cond` holds for the value of `key`.
    /// Returns whether `writer` ran.
    pub fn update_if(
        &mut self,
        key: &str,
        cond: impl FnOnce(&V) -> bool,
        writer: impl FnOnce(&mut V),
    ) -> bool {
        self.get(key).is_some_and(|(value, _)| cond(value)) && self.update(key, writer).is_some()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    #[test]
    fn a_change_keeps_the_base_value_until_commit() {
        let mut map: PendingMap<u32, u32> = base(&["a", "b", "c"]).into_base().into();
        map.add("d".into(), 4).unwrap();
        map.set("b", 20).unwrap();
        *map.change("a").unwrap() += 3;
        *map.change("a").unwrap() += 4;
        map.delete("c");

        assert_eq!(map.get("a"), Some((&1, Some(&7))));
        assert_eq!(map.get("b"), Some((&20, None)));
        assert_eq!(map.get("c"), None);
        assert_eq!(map.get("d"), Some((&4, None)));
        assert_eq!(
            map.staged().collect::<Vec<_>>(),
            [(&1, Some(&7)), (&20, None), (&4, None)]
        );
        let mut removed = Vec::new();
        map.commit_with(
            |_, value, change| *value += change,
            |value| removed.push(value),
        );
        assert_eq!(removed, [3]);
        assert_eq!(map.get("a"), Some((&8, None)));
        assert!(map.base().iter().map(|(_, v)| *v).eq([8, 20, 4]));
    }

    #[test]
    fn only_visible_unreplaced_base_entries_can_change() {
        let mut map: PendingMap<u32, u32> = base(&["a"]).into_base().into();
        assert!(map.change("b").is_none());
        assert_eq!(map.set("b", 2), Err(2));
        map.add("b".into(), 2).unwrap();
        assert!(map.change("b").is_none());
        assert_eq!(map.add("b".into(), 3), Err(3));

        *map.change("a").unwrap() = 5;
        map.cancel("a");
        assert_eq!(map.get("a"), Some((&1, None)));
        *map.change("a").unwrap() = 6;
        assert_eq!(map.delete("a"), Some((Cow::Borrowed(&1), Some(6))));
        assert!(map.delete("a").is_none());
        assert!(map.change("a").is_none());
        assert_eq!(map.add("a".into(), 4), Err(4));
        map.set("a", 8).unwrap();
        assert!(map.change("a").is_none());
        assert_eq!(map.delete("a"), Some((Cow::Owned(8), None)));
        map.drop_pending();
        assert_eq!(map.get("a"), Some((&1, None)));
        assert_eq!(map.get("b"), None);
    }

    #[test]
    fn retained_batch_maps_release_removed_and_refused_payloads() {
        let payload = Arc::new(());
        let weak = Arc::downgrade(&payload);
        let mut layer = PendingMap::default();
        layer.insert("a", payload);
        layer.commit();
        let capacity = layer.pending.capacity();
        assert!(capacity > 0);
        layer.delete("a");
        layer.commit();
        assert_eq!(layer.pending.capacity(), capacity);
        assert!(weak.upgrade().is_none());
        let refused = Arc::new(());
        let weak = Arc::downgrade(&refused);
        layer.insert("refused", refused);
        layer.drop_pending();
        assert!(weak.upgrade().is_none());
    }

    #[test]
    fn large_batch_maps_are_not_retained_after_success_or_rollback() {
        let mut layer = PendingMap::default();
        for i in 0..=PENDING_MAP_MAX_CAPACITY {
            layer.insert(i.to_string(), Arc::new(()));
        }
        layer.commit();
        assert_eq!(layer.pending.capacity(), 0);
        assert_eq!(layer.base.len(), PENDING_MAP_MAX_CAPACITY + 1);
        for i in 0..=PENDING_MAP_MAX_CAPACITY {
            layer.delete(&i.to_string());
        }
        layer.commit();
        assert_eq!(layer.pending.capacity(), 0);
        assert_eq!(layer.base.len(), 0);
        let payload = Arc::new(());
        let weak = Arc::downgrade(&payload);
        layer.insert("refused", payload);
        for i in 0..=PENDING_MAP_MAX_CAPACITY {
            layer.insert(i.to_string(), Arc::new(()));
        }
        layer.drop_pending();
        assert_eq!(layer.pending.capacity(), 0);
        assert!(weak.upgrade().is_none());
    }

    fn base(keys: &[&str]) -> PendingMap<u32> {
        let mut map = PendingMap::default();
        for (&key, value) in keys.iter().zip(1..) {
            map.insert(key, value);
        }
        map.commit();
        map
    }

    fn keys(map: &PendingMap<u32>) -> Vec<&str> {
        map.base.iter().map(|(key, _)| key.as_str()).collect()
    }

    #[test]
    fn a_batch_reads_its_own_writes_and_leaves_the_base_map_alone() {
        let mut map = base(&["a", "b"]);
        map.update("a", |value| *value = 10).unwrap();
        map.delete("b");
        map.insert("c", 3);
        assert_eq!(map.get("a"), Some((&10, None)));
        assert_eq!(map.get("b"), None);
        assert_eq!(map.get("c"), Some((&3, None)));
        assert_eq!(map.base.get("a"), Some(&1));
        assert!(map.base.contains_key("b") && !map.base.contains_key("c"));
    }

    #[test]
    fn a_dropped_batch_leaves_nothing_behind() {
        let mut map = base(&["a", "b"]);
        map.update("a", |value| *value = 10).unwrap();
        map.delete("b");
        map.insert("c", 3);
        map.drop_pending();
        assert_eq!(keys(&map), ["a", "b"]);
        assert_eq!(map.get("a"), Some((&1, None)));
        assert_eq!(map.get("c"), None);
    }

    #[test]
    fn a_committed_batch_writes_its_changes_to_the_base_map() {
        let mut map = base(&["a", "b", "c"]);
        map.insert("x", 24);
        map.update("a", |value| *value = 10).unwrap();
        assert!(matches!(map.delete("b"), Some((Cow::Borrowed(2), None))));
        map.insert("b", 20);
        map.delete("c");
        assert!(map.staged().map(|(v, _)| *v).eq([10, 20, 24]));
        map.commit();
        let entries: Vec<_> = map
            .base
            .iter()
            .map(|(key, value)| (key.as_str(), *value))
            .collect();
        assert_eq!(entries, [("a", 10), ("b", 20), ("x", 24)]);
    }

    #[test]
    fn removals_keep_the_order_of_the_other_entries() {
        let mut map = base(&["a", "b", "c", "d"]);
        map.delete("b");
        map.commit();
        assert_eq!(keys(&map), ["a", "c", "d"]);

        let mut map = base(&["a", "b", "c", "d", "e"]);
        map.insert("x", 24);
        map.insert("y", 25);
        map.insert("z", 26);
        map.delete("x");
        map.delete("b");
        map.delete("d");
        map.commit();
        assert_eq!(keys(&map), ["a", "c", "e", "y", "z"]);

        // Entries near the end are removed one by one.
        let mut map = base(&["a", "b", "c", "d", "e"]);
        map.delete("e");
        map.delete("c");
        map.commit();
        assert_eq!(keys(&map), ["a", "b", "d"]);
    }

    #[test]
    fn an_entry_added_and_removed_in_one_batch_leaves_no_trace() {
        let mut map = base(&["a"]);
        map.insert("x", 24);
        assert_eq!(map.delete("x"), Some((Cow::Owned(24), None)));
        assert!(map.delete("x").is_none());
        map.commit();
        assert_eq!(keys(&map), ["a"]);
    }
}
