#include "Common.h"
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <audioclientactivationparams.h>
#include <Functiondiscoverykeys_devpkey.h>
#include <ks.h>
#include <ksmedia.h>
#include <cstring>
#include <cfgmgr32.h>
#include <initguid.h>
#include <devpkey.h>

#pragma comment(lib, "cfgmgr32.lib")

namespace {
constexpr int64_t oneSecond = 10'000'000;
com_ptr<IMMDeviceEnumerator> enumerator() {
    com_ptr<IMMDeviceEnumerator> result;
    check_hresult(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr,
                                  CLSCTX_INPROC_SERVER, IID_PPV_ARGS(result.put())));
    return result;
}

std::wstring identifier(IMMDevice* device) {
    CoMem<wchar_t> id;
    check_hresult(device->GetId(&id.value));
    return id.value;
}

// Only use IDs assigned by Plug and Play. Friendly names, USB VID/PID
// prefixes and the current Windows default are not physical identities.
GUID node_container(const wchar_t* instance) {
    if (!instance || !*instance) return GUID_NULL;
    DEVINST node{};
    std::wstring writable(instance);
    if (CM_Locate_DevNodeW(&node, writable.data(), CM_LOCATE_DEVNODE_NORMAL)!=CR_SUCCESS)
        return GUID_NULL;
    DEVPROPTYPE type{};
    GUID container{};
    ULONG bytes = sizeof(container);
    if (CM_Get_DevNode_PropertyW(node, &DEVPKEY_Device_ContainerId, &type,
            reinterpret_cast<PBYTE>(&container), &bytes, 0)!=CR_SUCCESS ||
        type!=DEVPROP_TYPE_GUID || bytes!=sizeof(container)) return GUID_NULL;
    return container;
}

GUID video_container(const wchar_t* symbolicLink) {
    if (!symbolicLink || !*symbolicLink) return GUID_NULL;
    auto lookup = [](const wchar_t* link) -> GUID {
        DEVPROPTYPE type{};
        wchar_t instance[MAX_DEVICE_ID_LEN]{};
        ULONG bytes=sizeof(instance);
        if (CM_Get_Device_Interface_PropertyW(link,&DEVPKEY_Device_InstanceId,&type,
                reinterpret_cast<PBYTE>(instance),&bytes,0)!=CR_SUCCESS ||
            type!=DEVPROP_TYPE_STRING || !bytes || bytes>sizeof(instance) ||
            instance[MAX_DEVICE_ID_LEN-1]) return GUID_NULL;
        return node_container(instance);
    };
    GUID result = lookup(symbolicLink);
    if (result==GUID_NULL) {
        // Media Foundation can append the reference name to the KS link.
        std::wstring link(symbolicLink);
        if (link.size()>7 && !_wcsicmp(link.c_str()+link.size()-7,L"\\global")) {
            link.resize(link.size()-7);
            result=lookup(link.c_str());
        }
    }
    return result;
}

GUID input_container(IPropertyStore* props) {
    if (!props) return GUID_NULL;
    struct Property {
        PROPVARIANT value{};
        ~Property(){ PropVariantClear(&value); }
    } group,instance;
    if (SUCCEEDED(props->GetValue(PKEY_Device_ContainerId,&group.value))) {
        if (group.value.vt==VT_CLSID && group.value.puuid) return *group.value.puuid;
        GUID guid{};
        if (group.value.vt==VT_LPWSTR && group.value.pwszVal && *group.value.pwszVal==L'{' &&
            SUCCEEDED(CLSIDFromString(group.value.pwszVal,&guid))) return guid;
    }
    if (SUCCEEDED(props->GetValue(PKEY_Device_InstanceId,&instance.value)) &&
        instance.value.vt==VT_LPWSTR) return node_container(instance.value.pwszVal);
    return GUID_NULL;
}

struct AudioPacket {
    const float* data;
    int32_t count, channels, rate;
    int64_t ticks;
    int32_t discontinuity;
};

struct ProcessActivation : winrt::implements<ProcessActivation, IActivateAudioInterfaceCompletionHandler> {
    winrt::handle finished{CreateEventW(nullptr,TRUE,FALSE,nullptr)};
    com_ptr<IAudioClient> client;
    HRESULT status=E_PENDING;
    HRESULT __stdcall ActivateCompleted(IActivateAudioInterfaceAsyncOperation* async) noexcept override {
        HRESULT activated=E_FAIL;
        com_ptr<IUnknown> result;
        status=async->GetActivateResult(&activated,result.put());
        if (SUCCEEDED(status)) status=activated;
        if (SUCCEEDED(status) && result) status=result->QueryInterface(IID_PPV_ARGS(client.put()));
        if (!client && SUCCEEDED(status)) status=E_NOINTERFACE;
        SetEvent(finished.get());
        return S_OK;
    }
};

