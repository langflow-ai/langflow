//! A tree whose paths are sequences of keys.
//! Each node keeps its children in insertion order.
//! The child type decides which children can have children of their own.

use std::hash::Hash;

use super::ordered::OrderedMap;

/// The children of one path in a tree.
#[derive(Debug, Clone)]
pub struct Node<K, N> {
    children: OrderedMap<N, K>,
}

impl<K, N> Default for Node<K, N> {
    fn default() -> Self {
        Self {
            children: OrderedMap::new(),
        }
    }
}

impl<K, N> Node<K, N> {
    /// Whether this node has no children.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.children.is_empty()
    }

    /// Visit the immediate children in insertion order.
    pub fn iter_children(&self) -> impl Iterator<Item = (&K, &N)> {
        self.children.iter()
    }

    /// Consume the node and yield its children in insertion order.
    pub fn into_children(self) -> impl Iterator<Item = (K, N)> {
        self.children.into_entries()
    }
}

impl<K: Eq + Hash, N> Node<K, N> {
    /// Get the child at `key`.
    pub fn child(&self, key: &K) -> Option<&N> {
        self.children.get(key)
    }

    /// Get the child at `key` to change it.
    pub fn child_mut(&mut self, key: &K) -> Option<&mut N> {
        self.children.get_mut(key)
    }

    /// Add a child or replace it in place.
    pub fn insert(&mut self, key: K, child: N) {
        self.children.insert(key, child);
    }

    /// Remove the child at `key` and return it.
    pub fn remove(&mut self, key: &K) -> Option<N> {
        self.children.remove(key)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn replacing_a_child_keeps_its_position_and_reinserting_it_appends_it() {
        let mut node = Node::default();
        node.insert("a", 1);
        node.insert("b", 2);
        node.insert("a", 3);
        assert_eq!(
            node.iter_children().collect::<Vec<_>>(),
            [(&"a", &3), (&"b", &2)]
        );
        assert_eq!(node.remove(&"a"), Some(3));
        node.insert("a", 4);
        assert_eq!(
            node.into_children().collect::<Vec<_>>(),
            [("b", 2), ("a", 4)]
        );
    }
}
