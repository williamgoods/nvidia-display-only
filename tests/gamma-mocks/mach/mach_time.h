#pragma once
#include <stdint.h>
extern uint64_t nvd_test_tick;
inline uint64_t mach_absolute_time() { return nvd_test_tick; }
