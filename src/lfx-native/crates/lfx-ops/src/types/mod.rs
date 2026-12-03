//! rust types for deserialized flow jsons.

mod flow_obj;
mod flow_str;
mod flow_value;
mod intern;
mod number;

pub use flow_obj::FlowObj;
pub(crate) use flow_obj::{Entries, entries_of, small_and_unique};
pub use flow_str::FlowStr;
pub use flow_value::{FlowValue, FlowValueIndex};
pub use intern::Interner;
pub(crate) use number::finite_double;
pub use number::{
    NonFinite, NotANumber, Number, as_double, is_finite_number, is_row_position, utf16_cmp,
};
