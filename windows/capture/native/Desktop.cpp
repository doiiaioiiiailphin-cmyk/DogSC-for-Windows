// Only physical rectangles for the selected capture area cross this boundary.
// No screen DC, secondary capture, item name, text, wallpaper or file lookup.
#include "Common.h"
#include <UIAutomation.h>
#include <commctrl.h>
#include <dwmapi.h>
#include <wrl/client.h>

namespace {
using Microsoft::WRL::ComPtr;
enum Kind : int { Cover = 0, Icon = 1, Tray = 2, Uncertain = 3 };
struct Area { int kind; RECT rect; };

struct Dpi {
    DPI_AWARENESS_CONTEXT previous{SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)};
    ~Dpi() { if (previous) SetThreadDpiAwarenessContext(previous); }
};

[[noreturn]] void unavailable() {
    throw hresult_error(E_FAIL, L"无法确认桌面图标或任务栏的位置。");
}

DWORD owner(HWND hwnd) {
    DWORD pid{};
    if (!hwnd || !GetWindowThreadProcessId(hwnd,&pid) || !pid) unavailable();
    return pid;
}

struct DesktopLayout {
    HMONITOR monitor{};
    RECT bounds{}, viewport{};
    ComPtr<IUIAutomation> automation;
    ComPtr<IUIAutomationCacheRequest> request;
    ComPtr<IUIAutomationCondition> items;

    void init() {
        if (automation) return;
        check_hresult(CoCreateInstance(__uuidof(CUIAutomation8),nullptr,CLSCTX_INPROC_SERVER,
                                      IID_PPV_ARGS(automation.GetAddressOf())));
        ComPtr<IUIAutomation2> bounded;
        check_hresult(automation.As(&bounded));
        check_hresult(bounded->put_ConnectionTimeout(220));
        check_hresult(bounded->put_TransactionTimeout(180));
        check_hresult(automation->CreateCacheRequest(request.GetAddressOf()));
        check_hresult(request->put_AutomationElementMode(AutomationElementMode_None));
        check_hresult(request->put_TreeScope(TreeScope_Element));
        check_hresult(request->AddProperty(UIA_BoundingRectanglePropertyId));
        VARIANT type{};
        type.vt = VT_I4;
        type.lVal = UIA_ListItemControlTypeId;
        check_hresult(automation->CreatePropertyCondition(UIA_ControlTypePropertyId,type,items.GetAddressOf()));
    }

    static int item_count(HWND list) {
        // This is a count-only query to the verified Shell list view. No
        // pointer payload, remote allocation or window text is involved.
        DWORD_PTR count{};
        if (!SendMessageTimeoutW(list,LVM_GETITEMCOUNT,0,0,
                SMTO_ABORTIFHUNG|SMTO_BLOCK|SMTO_ERRORONEXIT,180,&count) || count>16384)
            unavailable();
        return static_cast<int>(count);
    }

    void icons(HWND list, std::vector<Area>& output) {
        if (!IsWindowVisible(list)) return;  // Explorer has hidden its own list
        auto editing = FindWindowExW(list,nullptr,L"Edit",nullptr);
        if (editing && IsWindowVisible(editing)) unavailable();
        const auto count = item_count(list);
        if (!count) return;
        init();
        ComPtr<IUIAutomationElement> container;
        ComPtr<IUIAutomationElementArray> children;
        check_hresult(automation->ElementFromHandle(list,container.GetAddressOf()));
        check_hresult(container->FindAllBuildCache(TreeScope_Children,items.Get(),request.Get(),children.GetAddressOf()));
        if (!children) unavailable();
        int found{};
        check_hresult(children->get_Length(&found));
        if (count!=found) unavailable();
        const auto dpi = GetDpiForWindow(list);
        const int margin = std::max(3,MulDiv(4,static_cast<int>(dpi),96));
        for (int i=0; i<count; ++i) {
            ComPtr<IUIAutomationElement> child;
            check_hresult(children->GetElement(i,child.GetAddressOf()));
            RECT box{}, clipped{};
            check_hresult(child->get_CachedBoundingRectangle(&box));
            if (IsRectEmpty(&box)) unavailable();
            // Include Explorer's small glow around the icon and its caption.
            InflateRect(&box,margin,margin);
            if (IntersectRect(&clipped,&box,&viewport)) output.push_back({Icon,clipped});
        }
        if (count != item_count(list) || !IsWindowVisible(list)) unavailable();
    }

