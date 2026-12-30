#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
int dogsc_sha256(const void *bytes, uint32_t size, uint8_t *output);
#ifdef __cplusplus
}
#endif
