/* RecorderCore uses SHA256 only for stable IDs of detached audio clips. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <bcrypt.h>
#include "digest.h"
int dogsc_sha256(const void *bytes, uint32_t size, uint8_t *output) {
    return BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0, (PUCHAR)bytes, size, output, 32);
}