    void scan(bool hideIcons, bool hideTray, std::vector<Area>& output) {
        Dpi dpi;
        MONITORINFO info{sizeof(info)};
        RECT overlap{};
        if (!dpi.previous || !GetMonitorInfoW(monitor,&info) || !EqualRect(&bounds,&info.rcMonitor) ||
                !IntersectRect(&overlap,&bounds,&viewport) || !EqualRect(&overlap,&viewport)) unavailable();
        auto shell = GetShellWindow();
        auto shellPid = owner(shell);
        struct State {
            DWORD shellPid;
            RECT viewport;
            std::vector<Area>* output;
            bool needIcons;
            HWND list{}, taskbar{};
            bool trayHere{}, failed{};
        } state{shellPid,viewport,&output,hideIcons};
        // Walk top-to-bottom. In particular tooltips and popup menus above
        // Explorer must be kept even when the taskbar itself is filtered.
        auto callback = [](HWND hwnd, LPARAM value) noexcept -> BOOL {
            auto& s = *reinterpret_cast<State*>(value);
            try {
                if (!IsWindowVisible(hwnd) || IsIconic(hwnd)) return TRUE;
                DWORD cloaked{};
                const bool cloakKnown = SUCCEEDED(DwmGetWindowAttribute(
                    hwnd,DWMWA_CLOAKED,&cloaked,sizeof(cloaked)));
                if (cloakKnown && cloaked) return TRUE;
                auto pid = owner(hwnd);
                WCHAR cls[256]{};
                if (!GetClassNameW(hwnd,cls,256)) unavailable();
                const bool trusted = pid==s.shellPid;
                if (trusted && (!wcscmp(cls,L"Progman") || !wcscmp(cls,L"WorkerW"))) {
                    if (!s.needIcons) return TRUE;
                    auto folder = FindWindowExW(hwnd,nullptr,L"SHELLDLL_DefView",nullptr);
                    if (folder) {
                        auto list = FindWindowExW(folder,nullptr,WC_LISTVIEWW,nullptr);
                        if (!list || s.list || owner(list)!=s.shellPid || owner(folder)!=s.shellPid) unavailable();
                        s.list = list;
                    }
                    return TRUE;
                }
                const bool primary = trusted && !wcscmp(cls,L"Shell_TrayWnd");
                const bool tray = primary || (trusted && !wcscmp(cls,L"Shell_SecondaryTrayWnd"));
                if (primary) s.taskbar = hwnd;
                RECT frame{}, clipped{};
                const bool frameKnown = SUCCEEDED(DwmGetWindowAttribute(
                    hwnd,DWMWA_EXTENDED_FRAME_BOUNDS,&frame,sizeof(frame))) && !IsRectEmpty(&frame);
                if (!frameKnown) {
                    if (!GetWindowRect(hwnd,&frame)) unavailable();
                }
                if (tray) {
                    RECT whole{};
                    if (!GetWindowRect(hwnd,&whole)) unavailable();
                    UnionRect(&frame,&whole,&frame);
                }
                if (!IntersectRect(&clipped,&s.viewport,&frame)) return TRUE;
                DWORD affinity{};
                if (!tray && GetWindowDisplayAffinity(hwnd,&affinity) && affinity==WDA_EXCLUDEFROMCAPTURE)
                    return TRUE;
                auto kind = tray ? Tray : Cover;
                if (tray) {
                    s.trayHere = true;
                    s.output->push_back({kind,clipped});
                } else {
                    SetLastError(0);
                    const auto ex = GetWindowLongPtrW(hwnd,GWL_EXSTYLE);
                    if ((!ex && GetLastError()) || !cloakKnown || !frameKnown ||
                            (ex & WS_EX_TRANSPARENT)) kind = Uncertain;
                    // A bounding box is not evidence of opaque pixels inside a
                    // shaped window. Refuse only when it overlaps a requested
                    // mask, never hide part of the foreground application.
                    RECT region{};
                    const auto shape = GetWindowRgnBox(hwnd,&region);
                    if (shape == NULLREGION || shape == COMPLEXREGION) kind = Uncertain;
                    if (shape == SIMPLEREGION) {
                        RECT whole{};
                        if (!GetWindowRect(hwnd,&whole)) unavailable();
                        OffsetRect(&region,whole.left,whole.top);
                        if (!EqualRect(&region,&whole)) kind = Uncertain;
                    }
                    if ((ex&WS_EX_LAYERED)!=0) {
                        BYTE opacity{};
                        DWORD flags{};
                        if (!GetLayeredWindowAttributes(hwnd,nullptr,&opacity,&flags) ||
                                flags!=LWA_ALPHA || opacity!=255) kind = Uncertain;
                    }
                    s.output->push_back({kind,clipped});
                    // The DWM can round captioned windows even when User32
                    // reports no custom region. Only those four tiny corners
                    // are ambiguous, not the rest of the opaque surface.
                    if (kind == Cover && !IsZoomed(hwnd) &&
                            (GetWindowLongPtrW(hwnd,GWL_STYLE)&WS_CAPTION)==WS_CAPTION) {
                        DWM_WINDOW_CORNER_PREFERENCE pref{};
                        if (FAILED(DwmGetWindowAttribute(hwnd,DWMWA_WINDOW_CORNER_PREFERENCE,
                                &pref,sizeof(pref))) || pref!=DWMWCP_DONOTROUND) {
                            const auto corner=std::max(8,MulDiv(8,static_cast<int>(GetDpiForWindow(hwnd)),96));
                            for (LONG x:{frame.left,frame.right-corner})
                                for (LONG y:{frame.top,frame.bottom-corner}) {
                                    RECT square{x,y,x+corner,y+corner},edge{};
                                    if (IntersectRect(&edge,&clipped,&square))
                                        s.output->push_back({Uncertain,edge});
                                }
                        }
                    }
                }
                return TRUE;
            } catch (...) {
                s.failed=true;
                return FALSE;
            }
        };
        if (!EnumWindows(callback,reinterpret_cast<LPARAM>(&state)) || state.failed ||
                GetShellWindow()!=shell || owner(shell)!=shellPid) unavailable();
        if (!state.taskbar) unavailable();
        if (hideTray && !state.trayHere && !EqualRect(&bounds,&info.rcWork)) {
            // A crop wholly inside the work area need not intersect a tray.
            RECT safe{};
            if (!IntersectRect(&safe,&viewport,&info.rcWork) || !EqualRect(&safe,&viewport)) unavailable();
        }
        if (hideIcons) {
            if (!state.list) unavailable();
            icons(state.list,output);
        }
    }
};
}

