// An isolated test list and two hidden, unowned windows in this process.
// No visual surface is shown and no monitor/shell APIs enumerate the desktop.
#include "../capture/native/Common.h"
#include <UIAutomation.h>
#include <commctrl.h>
#include <dwmapi.h>
#include <wrl/client.h>
#include <thread>
#include <cstdio>
#include <roapi.h>
#include <cassert>
#include <chrono>
#ifdef NDEBUG
#error This fixture must be compiled with assertions enabled.
#endif

namespace fixture {
HWND host{}, view{}, list{}, tray{}, app{};
bool missing_list{}, missing_tray{}, unknown_frame{};
RECT bounds{0,0,800,600};
bool own(HWND w) {
    DWORD pid{};
    return w && GetWindowThreadProcessId(w,&pid) && pid==GetCurrentProcessId();
}
HWND shell() { return host; }
BOOL visible(HWND w) { assert(own(w)); return TRUE; }
BOOL monitor(HMONITOR h, MONITORINFO* info) {
    if (reinterpret_cast<uintptr_t>(h)!=99) return FALSE;
    info->rcMonitor=bounds; info->rcWork=RECT{0,0,800,560};
    return TRUE;
}
BOOL windows(WNDENUMPROC fn,LPARAM v) {
    for (auto w:{app,tray,host}) {
        if (w==tray && missing_tray) continue;
        if (!fn(w,v)) return FALSE;
    }
    return TRUE;
}
int classname(HWND w,wchar_t* buffer,int n) {
    assert(own(w));
    auto name=w==host ? L"Progman" : w==tray ? L"Shell_TrayWnd" : L"TestWindow";
    return lstrcpynW(buffer,name,n) ? lstrlenW(name) : 0;
}
HWND child(HWND w,HWND after,LPCWSTR name,LPCWSTR title) {
    assert(own(w) && !after && !title);
    if (w==host && !wcscmp(name,L"SHELLDLL_DefView")) return view;
    if (w==view && missing_list) return nullptr;
    return FindWindowExW(w,after,name,title);
}
HRESULT attribute(HWND w,DWORD key,void* dest, DWORD bytes) {
    assert(own(w));
    if (w==app && unknown_frame && key==DWMWA_EXTENDED_FRAME_BOUNDS) return E_FAIL;
    if (key==DWMWA_CLOAKED && bytes==sizeof(DWORD)) {
        *static_cast<DWORD*>(dest)=0; return S_OK;
    }
    if (key==DWMWA_EXTENDED_FRAME_BOUNDS && bytes==sizeof(RECT))
        return GetWindowRect(w,static_cast<RECT*>(dest)) ? S_OK : E_FAIL;
    return E_FAIL;
}
}

// Redirect only the physical desktop lookup and visibility policy. The
// actual list view, count, UI Automation provider, cache and clipping are real.
#define GetShellWindow fixture::shell
#define EnumWindows fixture::windows
#define GetMonitorInfoW fixture::monitor
#define GetClassNameW fixture::classname
#define IsWindowVisible fixture::visible
#define FindWindowExW fixture::child
#define DwmGetWindowAttribute fixture::attribute
#include "../capture/native/Desktop.cpp"
#undef DwmGetWindowAttribute
#undef FindWindowExW
#undef IsWindowVisible
#undef GetClassNameW
#undef GetMonitorInfoW
#undef EnumWindows
#undef GetShellWindow

