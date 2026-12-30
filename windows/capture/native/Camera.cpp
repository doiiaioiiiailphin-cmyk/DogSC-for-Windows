#include "Common.h"
#include <mferror.h>
#include <cstring>
#include <limits>

namespace {
struct CameraList {
    IMFActivate** items{};
    UINT32 size{};
    CameraList() {
        com_ptr<IMFAttributes> attr;
        check_hresult(MFCreateAttributes(attr.put(),1));
        check_hresult(attr->SetGUID(MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE,
                                    MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_GUID));
        check_hresult(MFEnumDeviceSources(attr.get(), &items, &size));
    }
    ~CameraList() {
        for (UINT32 i=0;i<size;i++) items[i]->Release();
        CoTaskMemFree(items);
    }
    std::wstring value(UINT32 i, GUID const& key) const {
        CoMem<WCHAR> mem;
        UINT32 len{};
        check_hresult(items[i]->GetAllocatedString(key,&mem.value,&len));
        return std::wstring(mem.value,len);
    }
    std::wstring id(UINT32 i) const {
        return value(i,MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_SYMBOLIC_LINK);
    }
};

// A single asynchronous read may be outstanding. A disconnected camera must
// never leave an editor thread stuck in a blocking ReadSample call.
struct SampleCallback : winrt::implements<SampleCallback, IMFSourceReaderCallback> {
    std::mutex guard;
    com_ptr<IMFSample> pending;
    bool ready{};
    HRESULT result{S_OK};
    LONGLONG ticks{};
    HRESULT __stdcall OnReadSample(HRESULT status, DWORD, DWORD flags, LONGLONG, IMFSample* sample) noexcept override {
        const auto time=qpc_ticks();
        std::lock_guard lock(guard);
        result=status;
        if (SUCCEEDED(result) && (flags&(MF_SOURCE_READERF_ENDOFSTREAM|MF_SOURCE_READERF_ERROR)))
            result=MF_E_END_OF_STREAM;
        if (SUCCEEDED(result) && (flags&MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED))
            result=MF_E_TRANSFORM_STREAM_CHANGE;
        if (sample) pending.copy_from(sample);
        ticks=time;
        ready=true;
        return S_OK;
    }
    HRESULT __stdcall OnFlush(DWORD) noexcept override { return S_OK; }
    HRESULT __stdcall OnEvent(DWORD, IMFMediaEvent*) noexcept override { return S_OK; }
};

struct Camera {
    MfScope mf;
    com_ptr<IMFActivate> activation;
    com_ptr<IMFMediaSource> source;
    com_ptr<IMFSourceReader> reader;
    com_ptr<SampleCallback> callback;
    UINT32 width{},height{};
    LONGLONG sampleDuration{};
    std::vector<uint8_t> data;
    // Snapshot the already-open source reader's format table. Expose only
    // dimensions, without opening a camera or returning a COM object to UI.
    std::vector<std::pair<int,int>> dimensions;
    bool nv12{};
    LONG pitch{};
    static constexpr DWORD stream=static_cast<DWORD>(MF_SOURCE_READER_FIRST_VIDEO_STREAM);

    ~Camera() {
        if (reader) reader->Flush(stream);
        reader=nullptr;
        if (source) source->Shutdown();
        if (activation) activation->ShutdownObject();
    }

    void request() {
        check_hresult(reader->ReadSample(stream,0,nullptr,nullptr,nullptr,nullptr));
    }

