#include "Common.h"
#include <d3d11.h>
#include <dxgi1_2.h>
#include <dwmapi.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>

namespace {
using namespace winrt::Windows::Graphics;
using namespace winrt::Windows::Graphics::Capture;
using namespace winrt::Windows::Graphics::DirectX;
using winrt::Windows::Graphics::DirectX::Direct3D11::IDirect3DDevice;
using DxgiAccess = ::Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess;
constexpr auto screenFormat = DirectXPixelFormat::B8G8R8A8UIntNormalized;

DWORD checkedWindowOwner(HWND hwnd, DWORD expected) {
    DWORD owner{};
    if (!GetWindowThreadProcessId(hwnd, &owner) || !owner || (expected && expected != owner))
        throw hresult_error(HRESULT_FROM_WIN32(ERROR_INVALID_WINDOW_HANDLE),
                            L"所选窗口已关闭、最小化或禁止录制，请重新选择。");
    return owner;
}

struct Screen {
    GraphicsCaptureItem item{nullptr};
    GraphicsCaptureSession session{nullptr};
    Direct3D11CaptureFramePool pool{nullptr};
    IDirect3DDevice device{nullptr};
    com_ptr<ID3D11Device> d3d;
    com_ptr<ID3D11DeviceContext> context;
    com_ptr<ID3D11Texture2D> staging;
    SizeInt32 size{};
    RECT crop{};
    HWND hwnd{};
    DWORD pid{};
    bool mapped{};
    winrt::event_token closeToken{};
    std::shared_ptr<std::atomic<bool>> closed = std::make_shared<std::atomic<bool>>(false);

    void release() noexcept {
        if (mapped) context->Unmap(staging.get(), 0);
        mapped = false;
    }
    ~Screen() {
        release();
        if (item && closeToken) item.Closed(closeToken);
        try { if (session) session.Close(); } catch (...) {}
        try { if (pool) pool.Close(); } catch (...) {}
        session = nullptr;
        pool = nullptr;
        item = nullptr;
        staging = nullptr;
        if (context) {
            context->ClearState();
            context->Flush();
        }
        try { if (device) device.Close(); } catch (...) {}
    }