com_ptr<IAudioClient> process_loopback(DWORD pid) {
    // Process loopback is intentionally fail-closed. Never fall back to all
    // system audio when the user asked to record only one application.
    auto callback=winrt::make_self<ProcessActivation>();
    if (!callback->finished) winrt::throw_last_error();
    AUDIOCLIENT_ACTIVATION_PARAMS params{};
    params.ActivationType=AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK;
    params.ProcessLoopbackParams.TargetProcessId=pid;
    params.ProcessLoopbackParams.ProcessLoopbackMode=PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE;
    PROPVARIANT options{};
    options.vt=VT_BLOB;
    options.blob.cbSize=sizeof(params);
    options.blob.pBlobData=reinterpret_cast<BYTE*>(&params);
    com_ptr<IActivateAudioInterfaceAsyncOperation> operation;
    check_hresult(ActivateAudioInterfaceAsync(VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK,
                      __uuidof(IAudioClient),&options,callback.get(),operation.put()));
    if (WaitForSingleObject(callback->finished.get(),5000)!=WAIT_OBJECT_0)
        throw hresult_error(HRESULT_FROM_WIN32(ERROR_TIMEOUT),L"打开窗口应用声音超时。");
    check_hresult(callback->status);
    return callback->client;
}

struct Audio {
    com_ptr<IAudioClient> client;
    com_ptr<IAudioCaptureClient> capture;
    CoMem<WAVEFORMATEX> mix;
    std::vector<float> buffer;
    bool floating{}, started{};
    int outputChannels{};
    int64_t lastTicks{};

    ~Audio() { if (client && started) client->Stop(); }

    void open_endpoint(bool loopback, const wchar_t* id) {
        auto devices = enumerator();
        com_ptr<IMMDevice> device;
        if (id && *id) check_hresult(devices->GetDevice(id, device.put()));
        else check_hresult(devices->GetDefaultAudioEndpoint(loopback ? eRender : eCapture,
                                                             eConsole, device.put()));
        auto endpoint = device.as<IMMEndpoint>();
        EDataFlow flow{};
        check_hresult(endpoint->GetDataFlow(&flow));
        if (flow != (loopback ? eRender : eCapture)) throw hresult_error(E_INVALIDARG);
        check_hresult(device->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, client.put_void()));
        check_hresult(client->GetMixFormat(&mix.value));
    }

    void open(bool loopback, const wchar_t* id, DWORD pid) {
        if (loopback && pid) {
            client=process_loopback(pid);
            mix.value=static_cast<WAVEFORMATEX*>(CoTaskMemAlloc(sizeof(WAVEFORMATEX)));
            if (!mix.value) throw std::bad_alloc();
            *mix.value=WAVEFORMATEX{WAVE_FORMAT_PCM,2,48000,192000,4,16,0};
        } else open_endpoint(loopback,id);
        auto f = mix.value;
        auto tag = f->wFormatTag;
        if (tag == WAVE_FORMAT_EXTENSIBLE && f->cbSize >= sizeof(WAVEFORMATEXTENSIBLE)-sizeof(WAVEFORMATEX)) {
            const auto subtype = reinterpret_cast<WAVEFORMATEXTENSIBLE*>(f)->SubFormat;
            if (subtype == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT) tag = WAVE_FORMAT_IEEE_FLOAT;
            if (subtype == KSDATAFORMAT_SUBTYPE_PCM) tag = WAVE_FORMAT_PCM;
        }
        floating = tag == WAVE_FORMAT_IEEE_FLOAT && f->wBitsPerSample == 32;
        if (!floating && !(tag == WAVE_FORMAT_PCM &&
                (f->wBitsPerSample == 16 || f->wBitsPerSample == 24 || f->wBitsPerSample == 32)))
            throw hresult_error(AUDCLNT_E_UNSUPPORTED_FORMAT, L"不支持当前音频设备的采样格式。");
        if (f->nChannels == 0 || !f->nSamplesPerSec ||
            f->nBlockAlign < f->nChannels * (f->wBitsPerSample/8))
            throw hresult_error(AUDCLNT_E_UNSUPPORTED_FORMAT);
        outputChannels = std::min<int>(f->nChannels, 2);
        DWORD flags = loopback ? AUDCLNT_STREAMFLAGS_LOOPBACK : 0;
        check_hresult(client->Initialize(AUDCLNT_SHAREMODE_SHARED,flags,oneSecond/5,0,f,nullptr));
        check_hresult(client->GetService(IID_PPV_ARGS(capture.put())));
        check_hresult(client->Start());
        started = true;
    }

    float sample(BYTE const* p) const noexcept {
        if (floating) {
            float v=0;
            std::memcpy(&v,p,4);
            return std::isfinite(v) ? v : 0.f;
        }
        if (mix.value->wBitsPerSample==16) {
            int16_t v;
            std::memcpy(&v,p,2);
            return v/32768.f;
        }
        int32_t v=0;
        if (mix.value->wBitsPerSample==24)
            std::memcpy(reinterpret_cast<BYTE*>(&v)+1,p,3);
        else std::memcpy(&v,p,4);
        return v/2147483648.f;
    }

    HRESULT read(AudioPacket& out) {
        UINT32 frames{};
        check_hresult(capture->GetNextPacketSize(&frames));
        if (!frames) return S_FALSE;
        BYTE* p{};
        DWORD flags{};
        UINT64 position{}, clock{};
        const HRESULT hr=capture->GetBuffer(&p,&frames,&flags,&position,&clock);
        if (hr == AUDCLNT_S_BUFFER_EMPTY) return S_FALSE;
        check_hresult(hr);
        struct Release {
            IAudioCaptureClient* client;
            UINT32 count;
            ~Release() { client->ReleaseBuffer(count); }
        } release{capture.get(),frames};
        auto f=mix.value;
        int64_t time=static_cast<int64_t>(clock);
        if (!clock || (flags & AUDCLNT_BUFFERFLAGS_TIMESTAMP_ERROR))
            time=lastTicks ? lastTicks : qpc_ticks() - frames*oneSecond/f->nSamplesPerSec;
        lastTicks=time + frames*oneSecond/f->nSamplesPerSec;
        const int stride=f->wBitsPerSample/8;
        buffer.assign(size_t(frames)*outputChannels,0.f);
        if (!(flags & AUDCLNT_BUFFERFLAGS_SILENT) && p) {
            if (floating && f->nChannels<=2 && f->nBlockAlign==f->nChannels*4) {
                std::memcpy(buffer.data(),p,buffer.size()*4);
            } else {
                for (UINT32 i=0;i<frames;i++,p+=f->nBlockAlign) {
                    auto v=buffer.data()+size_t(i)*outputChannels;
                    v[0]=sample(p);
                    if (outputChannels==2) v[1]=sample(p+stride);
                    // Standard surround order: L,R,C,LFE,back L/R,side L/R.
                    if (f->nChannels>2) {
                        const float c=0.70710678f*sample(p+stride*2);
                        v[0]+=c; v[1]+=c;
                        for (int ch=4;ch<f->nChannels;ch++) v[ch%2]+=0.5f*sample(p+stride*ch);
                    }
                }
            }
        }
        out={buffer.data(), int(frames), outputChannels, int(f->nSamplesPerSec), time,
             !!(flags & AUDCLNT_BUFFERFLAGS_DATA_DISCONTINUITY)};
        return S_OK;
    }
};
}

