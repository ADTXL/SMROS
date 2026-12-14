// M3-3 moved free_slots/find_free/lookup/close/insert into the shared file.
// Transfer macros stay here until M3-4. Delete this file when that move finishes.

macro_rules! smros_hns_transfer_check_body {
    ($wrap:ident, $src_slots:expr, $dst_slots:expr, $dst_limit:expr, $handles:expr, $k:ident, $j:ident, [$($inv_resolve:tt)*], [$($inv_distinct:tt)*]) => {{
        let count = $handles.len();
        let mut moved = Vec::new();
        let mut out = Vec::new();
        let result: Result<(Vec<_>, Vec<u32>), HandleNamespaceError>;
        if count == 0 {
            result = Ok((moved, out));
        } else if moved.try_reserve_exact(count).is_err() || out.try_reserve_exact(count).is_err() {
            result = Err(HandleNamespaceError::Full);
        } else {
            let mut failed = false;
            let mut $k: usize = 0;
            while $k < count {
                $($inv_resolve)*
                let decoded = smros_handle_decode_body!(
                    $handles[$k], 0x4000_0000u32, 0xC000_0000u32, 0x3ffu32, 10, 1024usize
                );
                if decoded.is_none() {
                    failed = true;
                } else {
                    let pair = decoded.unwrap();
                    let index = pair.0;
                    let generation = pair.1;
                    if index >= $src_slots.len() {
                        failed = true;
                    } else {
                        let retired = $src_slots[index].retired;
                        let slot_generation = $src_slots[index].generation;
                        let occupied = $src_slots[index].value.is_some();
                        let matches =
                            smros_handle_generation_matches_body!(slot_generation, generation);
                        if retired || !matches || !occupied {
                            failed = true;
                        } else {
                            moved.push($src_slots[index].value.unwrap());
                        }
                    }
                }
                $k = $k + 1;
            }
            let mut $j: usize = 0;
            while $j < count {
                $($inv_distinct)*
                let mut $k: usize = $j + 1;
                while $k < count {
                    if $handles[$j] == $handles[$k] {
                        failed = true;
                    }
                    $k = $k + 1;
                }
                $j = $j + 1;
            }
            let mut holes: usize = 0;
            let mut hole_index: usize = 0;
            while hole_index < $dst_slots.len() {
                if $dst_slots[hole_index].value.is_none() && !$dst_slots[hole_index].retired {
                    holes = holes + 1;
                }
                hole_index = hole_index + 1;
            }
            let dst_len = $dst_slots.len();
            let unallocated = if $dst_limit > dst_len { $dst_limit - dst_len } else { 0 };
            let free = holes + unallocated;
            let need_new = if holes >= count { 0 } else { count - holes };
            if failed {
                result = Err(HandleNamespaceError::Missing);
            } else if free < count {
                result = Err(HandleNamespaceError::Full);
            } else if need_new > 0 && $dst_slots.try_reserve(need_new).is_err() {
                result = Err(HandleNamespaceError::Full);
            } else {
                result = Ok((moved, out));
            }
        }
        result
    }};
}

macro_rules! smros_hns_transfer_within_check_body {
    ($wrap:ident, $slots:expr, $limit:expr, $handles:expr, $k:ident, $j:ident, [$($inv_resolve:tt)*], [$($inv_distinct:tt)*]) => {{
        smros_hns_transfer_check_body!(
            $wrap, $slots, $slots, $limit, $handles, $k, $j, [$($inv_resolve)*], [$($inv_distinct)*]
        )
    }};
}

macro_rules! smros_hns_transfer_commit_body {
    ($wrap:ident, $src_slots:expr, $dst_slots:expr, $moved:expr, $handles:expr, $out:expr, $k:ident, [$($inv_insert:tt)*], [$($inv_close:tt)*]) => {{
        let mut out = $out;
        let moved = $moved;
        let mut failed = false;
        let mut $k: usize = 0;
        while $k < moved.len() {
            $($inv_insert)*
            let mut scan: usize = 0;
            let mut found: Option<usize> = None;
            while scan < $dst_slots.len() {
                if found.is_none() && $dst_slots[scan].value.is_none() && !$dst_slots[scan].retired {
                    found = Some(scan);
                }
                scan = scan + 1;
            }
            let index = if found.is_some() {
                found.unwrap()
            } else {
                let index = $dst_slots.len();
                $dst_slots.push(HandleSlot {
                    generation: 1,
                    retired: false,
                    value: None,
                });
                index
            };
            let generation = $dst_slots[index].generation;
            let encoded = smros_handle_encode_body!(
                index, generation, 1024usize, 0x000f_ffffu32, 0x4000_0000u32, 10
            );
            if encoded.is_none() {
                failed = true;
            } else {
                $dst_slots[index] = HandleSlot {
                    generation,
                    retired: false,
                    value: Some(moved[$k]),
                };
                out.push(encoded.unwrap());
            }
            $k = $k + 1;
        }
        $k = 0;
        while $k < $handles.len() {
            $($inv_close)*
            let decoded = smros_handle_decode_body!(
                $handles[$k], 0x4000_0000u32, 0xC000_0000u32, 0x3ffu32, 10, 1024usize
            );
            if decoded.is_some() {
                let pair = decoded.unwrap();
                let index = pair.0;
                if index < $src_slots.len() {
                    let generation = $src_slots[index].generation;
                    let next = smros_handle_next_generation_body!(generation, 0x000f_ffffu32);
                    if next.is_some() {
                        $src_slots[index] = HandleSlot {
                            generation: next.unwrap(),
                            retired: false,
                            value: None,
                        };
                    } else {
                        $src_slots[index] = HandleSlot {
                            generation,
                            retired: true,
                            value: None,
                        };
                    }
                }
            }
            $k = $k + 1;
        }
        if failed {
            Err(HandleNamespaceError::Invalid)
        } else {
            Ok(out)
        }
    }};
}

macro_rules! smros_hns_transfer_within_commit_body {
    ($wrap:ident, $slots:expr, $moved:expr, $handles:expr, $out:expr, $k:ident, [$($inv_insert:tt)*], [$($inv_close:tt)*]) => {{
        smros_hns_transfer_commit_body!(
            $wrap, $slots, $slots, $moved, $handles, $out, $k, [$($inv_insert)*], [$($inv_close)*]
        )
    }};
}
