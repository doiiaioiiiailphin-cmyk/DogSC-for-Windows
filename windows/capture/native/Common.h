#pragma once
#include <windows.h>
#include <unknwn.h>
#include <winrt/base.h>
#include <mfapi.h>
#include <mfidl.h>
#include <mfreadwrite.h>
#include <cstdint>
#include <vector>
#include <string>
#include <memory>
#include <algorithm>
#include <utility>
#include <atomic>
#include <mutex>
#include <cmath>

// Each stream has one owning thread, which opens, polls and closes the stream.
#define API extern "C" __declspec(dllexport)
using winrt::check_hresult;
using winrt::com_ptr;
using winrt::hresult_error;
using DeviceCallback = void (__stdcall *)(const wchar_t*, const wchar_t*, int);
inline thread_local std::wstring last_error;

template<typename Fn>
HRESULT protect(Fn&& fn) noexcept {
    try {
        last_error.clear();
        return fn();
    } catch (hresult_error const& e) {
        last_error = e.message();
        return e.code();
    } catch (std::bad_alloc const&) {
        return E_OUTOFMEMORY;
    } catch (...) {
        return E_UNEXPECTED;
    }
}

struct MfScope {
    MfScope() { check_hresult(MFStartup(MF_VERSION, MFSTARTUP_NOSOCKET)); }
    ~MfScope() { MFShutdown(); }
    MfScope(MfScope const&) = delete;
    MfScope& operator=(MfScope const&) = delete;
};

template<typename T> struct CoMem {
    T* value{};
    ~CoMem() { ::CoTaskMemFree(value); }
};

struct VideoPacket {
    const uint8_t* data;
    int width, height, stride;
    int format;  // 0=BGRA, 1=NV12
    int64_t ticks; // QPC in 100 ns units
};

inline int64_t qpc_ticks() {
    LARGE_INTEGER t{}, f{};
    QueryPerformanceCounter(&t);
    QueryPerformanceFrequency(&f);
    return (t.QuadPart / f.QuadPart) * 10'000'000 +
           (t.QuadPart % f.QuadPart) * 10'000'000 / f.QuadPart;
}
