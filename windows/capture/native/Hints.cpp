// Optional edit-activity indicator for the recording timeline. This component
// listens only for UIA's payload-free TextChanged notification. It never asks
// for a value, name, selected text, key code, or clipboard contents.
#include "Common.h"
#include <UIAutomation.h>
#include <wrl/implements.h>
#include <wrl/client.h>
#pragma comment(lib,"oleaut32.lib")

namespace {
using Microsoft::WRL::ComPtr;
using Microsoft::WRL::RuntimeClass;
using Microsoft::WRL::RuntimeClassFlags;
using Microsoft::WRL::ClassicCom;

struct Scope final {
    HWND target{};
    RECT rect{};

    bool accepts(HWND window, IUIAutomationElement* element) const noexcept {
        if (!window || !element || window != GetForegroundWindow() ||
            !IsWindowVisible(window) || IsIconic(window)) return false;
        DWORD owner{};
        if (!GetWindowThreadProcessId(window, &owner)) return false;
        if (target && (target != window || !IsWindow(target))) return false;
        if (!target && owner == GetCurrentProcessId()) return false;

        int process{};
        CONTROLTYPEID type{};
        BOOL focused{}, enabled{}, offscreen{TRUE}, password{TRUE};
        if (FAILED(element->get_CurrentProcessId(&process)) || DWORD(process) != owner ||
            FAILED(element->get_CurrentControlType(&type)) ||
            (type != UIA_EditControlTypeId && type != UIA_DocumentControlTypeId) ||
            FAILED(element->get_CurrentHasKeyboardFocus(&focused)) || !focused ||
            FAILED(element->get_CurrentIsEnabled(&enabled)) || !enabled ||
            FAILED(element->get_CurrentIsOffscreen(&offscreen)) || offscreen ||
            FAILED(element->get_CurrentIsPassword(&password)) || password) return false;
        // Do not trust the UIA default false when the provider omits the property.
        VARIANT privateInput{};
        auto hr = element->GetCurrentPropertyValueEx(UIA_IsPasswordPropertyId, TRUE, &privateInput);
        bool allowed = SUCCEEDED(hr) && privateInput.vt == VT_BOOL && privateInput.boolVal == VARIANT_FALSE;
        VariantClear(&privateInput);
        if (!allowed) return false;
        // Query only the provider's read-only flag, never its value. Some text
        // providers omit ValuePattern, in which case the native Edit style below
        // still excludes protected fields.
        VARIANT readOnly{};
        hr = element->GetCurrentPropertyValueEx(UIA_ValueIsReadOnlyPropertyId, TRUE, &readOnly);
        const bool blocked = FAILED(hr) || (readOnly.vt == VT_BOOL && readOnly.boolVal != VARIANT_FALSE);
        VariantClear(&readOnly);
        if (blocked) return false;
        GUITHREADINFO thread{sizeof(GUITHREADINFO)};
        if (!GetGUIThreadInfo(GetWindowThreadProcessId(window, nullptr), &thread)) return false;
        if (thread.hwndFocus && GetAncestor(thread.hwndFocus, GA_ROOT) != window) return false;
        if (thread.hwndFocus) {
            wchar_t cls[32]{};
            if (GetClassNameW(thread.hwndFocus, cls, 32) &&
                (!_wcsicmp(cls,L"Edit") || !_wcsnicmp(cls,L"RichEdit",8)) &&
                (GetWindowLongPtrW(thread.hwndFocus,GWL_STYLE) & (ES_PASSWORD | ES_READONLY))) return false;
        }
        if (!target) {
            RECT box{};
            if (FAILED(element->get_CurrentBoundingRectangle(&box)) || IsRectEmpty(&box)) return false;
            POINT center{box.left+(box.right-box.left)/2,box.top+(box.bottom-box.top)/2};
            if (!PtInRect(&rect,center)) return false;
        }
        return window == GetForegroundWindow();
    }
};

// Each subscription owns its counter. A delayed provider callback after
// unsubscribe cannot add a marker to a subsequent field or recording.
struct Indicator final : RuntimeClass<RuntimeClassFlags<ClassicCom>,IUIAutomationEventHandler> {
    Scope scope{};
    HWND window{};
    std::atomic<bool> enabled{false};
    std::atomic<bool> changed{false};

    HRESULT STDMETHODCALLTYPE HandleAutomationEvent(IUIAutomationElement* sender,EVENTID id) noexcept override {
        if (id == UIA_Text_TextChangedEventId && enabled.load() &&
            scope.accepts(window,sender) && enabled.load()) changed.store(true);
        return S_OK;
    }
};

struct Watch final {
    Scope scope{};
    ComPtr<IUIAutomation> automation;
    ComPtr<IUIAutomationElement> current;
    ComPtr<Indicator> callback;

    ~Watch() { detach(); }

    void detach() noexcept {
        if (callback) {
            callback->enabled=false;
            automation->RemoveAutomationEventHandler(UIA_Text_TextChangedEventId,current.Get(),callback.Get());
            callback.Reset();
        }
        current.Reset();
    }

    bool update(bool active) {
        HWND window=GetForegroundWindow();
        if (!active || !window || (scope.target && scope.target!=window)) {
            detach();
            return false;
        }
        ComPtr<IUIAutomationElement> focus;
        if (FAILED(automation->GetFocusedElement(&focus)) || !scope.accepts(window,focus.Get())) {
            detach();
            return false;
        }
        BOOL same{};
        if (callback && window==callback->window &&
            SUCCEEDED(automation->CompareElements(focus.Get(),current.Get(),&same)) && same)
            return callback->changed.exchange(false);

        detach();
        auto next=Microsoft::WRL::Make<Indicator>();
        if (!next) return false;
        next->scope=scope;
        next->window=window;
        if (SUCCEEDED(automation->AddAutomationEventHandler(UIA_Text_TextChangedEventId,
            focus.Get(), TreeScope_Element, nullptr, next.Get()))) {
            current=focus;
            callback=next;
            callback->enabled=true;
        }
        return false;
    }
};
}

API void* __stdcall dc_hint_open(HWND window,const RECT* rectangle) noexcept {
    try {
        if (!window && (!rectangle || IsRectEmpty(rectangle))) return nullptr;
        auto watcher=std::make_unique<Watch>();
        watcher->scope.target=window;
        if (rectangle) watcher->scope.rect=*rectangle;
        if (FAILED(CoCreateInstance(__uuidof(CUIAutomation8),nullptr,CLSCTX_INPROC_SERVER,
                                    IID_PPV_ARGS(watcher->automation.GetAddressOf())))) return nullptr;
        ComPtr<IUIAutomation2> bounded;
        if (SUCCEEDED(watcher->automation.As(&bounded))) {
            bounded->put_ConnectionTimeout(220);
            bounded->put_TransactionTimeout(180);
        }
        return watcher.release();
    } catch (...) {
        return nullptr;
    }
}

API int __stdcall dc_hint_poll(void* watch,int active) noexcept {
    if (!watch) return 0;
    try { return static_cast<Watch*>(watch)->update(active!=0) ? 1:0; }
    catch (...) { return 0; }
}

API void __stdcall dc_hint_close(void* watch) noexcept {
    delete static_cast<Watch*>(watch);
}
