#include "Common.h"
#include <roapi.h>

API uint32_t dc_version() noexcept { return 1; }
API const wchar_t* dc_error() noexcept { return last_error.c_str(); }
API HRESULT dc_init() noexcept {
    return RoInitialize(RO_INIT_MULTITHREADED);
}
API void dc_done() noexcept { RoUninitialize(); }