    void start(uintptr_t handle, bool isWindow, RECT region, DWORD expectedPid = 0) {
        if (isWindow) {
            hwnd = reinterpret_cast<HWND>(handle);
            pid = checkedWindowOwner(hwnd, expectedPid);
        }
        // Repeated IsSupported calls allocate a capability broker connection
        // on some builds of Windows. Cache only a successful capability probe.
        // Capture permission is still checked by CreateFor... and StartCapture.
        static std::atomic<bool> supported{false};
        if (!supported.load()) {
            if (!GraphicsCaptureSession::IsSupported())
                throw hresult_error(E_NOTIMPL, L"Windows Graphics Capture is not supported.");
            supported.store(true);
        }
        auto factory = winrt::get_activation_factory<GraphicsCaptureItem, IGraphicsCaptureItemInterop>();
        if (isWindow) {
            if (!IsWindow(hwnd) || IsIconic(hwnd) || !IsWindowVisible(hwnd))
                throw hresult_error(E_INVALIDARG, L"所选窗口已关闭或最小化，请先还原窗口。");
            DWORD affinity{};
            if (GetWindowDisplayAffinity(hwnd, &affinity) && affinity != WDA_NONE)
                throw hresult_error(E_ACCESSDENIED, L"所选窗口已禁止录制。");
            // HWNDs can be reused while the capability broker or D3D starts.
            // Bind only to the owner acknowledged when the window was chosen.
            checkedWindowOwner(hwnd, pid);
            check_hresult(factory->CreateForWindow(hwnd, winrt::guid_of<GraphicsCaptureItem>(),
                                                 winrt::put_abi(item)));
            checkedWindowOwner(hwnd, pid);
        } else {
            auto monitor = reinterpret_cast<HMONITOR>(handle);
            MONITORINFO info{sizeof(MONITORINFO)};
            if (!GetMonitorInfoW(monitor, &info)) throw hresult_error(E_INVALIDARG, L"找不到所选显示器。");
            check_hresult(factory->CreateForMonitor(monitor, winrt::guid_of<GraphicsCaptureItem>(),
                                                  winrt::put_abi(item)));
            crop = region;
        }
        closeToken = item.Closed([flag=closed](auto const&, auto const&) { flag->store(true); });
        size = item.Size();
        if (size.Width < 2 || size.Height < 2)
            throw hresult_error(E_INVALIDARG, L"所选来源尺寸无效。");
        if (crop.right && (crop.left < 0 || crop.top < 0 || crop.right > size.Width ||
                 crop.bottom > size.Height || crop.right <= crop.left || crop.bottom <= crop.top))
            throw hresult_error(E_INVALIDARG, L"录制区域超出当前屏幕。");

        // WGC creates a private Direct3D device for each stream. Only pixels 
        // belonging to the selected area are copied into the readable texture.
        auto create = [&](D3D_DRIVER_TYPE driver) {
            return D3D11CreateDevice(nullptr, driver, nullptr, D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                nullptr, 0, D3D11_SDK_VERSION, d3d.put(), nullptr, context.put());
        };
        if (FAILED(create(D3D_DRIVER_TYPE_HARDWARE))) check_hresult(create(D3D_DRIVER_TYPE_WARP));
        auto dxgi = d3d.as<IDXGIDevice>();
        com_ptr<IInspectable> inspectable;
        check_hresult(CreateDirect3D11DeviceFromDXGIDevice(dxgi.get(), inspectable.put()));
        device = inspectable.as<IDirect3DDevice>();
        pool = Direct3D11CaptureFramePool::CreateFreeThreaded(device, screenFormat, 3, size);
        session = pool.CreateCaptureSession(item);
        session.IsCursorCaptureEnabled(false);
        // With a 75 Hz display a nominal 16.7 ms scheduling minimum can
        // quantize updates to every other refresh (~37.5 frames/second).
        // Request the compositor's current cadence and let the timeline
        // choose the desired 30/60 output frames. Older WGC builds lack v5.
        if (auto timing = session.try_as<IGraphicsCaptureSession5>()) {
            try { timing.MinUpdateInterval(winrt::Windows::Foundation::TimeSpan{10'000}); }
            catch (hresult_error const&) { /* keep the supported OS default */ }
        }
        if (hwnd) checkedWindowOwner(hwnd, pid);
        session.StartCapture();
    }

    HRESULT read(VideoPacket& out) {
        release();
        DWORD owner{};
        if (closed->load() || (hwnd && (!GetWindowThreadProcessId(hwnd, &owner) || owner != pid)))
            throw hresult_error(HRESULT_FROM_WIN32(ERROR_INVALID_WINDOW_HANDLE), L"所选窗口或显示器已关闭。");
        auto frame = pool.TryGetNextFrame();
        if (!frame) return S_FALSE;
        // On an overloaded encoder do not introduce an ever-increasing delay.
        for (int i=0; i<2; ++i) {
            auto newer = pool.TryGetNextFrame();
            if (!newer) break;
            frame.Close();
            frame = std::move(newer);
        }
        auto current = frame.ContentSize();
        if (current.Width < 2 || current.Height < 2) return S_FALSE;
        if (size.Width != current.Width || size.Height != current.Height) {
            if (crop.right || !hwnd)
                throw hresult_error(E_ABORT, L"录制期间显示器分辨率已改变，正在保存已有内容。");
            size = current;
            frame.Close();
            staging = nullptr;
            pool.Recreate(device, screenFormat, 3, size);
            return S_FALSE;
        }
        auto access = frame.Surface().as<DxgiAccess>();
        com_ptr<ID3D11Texture2D> texture;
        check_hresult(access->GetInterface(IID_PPV_ARGS(texture.put())));
        D3D11_TEXTURE2D_DESC desc{};
        texture->GetDesc(&desc);
        RECT src = crop.right ? crop : RECT{0,0,current.Width,current.Height};
        if (static_cast<UINT>(src.right) > desc.Width || static_cast<UINT>(src.bottom) > desc.Height)
            return S_FALSE;
        const UINT width = src.right - src.left, height = src.bottom - src.top;
        if (!staging) {
            D3D11_TEXTURE2D_DESC cpu{};
            cpu.Width = width;
            cpu.Height = height;
            cpu.MipLevels = 1;
            cpu.ArraySize = 1;
            cpu.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
            cpu.SampleDesc.Count = 1;
            cpu.Usage = D3D11_USAGE_STAGING;
            cpu.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
            check_hresult(d3d->CreateTexture2D(&cpu, nullptr, staging.put()));
        }
        D3D11_BOX box{UINT(src.left),UINT(src.top),0,UINT(src.right),UINT(src.bottom),1};
        context->CopySubresourceRegion(staging.get(),0,0,0,0,texture.get(),0,&box);
        D3D11_MAPPED_SUBRESOURCE map{};
        check_hresult(context->Map(staging.get(),0,D3D11_MAP_READ,0,&map));
        mapped = true;
        out = {static_cast<const uint8_t*>(map.pData),int(width),int(height),int(map.RowPitch),
               0, frame.SystemRelativeTime().count()};
        frame.Close();
        return S_OK;
    }
};
} // namespace

API HRESULT dc_screen_open(uintptr_t target, int isWindow, int x, int y, int width, int height,
                           Screen** out) noexcept {
    return protect([&]() -> HRESULT {
        auto screen = std::make_unique<Screen>();
        screen->start(target, isWindow!=0, RECT{x,y,x+width,y+height});
        *out = screen.release();
        return S_OK;
    });
}
API HRESULT dc_window_open_confirmed(uintptr_t target, DWORD expectedPid, Screen** out) noexcept {
    if (!out) return E_POINTER;
    *out = nullptr;
    if (!target || !expectedPid) return E_INVALIDARG;
    return protect([&]() -> HRESULT {
        auto screen = std::make_unique<Screen>();
        screen->start(target, true, RECT{}, expectedPid);
        *out = screen.release();
        return S_OK;
    });
}
API HRESULT dc_screen_read(Screen* p, VideoPacket* packet) noexcept {
    return protect([&]() { return p->read(*packet); });
}
API void dc_screen_release(Screen* p) noexcept { p->release(); }
API void dc_screen_close(Screen* p) noexcept { delete p; }
