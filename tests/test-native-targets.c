#include "target-state.h"
#include <assert.h>
#include <stdio.h>
int main(void) {
    NvdTargetSet set; NvdTargetTicket a, b, c, bad;
    nvd_targets_init(&set, 7);
    for (unsigned i = 0; i < 3; ++i) assert(nvd_target_bind(&set, i, 0x1000 + i, 100 + i, 16384));
    assert(!nvd_target_bind(&set, 0, 0x5555, 123, 1));
    assert(!nvd_target_begin(&set, 0, 1, 16385, &a));
    assert(nvd_target_begin(&set, 0, 1, 16384, &a));
    assert(!nvd_target_accepted(&set, a));
    bad = a; ++bad.cookie; assert(!nvd_target_completed(&set, bad));
    bad = a; ++bad.epoch; assert(!nvd_target_completed(&set, bad));
    bad = a; ++bad.allocation; assert(!nvd_target_completed(&set, bad));
    bad = a; ++bad.sequence; assert(!nvd_target_completed(&set, bad));
    assert(nvd_target_completed(&set, a) && nvd_target_accepted(&set, a));
    assert(!nvd_target_begin(&set, 0, 2, 16384, &a));
    assert(nvd_target_begin(&set, 1, 2, 16384, &b));
    assert(nvd_target_completed(&set, b) && nvd_target_accepted(&set, b));
    assert(set.front == 1 && set.previous == 0);
    assert(!nvd_target_begin(&set, 0, 3, 16384, &c));
    assert(!nvd_target_begin(&set, 1, 3, 16384, &c));
    assert(nvd_target_begin(&set, 2, 3, 16384, &c));
    assert(nvd_target_completed(&set, c));
    assert(!nvd_target_accepted(&set, c)); /* previous still scanning: cannot retire it */
    assert(nvd_target_prior_latched(&set) && nvd_target_accepted(&set, c));
    assert(set.front == 2 && set.previous == 1);
    assert(!nvd_target_completed(&set, a)); /* old ticket cannot revalidate a front */
    assert(nvd_target_begin(&set, 0, 4, 16384, &a));
    assert(nvd_target_quarantine(&set, a));
    assert(!nvd_target_completed(&set, a) && !nvd_target_accepted(&set, a));
    assert(!nvd_target_begin(&set, 0, 5, 16384, &a));
    nvd_targets_init(&set, 8);
    for (unsigned i = 0; i < 3; ++i) assert(nvd_target_bind(&set, i, 0x1000 + i, 100 + i, 16384));
    assert(!nvd_target_completed(&set, c)); /* address reuse across mode epoch */
    puts("PASS native target identity, epoch, front/previous retirement and uncertain DMA quarantine");
}
