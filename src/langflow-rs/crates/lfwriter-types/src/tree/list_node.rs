use super::{Node, WriteNode};
use crate::types::FlowValue;

/// Inserting at index `len` increments `len`.
/// Deletions mark items without changing `len`.
#[derive(Debug, Clone)]
pub struct ListNode {
    node: Node<usize, WriteNode>,
    len: usize,
}

impl ListNode {
    /// Track edits to a base list of length `len`. Start with no pending edits.
    pub(super) fn new(len: usize) -> Self {
        Self {
            node: Node::default(),
            len,
        }
    }

    /// Build a replacement list with one child for each item in `items`.
    pub(super) fn from_items(items: Vec<FlowValue>) -> Self {
        let mut list = Self::new(items.len());
        for (index, item) in items.into_iter().enumerate() {
            list.node.insert_child(index, item.into());
        }
        list
    }

    /// The current list length.
    #[must_use]
    pub fn len(&self) -> usize {
        self.len
    }

    /// Whether the current list length is zero.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    /// The pending edits, in insertion order.
    #[must_use]
    pub fn as_node(&self) -> &Node<usize, WriteNode> {
        &self.node
    }

    /// Consume the list and return its pending edits in insertion order.
    pub(super) fn into_node(self) -> Node<usize, WriteNode> {
        self.node
    }

    /// Borrow the pending edit at `index` mutably. Untouched items have no edit.
    pub(super) fn get_child_mut(&mut self, index: usize) -> Option<&mut WriteNode> {
        self.node.get_child_mut(&index)
    }

    /// Whether `index` is within the current list bounds.
    pub(super) fn contains_index(&self, index: usize) -> bool {
        index < self.len
    }

    /// Replace an item or append at the end. Return the value on an invalid index.
    pub(super) fn set(
        &mut self,
        index: usize,
        value: FlowValue,
    ) -> Result<Option<WriteNode>, FlowValue> {
        if index > self.len || index == usize::MAX {
            return Err(value);
        }
        if index == self.len {
            self.len += 1;
        }
        Ok(self.node.insert_child(index, value.into()))
    }

    /// Mark an existing index as deleted without shifting later items.
    pub(super) fn delete(&mut self, index: usize) -> Option<WriteNode> {
        if !self.contains_index(index) {
            return None;
        }
        self.node.insert_child(index, WriteNode::Delete)
    }

    /// Store `child` at `index` and return a mutable reference to it.
    /// Return `None` if `index` is out of bounds.
    pub(super) fn insert_existing(
        &mut self,
        index: usize,
        child: WriteNode,
    ) -> Option<&mut WriteNode> {
        self.contains_index(index)
            .then(|| self.node.insert_child_and_get_mut(index, child))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_indexes_leave_the_list_unchanged() {
        let mut list = ListNode::new(2);
        for index in [2, 3, usize::MAX] {
            assert!(list.delete(index).is_none());
            assert!(
                list.insert_existing(index, WriteNode::new_walk_object())
                    .is_none()
            );
        }
        for index in [3, usize::MAX] {
            assert_eq!(
                list.set(index, true.into()).unwrap_err(),
                FlowValue::Bool(true)
            );
        }
        assert_eq!(list.len(), 2);
        assert!(list.as_node().is_empty());

        let mut full = ListNode::new(usize::MAX);
        assert!(full.set(usize::MAX, FlowValue::Null).is_err());
        assert_eq!(full.len(), usize::MAX);
        assert!(full.as_node().is_empty());
    }
}
