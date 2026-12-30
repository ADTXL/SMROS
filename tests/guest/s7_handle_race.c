#define _GNU_SOURCE
#include "s7_svc.h"
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>

enum { THREADS = 8, ROUNDS = 100 };
static uint32_t handle;
static atomic_int ready, epoch, done, wins;
static atomic_uint cpu_mask;

static void *closer(void *arg) {
  (void)arg;
  atomic_fetch_add(&ready, 1);
  for (int i = 1; i <= ROUNDS; i++) {
    while (atomic_load(&epoch) < i) sched_yield();
    int cpu = sched_getcpu();
    if (cpu >= 0 && cpu < 32) atomic_fetch_or(&cpu_mask, 1u << cpu);
    if (!s7_err(s7_sc(S7_HANDLE_CLOSE, handle, 0, 0, 0, 0, 0)))
      atomic_fetch_add(&wins, 1);
    atomic_fetch_add(&done, 1);
  }
  return 0;
}

int main(void) {
  pthread_t threads[THREADS];
  for (int i = 0; i < THREADS; i++) {
    if (pthread_create(&threads[i], 0, closer, 0) != 0) {
      printf("SMP7 handle FAIL thread\n");
      return 1;
    }
  }
  while (atomic_load(&ready) != THREADS) sched_yield();
  uint32_t stale = 0;
  for (int i = 1; i <= ROUNDS; i++) {
    uint64_t created = s7_sc(S7_EVENT_CREATE, 0, 0, 0, 0, 0, 0);
    if (s7_err(created) || created == 0) {
      printf("SMP7 handle FAIL create round=%d\n", i);
      return 1;
    }
    handle = (uint32_t)created;
    if (stale && !s7_err(s7_sc(S7_HANDLE_CLOSE, stale, 0, 0, 0, 0, 0))) {
      printf("SMP7 handle FAIL stale round=%d\n", i);
      return 1;
    }
    // Publish only after every reader completed the preceding generation.
    atomic_store(&wins, 0);
    atomic_store(&done, 0);
    atomic_store(&epoch, i);
    while (atomic_load(&done) != THREADS) sched_yield();
    if (atomic_load(&wins) != 1) {
      printf("SMP7 handle FAIL wins=%d round=%d\n", atomic_load(&wins), i);
      return 1;
    }
    stale = handle;
  }
  for (int i = 0; i < THREADS; i++) {
    if (pthread_join(threads[i], 0) != 0) {
      printf("SMP7 handle FAIL join\n");
      return 1;
    }
  }
  printf("SMP7 handle PASS wins=1 rounds=%d cpus_mask=%u\n", ROUNDS, atomic_load(&cpu_mask));
  return 0;
}