    void open(const wchar_t* id, UINT32 requestedW, UINT32 requestedH, UINT32 fps, bool preferExact) {
        CameraList list;
        for (UINT32 i=0;i<list.size;i++) {
            if (!id || !*id || list.id(i)==id) {
                activation.copy_from(list.items[i]);
                break;
            }
        }
        if (!activation) throw hresult_error(HRESULT_FROM_WIN32(ERROR_NOT_FOUND),L"未找到指定摄像头或采集卡。");
        check_hresult(activation->ActivateObject(IID_PPV_ARGS(source.put())));
        callback=winrt::make_self<SampleCallback>();
        com_ptr<IMFAttributes> attr;
        check_hresult(MFCreateAttributes(attr.put(),4));
        check_hresult(attr->SetUnknown(MF_SOURCE_READER_ASYNC_CALLBACK,callback.get()));
        check_hresult(attr->SetUINT32(MF_SOURCE_READER_ENABLE_ADVANCED_VIDEO_PROCESSING,TRUE));
        check_hresult(attr->SetUINT32(MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS,TRUE));
        check_hresult(attr->SetUINT32(MF_LOW_LATENCY,TRUE));
        check_hresult(MFCreateSourceReaderFromMediaSource(source.get(),attr.get(),reader.put()));
        check_hresult(reader->SetStreamSelection(static_cast<DWORD>(MF_SOURCE_READER_ALL_STREAMS),FALSE));
        check_hresult(reader->SetStreamSelection(stream,TRUE));
        // Select a real device format before negotiating decoded pixels. Prefer
        // the requested resolution and cadence over a camera's arbitrary default.
        std::vector<std::pair<std::pair<bool,double>,com_ptr<IMFMediaType>>> formats;
        for (DWORD i=0;i<8192;++i) {
            com_ptr<IMFMediaType> native;
            if (FAILED(reader->GetNativeMediaType(stream,i,native.put()))) break;
            UINT32 w{},h{},num{},den{};
            if (FAILED(MFGetAttributeSize(native.get(),MF_MT_FRAME_SIZE,&w,&h)) || w<2 || h<2 ||
                w>8192 || h>8192 || (w&1) || (h&1)) continue;
            MFGetAttributeRatio(native.get(),MF_MT_FRAME_RATE,&num,&den);
            if (num && den) dimensions.emplace_back(int(w),int(h));
            double rate=den ? double(num)/den : 30.;
            // CameraCaptureResolution.qualitySize shares one option across
            // orientations. Keep the delivered dimensions in their true order.
            const bool portrait=(w<h)!=(requestedW<requestedH);
            const double goalW=portrait ? requestedH : requestedW;
            const double goalH=portrait ? requestedW : requestedH;
            double score=std::abs(std::log(double(w)/goalW)) + std::abs(std::log(double(h)/goalH))
                         + std::abs(double(w)/h-goalW/goalH)
                         + std::abs(rate-fps)/fps*0.25 + (rate<24 ? 0.8 : 0.);
            GUID subtype{};
            if (SUCCEEDED(native->GetGUID(MF_MT_SUBTYPE,&subtype)) && subtype==MFVideoFormat_NV12)
                score-=0.01;
            const bool fallback=preferExact && (goalW!=w || goalH!=h);
            formats.emplace_back(std::make_pair(fallback,score),std::move(native));
        }
        std::stable_sort(formats.begin(),formats.end(),[](auto const& a, auto const& b) {
            return a.first < b.first;
        });
        bool matched=false;
        for (auto& entry:formats) {
            if (FAILED(reader->SetCurrentMediaType(stream,nullptr,entry.second.get()))) continue;
            for (auto const& subtype:{MFVideoFormat_NV12,MFVideoFormat_RGB32}) {
                com_ptr<IMFMediaType> decoded;
                check_hresult(MFCreateMediaType(decoded.put()));
                check_hresult(decoded->SetGUID(MF_MT_MAJOR_TYPE,MFMediaType_Video));
                check_hresult(decoded->SetGUID(MF_MT_SUBTYPE,subtype));
                if (FAILED(reader->SetCurrentMediaType(stream,nullptr,decoded.get()))) continue;
                nv12=subtype==MFVideoFormat_NV12;
                matched=true;
                break;
            }
            if (matched) break;
        }
        if (!matched) throw hresult_error(MF_E_INVALIDMEDIATYPE,L"摄像头没有可解码的视频格式。");
        com_ptr<IMFMediaType> current;
        check_hresult(reader->GetCurrentMediaType(stream,current.put()));
        check_hresult(MFGetAttributeSize(current.get(),MF_MT_FRAME_SIZE,&width,&height));
        if (!width || !height || width>8192 || height>8192) throw hresult_error(E_INVALIDARG);
        UINT32 rawPitch{};
        pitch=SUCCEEDED(current->GetUINT32(MF_MT_DEFAULT_STRIDE,&rawPitch))
                 ? LONG(rawPitch) : (nv12 ? LONG(width) : -LONG(width*4));
        data.resize(size_t(width)*height*(nv12?3:8)/2);
        request();
    }

