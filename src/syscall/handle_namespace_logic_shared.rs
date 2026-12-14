// Per-process handle slots.
//
// A user-visible handle is either an encoded slot (index + generation) or the
// object id of a kernel object adopted into the same table (channels, Linux
// description handles). Closing a slot bumps its generation, so a reused slot
// rejects the previous encoded value. The kernel table used by EL1 is separate
// and is not represented here.

pub const PROCESS_HANDLE_SLOTS: usize = 1024;
pub const PROCESS_HANDLE_INDEX_BITS: u32 = 10;
pub const PROCESS_HANDLE_PREFIX: u32 = 0x4000_0000;
pub const PROCESS_HANDLE_PREFIX_MASK: u32 = 0xC000_0000;
pub const PROCESS_HANDLE_INDEX_MASK: u32 = (1 << PROCESS_HANDLE_INDEX_BITS) - 1;
pub const PROCESS_HANDLE_GENERATION_MAX: u32 = (1 << (30 - PROCESS_HANDLE_INDEX_BITS)) - 1;

macro_rules! smros_handle_generation_matches_body {
    ($slot_generation:expr, $handle_generation:expr) => {{
        $slot_generation == $handle_generation
    }};
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HandleNamespaceError {
    Missing,
    WrongType,
    AccessDenied,
    Full,
    Invalid,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HandleSlot<T> {
    pub generation: u32,
    /// Set when the generation reaches `PROCESS_HANDLE_GENERATION_MAX`.
    /// A retired slot is never handed out again.
    pub retired: bool,
    pub value: Option<T>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HandleNamespace<T> {
    slots: Vec<HandleSlot<T>>,
    limit: usize,
}

macro_rules! smros_handle_encode_body {
    ($index:expr, $generation:expr, $slots:expr, $gen_max:expr, $prefix:expr, $index_bits:expr) => {{
        if $index >= $slots || $generation == 0 || $generation > $gen_max {
            None
        } else {
            Some($prefix | ($generation << $index_bits) | ($index as u32))
        }
    }};
}

macro_rules! smros_handle_decode_body {
    ($value:expr, $prefix:expr, $prefix_mask:expr, $index_mask:expr, $index_bits:expr, $slots:expr) => {{
        if $value & $prefix_mask != $prefix {
            None
        } else {
            let index = ($value & $index_mask) as usize;
            let generation = ($value & !$prefix_mask) >> $index_bits;
            if index >= $slots || generation == 0 {
                None
            } else {
                Some((index, generation))
            }
        }
    }};
}

/// `0` allowed, `1` missing, `2` wrong type, `3` access denied.
macro_rules! smros_handle_authorize_body {
    ($found:expr, $actual_type:expr, $expected_type:expr, $rights:expr, $required_rights:expr) => {{
        if !$found {
            1u8
        } else if $actual_type != $expected_type {
            2u8
        } else if ($rights & $required_rights) != $required_rights {
            3u8
        } else {
            0u8
        }
    }};
}

macro_rules! smros_handle_next_generation_body {
    ($generation:expr, $gen_max:expr) => {{
        if $generation >= $gen_max {
            None
        } else {
            Some($generation + 1)
        }
    }};
}

macro_rules! smros_handle_fd_slot_available_body {
    ($open_fds:expr, $limit:expr, $replacing:expr) => {{
        $replacing || $open_fds < $limit
    }};
}

// Loop invariants are supplied by the caller (`[]` in the kernel). The whole
// body is wrapped so a Verus harness can pass `verus_exec_expr` without
// changing the value the kernel observes through `smros_plain_expr`.
macro_rules! smros_hns_free_slots_body {
    ($wrap:ident, $slots:expr, $limit:expr, $i:ident, $holes:ident, [$($inv:tt)*]) => {
        $wrap!({
            let mut $holes: usize = 0;
            let mut $i: usize = 0;
            while $i < $slots.len()
                $($inv)*
            {
                if $slots[$i].value.is_none() && !$slots[$i].retired {
                    $holes = $holes + 1;
                }
                $i = $i + 1;
            }
            let slot_len = $slots.len();
            let unallocated = if $limit > slot_len { $limit - slot_len } else { 0 };
            $holes + unallocated
        })
    };
}

macro_rules! smros_hns_find_free_body {
    ($wrap:ident, $slots:expr, $i:ident, $found:ident, [$($inv:tt)*]) => {
        $wrap!({
            let mut $found: Option<usize> = None;
            let mut $i: usize = 0;
            while $i < $slots.len()
                $($inv)*
            {
                if $found.is_none() && $slots[$i].value.is_none() && !$slots[$i].retired {
                    $found = Some($i);
                }
                $i = $i + 1;
            }
            $found
        })
    };
}

macro_rules! smros_hns_lookup_body {
    ($wrap:ident, $slots:expr, $handle:expr) => {
        $wrap!({
            let decoded = smros_handle_decode_body!(
                $handle, 0x4000_0000u32, 0xC000_0000u32, 0x3ffu32, 10, 1024usize
            );
            let answer = if decoded.is_none() {
                None
            } else {
                let pair = decoded.unwrap();
                let index = pair.0;
                let generation = pair.1;
                if index >= $slots.len() {
                    None
                } else if $slots[index].retired
                    || !smros_handle_generation_matches_body!($slots[index].generation, generation)
                    || $slots[index].value.is_none()
                {
                    None
                } else {
                    $slots[index].value.as_ref()
                }
            };
            answer
        })
    };
}

macro_rules! smros_hns_close_body {
    ($wrap:ident, $slots:expr, $handle:expr) => {
        $wrap!({
            let decoded = smros_handle_decode_body!(
                $handle, 0x4000_0000u32, 0xC000_0000u32, 0x3ffu32, 10, 1024usize
            );
            let mut result: Result<_, HandleNamespaceError> = Err(HandleNamespaceError::Missing);
            if decoded.is_some() {
                let pair = decoded.unwrap();
                let index = pair.0;
                let generation = pair.1;
                if index < $slots.len() {
                    let slot_generation = $slots[index].generation;
                    let matches = smros_handle_generation_matches_body!(slot_generation, generation);
                    let occupied = $slots[index].value.is_some();
                    if !$slots[index].retired && matches && occupied {
                        let old = $slots[index].value.unwrap();
                        let next = smros_handle_next_generation_body!(slot_generation, 0x000f_ffffu32);
                        if next.is_some() {
                            $slots[index] = HandleSlot {
                                generation: next.unwrap(),
                                retired: false,
                                value: None,
                            };
                        } else {
                            $slots[index] = HandleSlot {
                                generation: slot_generation,
                                retired: true,
                                value: None,
                            };
                        }
                        result = Ok(old);
                    }
                }
            }
            result
        })
    };
}

macro_rules! smros_hns_insert_body {
    ($wrap:ident, $slots:expr, $limit:expr, $value:expr, $i:ident, $found:ident, [$($inv:tt)*]) => {
        smros_hns_insert_body!(
            $wrap, $slots, $limit, $value, $i, $found, idx, gen, enc, [$($inv)*], []
        )
    };
    ($wrap:ident, $slots:expr, $limit:expr, $value:expr, $i:ident, $found:ident, $idx:ident, $gen:ident, $enc:ident, [$($inv:tt)*], [$($ok_proof:tt)*]) => {
        $wrap!({
            let found = smros_hns_find_free_body!($wrap, $slots, $i, $found, [$($inv)*]);
            let result: Result<u32, HandleNamespaceError>;
            if found.is_some() {
                let $idx = found.unwrap();
                let $gen = $slots[$idx].generation;
                let $enc = smros_handle_encode_body!(
                    $idx, $gen, 1024usize, 0x000f_ffffu32, 0x4000_0000u32, 10
                );
                if $enc.is_none() {
                    result = Err(HandleNamespaceError::Invalid);
                } else {
                    $slots[$idx] = HandleSlot {
                        generation: $gen,
                        retired: false,
                        value: Some($value),
                    };
                    $($ok_proof)*
                    result = Ok($enc.unwrap());
                }
            } else if $slots.len() >= $limit {
                result = Err(HandleNamespaceError::Full);
            } else if $slots.try_reserve(1).is_err() {
                result = Err(HandleNamespaceError::Full);
            } else {
                let $idx = $slots.len();
                let $gen: u32 = 1;
                let $enc = smros_handle_encode_body!(
                    $idx, $gen, 1024usize, 0x000f_ffffu32, 0x4000_0000u32, 10
                );
                if $enc.is_none() {
                    result = Err(HandleNamespaceError::Invalid);
                } else {
                    $slots.push(HandleSlot {
                        generation: $gen,
                        retired: false,
                        value: Some($value),
                    });
                    $($ok_proof)*
                    result = Ok($enc.unwrap());
                }
            }
            result
        })
    };
}
