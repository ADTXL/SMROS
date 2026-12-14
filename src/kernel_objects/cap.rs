//! Kernel object ids for the capability layer.
//!
//! M1 issues a monotonic koid. The koid counter is a lock-free atomic, so
//! taking an id never spins on `cap_lock` and is safe from IRQ context and
//! from a thread preempted on the same CPU. Later steps that hang
//! capabilities, revocation, and audit records off `cap_lock` must mask IRQs
//! and register a lock-order rank there.

include!("cap_logic_shared.rs");

#[macro_use]
#[allow(unused_macros)]
mod ko_rights_for_cap {
    include!("object_logic_shared.rs");
}

use alloc::vec::Vec;

use super::cap_lock::CapLock;

include!("cap_arena_logic_shared.rs");
include!("cap_arena.rs");

use core::sync::atomic::{AtomicU64, Ordering};

static KOIDS: AtomicU64 = AtomicU64::new(KOID_FIRST);

/// Next never-reused object id. Panics when the injective range is exhausted.
pub fn alloc_koid() -> u64 {
    // One compare-exchange per id (`try_update` / AcqRel): a value is handed
    // out only by the CPU whose exchange moved `next` past it.
    match KOIDS.try_update(Ordering::AcqRel, Ordering::Acquire, |next| {
        smros_cap_koid_step_body!(next).map(|koid| koid + 1)
    }) {
        Ok(koid) => koid,
        Err(_) => panic!("koid space exhausted"),
    }
}

pub fn object_key_for_koid(koid: u64) -> u32 {
    match smros_cap_koid_step_body!(koid) {
        Some(koid) => koid as u32,
        None => panic!("koid is outside the object-key range"),
    }
}

static CAP_ARENA: CapLock<CapArena> = CapLock::new(CapArena::new(CAP_ARENA_LIMIT));

pub fn with_cap_arena<R>(f: impl FnOnce(&CapArena) -> R) -> R {
    let guard = CAP_ARENA.lock();
    f(&guard)
}

pub fn cap_mint_root(
    koid: u64,
    object: u32,
    otype: u8,
    rights: u32,
    owner: u32,
) -> Result<CapId, CapError> {
    CAP_ARENA
        .lock()
        .mint_root(koid, object, otype, rights, owner)
}

pub fn cap_derive(parent: CapId, rights: u32, owner: u32) -> Result<CapId, CapError> {
    CAP_ARENA.lock().derive(parent, rights, owner)
}

pub fn cap_close(id: CapId) -> Result<(), CapError> {
    if id == CAP_NONE {
        return Ok(());
    }
    CAP_ARENA.lock().close(id)
}

pub fn cap_set_owner(id: CapId, owner: u32) -> Result<(), CapError> {
    CAP_ARENA.lock().set_owner(id, owner)
}

pub fn cap_get(id: CapId) -> Option<CapView> {
    CAP_ARENA.lock().get(id)
}

pub fn cap_audit() -> Result<CapAuditStats, CapError> {
    CAP_ARENA.lock().audit()
}

pub fn cap_close_many(ids: &[CapId]) {
    let mut guard = CAP_ARENA.lock();
    for id in ids {
        if *id != CAP_NONE {
            let _ = guard.close(*id);
        }
    }
}

pub fn cap_parent_of(id: CapId) -> Option<CapId> {
    CAP_ARENA.lock().parent_of(id)
}

pub fn cap_derive_many(
    parents: &[CapId],
    owner: u32,
    out: &mut Vec<CapId>,
) -> Result<(), CapError> {
    out.try_reserve_exact(parents.len())
        .map_err(|_| CapError::NoMemory)?;
    let start = out.len();
    for parent in parents {
        let step = {
            let mut guard = CAP_ARENA.lock();
            derive_many_in(&mut guard, &[*parent], owner, None)
        };
        match step {
            Ok(ids) => out.extend(ids),
            Err(error) => {
                let made: Vec<CapId> = out.drain(start..).collect();
                cap_close_many(&made);
                return Err(error);
            }
        }
    }
    Ok(())
}
