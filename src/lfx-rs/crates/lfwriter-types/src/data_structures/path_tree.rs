//! A tree meant to
//! represent paths
//! in a JSON.

use std::hash::Hash;

use super::ordered::OrderedMap;
/// A node whose
/// only data
/// is its children
#[derive(Debug, Clone)]
pub struct Node<K, N> {
    children: OrderedMap<K, N>,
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

    /// Visit this node's children in insertion order.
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
    pub fn get_child(&self, key: &K) -> Option<&N> {
        self.children.get(key)
    }

    /// Get a mutable reference to the child at `key`.
    pub fn get_child_mut(&mut self, key: &K) -> Option<&mut N> {
        self.children.get_mut(key)
    }

    /// Add a child or replace it in place
    /// and return the previous child, if any.
    pub fn insert_child(&mut self, key: K, child: N) -> Option<N> {
        self.children.insert(key, child)
    }

    /// Add a child or replace it in place
    /// and return a mutable reference
    /// to the newly inserted child
    pub fn insert_child_and_get_mut(&mut self, key: K, child: N) -> &mut N {
        self.children.insert_and_get_mut(key, child)
    }

    /// Remove the child at `key` and return it.
    pub fn remove_child(&mut self, key: &K) -> Option<N> {
        self.children.remove(key)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn replacing_a_child_keeps_its_position_and_reinserting_it_appends_it() {
        let mut node = Node::default();
        assert_eq!(node.insert_child("a", 1), None);
        node.insert_child("b", 2);
        assert_eq!(node.insert_child("a", 3), Some(1));
        assert_eq!(
            node.iter_children().collect::<Vec<_>>(),
            [(&"a", &3), (&"b", &2)]
        );
        assert_eq!(node.remove_child(&"a"), Some(3));
        node.insert_child("a", 4);
        assert_eq!(
            node.into_children().collect::<Vec<_>>(),
            [("b", 2), ("a", 4)]
        );
    }
}
