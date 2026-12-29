// A single source of raw keys for every object published into the process
// namespace. EL0 still sees only its slot and generation. A failed publish
// consumes the key: rolling back the counter could reissue a concurrent ID.
use core::sync::atomic::{AtomicU64, Ordering};

static KOIDS: AtomicU64 = AtomicU64::new(KOID_FIRST);

pub(crate) fn alloc_object_key() -> Option<u32> {
    take_object_key(&KOIDS)
}

fn take_object_key(counter: &AtomicU64) -> Option<u32> {
    // The successful exchange is the linearization point. The sentinel is
    // sticky, even when two CPUs contend for the last available key.
    counter
        .try_update(Ordering::AcqRel, Ordering::Acquire, |next| {
            smros_cap_koid_next_body!(next)
        })
        .ok()
        .map(|issued| issued as u32)
}