static HRESULT inputs(DeviceCallback callback, bool containers) noexcept {
    return protect([&]()->HRESULT {
        auto devices = enumerator();
        com_ptr<IMMDeviceCollection> all;
        check_hresult(devices->EnumAudioEndpoints(eCapture,DEVICE_STATE_ACTIVE,all.put()));
        com_ptr<IMMDevice> primary;
        std::wstring main;
        if (SUCCEEDED(devices->GetDefaultAudioEndpoint(eCapture,eConsole,primary.put())))
            main=identifier(primary.get());
        UINT count{};
        check_hresult(all->GetCount(&count));
        for (UINT i=0;i<count;++i) {
            com_ptr<IMMDevice> device;
            if (FAILED(all->Item(i,device.put()))) continue;
            auto id=identifier(device.get());
            com_ptr<IPropertyStore> props;
            HRESULT access=device->OpenPropertyStore(STGM_READ,props.put());
            if (containers) {
                wchar_t text[40]{};
                auto group=input_container(props.get());
                if (StringFromGUID2(group,text,40)>0) callback(id.c_str(),text,id==main);
                continue;
            }
            if (FAILED(access)) continue;
            PROPVARIANT value{};
            if (SUCCEEDED(props->GetValue(PKEY_Device_FriendlyName,&value)) &&
                value.vt==VT_LPWSTR && value.pwszVal)
                callback(id.c_str(),value.pwszVal,id==main);
            PropVariantClear(&value);
        }
        return S_OK;
    });
}
API HRESULT dc_microphones(DeviceCallback callback) noexcept {
    return inputs(callback,false);
}
API HRESULT dc_device_audio(const wchar_t* video, wchar_t* guid, int count,
                            DeviceCallback callback) noexcept {
    return protect([&]()->HRESULT {
        if (!guid || count<39 || !callback) return E_INVALIDARG;
        auto container=video_container(video);
        if (StringFromGUID2(container,guid,count)<=0) return E_FAIL;
        // Do not enumerate endpoint metadata when the selected camera has
        // no resolvable physical container. Never activate a device here.
        return container==GUID_NULL ? S_OK : inputs(callback,true);
    });
}
API HRESULT dc_audio_open(int loopback, const wchar_t* id, DWORD pid, Audio** out, int* rate, int* channels) noexcept {
    return protect([&]()->HRESULT {
        auto audio=std::make_unique<Audio>();
        audio->open(loopback!=0,id,pid);
        *rate=audio->mix.value->nSamplesPerSec;
        *channels=audio->outputChannels;
        *out=audio.release();
        return S_OK;
    });
}
API HRESULT dc_audio_read(Audio* p, AudioPacket* packet) noexcept {
    return protect([&]() { return p->read(*packet); });
}
API void dc_audio_close(Audio* p) noexcept { delete p; }