    HRESULT read(VideoPacket& out) {
        com_ptr<IMFSample> sample;
        int64_t ticks{};
        {
            std::lock_guard lock(callback->guard);
            if (!callback->ready) return S_FALSE;
            check_hresult(callback->result);
            callback->ready=false;
            sample=std::move(callback->pending);
            ticks=callback->ticks;
        }
        request();
        if (!sample) return S_FALSE;
        if (FAILED(sample->GetSampleDuration(&sampleDuration))) sampleDuration=0;
        com_ptr<IMFMediaBuffer> buffer;
        check_hresult(sample->ConvertToContiguousBuffer(buffer.put()));
        const UINT32 bytes=nv12?width:width*4;
        if (auto flat=buffer.try_as<IMF2DBuffer>()) {
            DWORD length{};
            check_hresult(flat->GetContiguousLength(&length));
            if (length==data.size() && nv12) {
                check_hresult(flat->ContiguousCopyTo(data.data(),DWORD(data.size())));
            } else if (!nv12) {
                BYTE* p{};
                LONG step{};
                check_hresult(flat->Lock2D(&p,&step));
                for (UINT32 y=0;y<height;y++)
                    std::memcpy(data.data()+size_t(y)*bytes,p+ptrdiff_t(y)*step,bytes);
                flat->Unlock2D();
            } else throw hresult_error(MF_E_BUFFERTOOSMALL);
        } else {
            BYTE* p{};
            DWORD length{};
            check_hresult(buffer->Lock(&p,nullptr,&length));
            const auto rows=nv12 ? height*3/2 : height;
            size_t step=size_t(std::abs(int64_t(pitch)));
            if (step<bytes || step*rows>length) step=bytes;
            bool valid=step*rows<=length;
            if (valid) for (UINT32 y=0;y<rows;y++) {
                auto srcY=(!nv12 && pitch<0)?rows-1-y:y;
                std::memcpy(data.data()+size_t(y)*bytes,p+srcY*step,bytes);
            }
            buffer->Unlock();
            if (!valid) throw hresult_error(MF_E_BUFFERTOOSMALL);
        }
        out={data.data(),int(width),int(height),int(bytes),int(nv12),ticks};
        return S_OK;
    }
};
}

API HRESULT dc_cameras(DeviceCallback callback) noexcept {
    return protect([&]()->HRESULT {
        MfScope mf;
        CameraList list;
        for (UINT32 i=0;i<list.size;i++)
            callback(list.id(i).c_str(),list.value(i,MF_DEVSOURCE_ATTRIBUTE_FRIENDLY_NAME).c_str(),i==0);
        return S_OK;
    });
}
static HRESULT openCamera(const wchar_t* id, int w, int h, int fps, Camera** out, bool preferExact) noexcept {
    return protect([&]()->HRESULT {
        if (!out || w<2 || h<2 || fps<1) return E_INVALIDARG;
        auto camera=std::make_unique<Camera>();
        camera->open(id,w,h,fps,preferExact);
        *out=camera.release();
        return S_OK;
    });
}
API HRESULT dc_camera_open(const wchar_t* id, int w, int h, int fps, Camera** out) noexcept {
    return openCamera(id,w,h,fps,out,false);
}
API HRESULT dc_camera_open_preferred(const wchar_t* id, int w, int h, int fps, Camera** out) noexcept {
    return openCamera(id,w,h,fps,out,true);
}
API int64_t dc_camera_duration(const Camera* camera) noexcept {
    return camera ? camera->sampleDuration : 0;
}
API HRESULT dc_camera_read(Camera* p, VideoPacket* packet) noexcept {
    return protect([&]() { return p->read(*packet); });
}
API HRESULT dc_camera_sizes(const Camera* camera, int* pairs, int capacity, int* count) noexcept {
    if (!camera || !count || capacity<0) return E_INVALIDARG;
    *count=static_cast<int>(camera->dimensions.size());
    if (!pairs && capacity==0) return S_OK;
    if (!pairs || capacity<*count) return E_INVALIDARG;
    for (int i=0;i<*count;++i) {
        const auto& [w,h]=camera->dimensions[i];
        pairs[i*2]=w;
        pairs[i*2+1]=h;
    }
    return S_OK;
}
API void dc_camera_close(Camera* p) noexcept { delete p; }