API HRESULT dc_desktop_open(uintptr_t monitor, const RECT* full, const RECT* selected,
                            DesktopLayout** result) noexcept {
    return protect([&] {
        if (!monitor || !full || !selected || !result || IsRectEmpty(selected)) return E_INVALIDARG;
        auto instance = std::make_unique<DesktopLayout>();
        instance->monitor = reinterpret_cast<HMONITOR>(monitor);
        instance->bounds = *full;
        instance->viewport = *selected;
        *result = instance.release();
        return S_OK;
    });
}

API HRESULT dc_desktop_layout(DesktopLayout* p,int hideIcons,int hideTray,Area* areas,
                              int capacity,int* count) noexcept {
    return protect([&] {
        if (!p || (!hideIcons && !hideTray) || !areas || capacity<1 || !count) return E_INVALIDARG;
        *count = 0;
        std::vector<Area> geometry;
        p->scan(hideIcons!=0,hideTray!=0,geometry);
        if (geometry.size()>static_cast<size_t>(capacity)) return HRESULT_FROM_WIN32(ERROR_INSUFFICIENT_BUFFER);
        std::copy(geometry.begin(),geometry.end(),areas);
        *count = static_cast<int>(geometry.size());
        return S_OK;
    });
}

API void dc_desktop_close(DesktopLayout* p) noexcept { delete p; }