int main() {
    using namespace fixture;
    assert(SUCCEEDED(RoInitialize(RO_INIT_SINGLETHREADED)));
    INITCOMMONCONTROLSEX controls{sizeof(controls),ICC_LISTVIEW_CLASSES};
    assert(InitCommonControlsEx(&controls));
    auto make=[](int x,int y,int w,int h,HWND parent=nullptr) {
        return CreateWindowExW(WS_EX_NOACTIVATE,L"STATIC",L"Fixture",
            parent?WS_CHILD:WS_POPUP,x,y,w,h,parent,nullptr,GetModuleHandleW(nullptr),nullptr);
    };
    host=make(0,0,800,600);
    view=make(0,0,800,600,host);
    tray=make(0,560,800,40);
    app=make(400,50,220,250);
    list=CreateWindowExW(WS_EX_NOACTIVATE,WC_LISTVIEWW,L"Sample",
        WS_CHILD|LVS_ICON|LVS_NOLABELWRAP,0,0,800,560,view,nullptr,GetModuleHandleW(nullptr),nullptr);
    assert(own(host)&&own(view)&&own(tray)&&own(app)&&own(list));
    for (int n=0;n<2;++n) {
        WCHAR title[]=L"Sample";
        LVITEMW entry{}; entry.mask=LVIF_TEXT; entry.pszText=title; entry.iItem=n;
        assert(SendMessageW(list,LVM_INSERTITEMW,0,reinterpret_cast<LPARAM>(&entry))==n);
        ListView_SetItemPosition(list,n,120+300*n,120);
    }
    for (HWND w:{host,view,tray,app,list}) assert(!IsWindowVisible(w));
    int failure=0;
    HANDLE done=CreateEventW(nullptr,TRUE,FALSE,nullptr);
    assert(done);
    std::thread worker([&] {
        assert(SUCCEEDED(RoInitialize(RO_INIT_MULTITHREADED)));
        DesktopLayout* layout=nullptr;
        auto status=dc_desktop_open(99,&bounds,&bounds,&layout);
        assert(SUCCEEDED(status) && layout);
        Area output[20]{}; int count=0;
        status=dc_desktop_layout(layout,0,1,output,20,&count);
        assert(SUCCEEDED(status) && count==2 && output[0].kind==Cover && output[1].kind==Tray);
        status=dc_desktop_layout(layout,1,1,output,20,&count);
        if (FAILED(status) || count!=4) {
            std::printf("geometry failed %08x, count %d\n",unsigned(status),count);failure=1;
        } else {
            assert(output[2].kind==Icon && output[3].kind==Icon);
            assert(output[2].rect.right < output[3].rect.left);
            RECT crop{0,0,300,300};
            layout->viewport=crop;
            status=dc_desktop_layout(layout,1,1,output,20,&count);
            assert(SUCCEEDED(status) && count==1 && output[0].kind==Icon);
            std::printf("Hidden list view: 2 items, crop isolates 1, tray and foreground in z order\n");
            layout->viewport=bounds;
            const auto start=std::chrono::steady_clock::now();
            for (int n=0;n<20;++n) {
                status=dc_desktop_layout(layout,1,1,output,20,&count);
                assert(SUCCEEDED(status) && count==4);
            }
            auto duration=std::chrono::duration<double,std::milli>(std::chrono::steady_clock::now()-start);
            std::printf("20 geometry queries: mean %.2f ms\n",duration.count()/20);
            unknown_frame=true;
            assert(SUCCEEDED(dc_desktop_layout(layout,1,1,output,20,&count)));
            assert(output[0].kind==Uncertain);
            unknown_frame=false;
            missing_list=true;
            assert(FAILED(dc_desktop_layout(layout,1,1,output,20,&count)) && !count);
            assert(SUCCEEDED(dc_desktop_layout(layout,0,1,output,20,&count)) && count==2);
            missing_list=false;
            missing_tray=true;
            assert(FAILED(dc_desktop_layout(layout,0,1,output,20,&count)) && !count);
            missing_tray=false;
            assert(FAILED(dc_desktop_layout(layout,1,1,output,3,&count)) && !count);
            layout->viewport=RECT{-1,0,100,60};
            assert(FAILED(dc_desktop_layout(layout,1,1,output,20,&count)) && !count);
            std::printf("Missing bounds, missing tray/list, undersized buffer and invalid crop rejected\n");
        }
        dc_desktop_close(layout);
        RoUninitialize();
        SetEvent(done);
    });
    for (;;) {
        DWORD wait=MsgWaitForMultipleObjects(1,&done,FALSE,8000,QS_ALLINPUT);
        if (wait==WAIT_OBJECT_0) break;
        if (wait!=WAIT_OBJECT_0+1) std::_Exit(2);
        MSG msg{};
        while (PeekMessageW(&msg,nullptr,0,0,PM_REMOVE)) DispatchMessageW(&msg);
    }
    worker.join();
    for (HWND w:{host,tray,app}) DestroyWindow(w);
    CloseHandle(done); RoUninitialize();
    return failure;
}
