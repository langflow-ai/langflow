use super::flow_string::{FlowString, INLINE};
use ahash::RandomState as State;
use hashbrown::HashSet;

/// re-use string allocations
#[derive(Debug, Default)]
pub struct Interner {
    small: [FlowString; 16],
    large: Option<HashSet<FlowString, State>>,
}

impl Interner {
    /// If an identical string to `s`
    /// is already stored, then
    /// a clone of it is returned.
    /// Otherwise, stores `s` and returns a clone.
    ///
    /// Note: the clone is a deep copy
    /// only for small strings (<24 bytes),
    /// it is an [`triomphe::Arc`] pointer
    /// for long strings.
    /// See [`FlowString`]'s definition.
    pub fn intern(&mut self, s: &str) -> FlowString {
        if s.len() <= INLINE {
            return FlowString::from(s);
        }
        if let Some(set) = &mut self.large {
            return set.get_or_insert_with(s, |x| FlowString::from(x)).clone();
        }

        let Some(flow_str) = self.intern_small(s) else {
            // the number of stored strings
            // reached `small`'s capacity.
            // Graduate to hashset storage
            // as it will provide faster
            // lookup beyond this point.
            let mut set = HashSet::with_capacity_and_hasher(self.small.len() * 2, State::default());
            set.extend(self.small.iter_mut().map(std::mem::take));

            let flow_str: FlowString = set.get_or_insert_with(s, |x| FlowString::from(x)).clone();
            self.large = Some(set);
            return flow_str;
        };
        flow_str // this is a clone returned by `intern_small`
    }

    fn intern_small(&mut self, s: &str) -> Option<FlowString> {
        for item in &mut self.small {
            if item.is_empty() {
                *item = FlowString::from(s);
            }
            if item.as_str() == s {
                return Some(item.clone());
            }
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_pool_keeps_shared_text_when_it_grows_beyond_small_inputs() {
        let text = "first text, longer than inline text";
        let mut pool = Interner::default();
        let first = pool.intern(text);
        for i in 0..32 {
            pool.intern(&format!("key-{i}, longer than inline text"));
        }
        let again = pool.intern(text);
        drop(pool);
        assert!(std::ptr::eq(first.as_str(), again.as_str()));
        assert_eq!(again.as_str(), text);
    }
}
