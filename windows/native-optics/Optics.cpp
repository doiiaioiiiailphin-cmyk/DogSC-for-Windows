// D3D11 host for shader programs compiled by tools/native_optics.py.
// It receives a premultiplied BGRA frame and never owns a display or capture device.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d11.h>
#include <wrl/client.h>
#include <array>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <memory>
#include <new>

using Microsoft::WRL::ComPtr;
namespace {
struct EffectCode { const void *bytes; size_t count; };
#include "Compiled.h"
enum Program {
    Fullscreen, Identity, CRT, VHS, Fish, Film, Macro, Prism, Shutter, Composite, Filters, Depth, Count
};
static_assert(sizeof(programs)/sizeof(programs[0])==Count);
struct Failure { HRESULT hr; };
void check(HRESULT status) { if (FAILED(status)) throw Failure{status}; }
constexpr size_t parameterCount=36;
using Params=std::array<float,parameterCount+100>;
struct Surface {
    ComPtr<ID3D11Texture2D> tex;
    ComPtr<ID3D11ShaderResourceView> srv;
    ComPtr<ID3D11RenderTargetView> rtv;
    void create(ID3D11Device *device,UINT w,UINT h,DXGI_FORMAT format,UINT flags) {
        D3D11_TEXTURE2D_DESC d{};
        d.Width=w; d.Height=h;
        d.MipLevels=1; d.ArraySize=1; d.Format=format;
        d.SampleDesc.Count=1;
        d.Usage=flags ? D3D11_USAGE_DEFAULT:D3D11_USAGE_STAGING;
        d.BindFlags=flags;
        if (!flags) d.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
        check(device->CreateTexture2D(&d,nullptr,&tex));
        if (flags & D3D11_BIND_SHADER_RESOURCE)
            check(device->CreateShaderResourceView(tex.Get(),nullptr,&srv));
        if (flags & D3D11_BIND_RENDER_TARGET)
            check(device->CreateRenderTargetView(tex.Get(),nullptr,&rtv));
    }
};
struct Buffers {
    UINT w,h;
    Surface input,result,read;
    std::array<Surface,3> cache;
    Buffers(ID3D11Device *device,UINT width,UINT height):w(width),h(height) {
        input.create(device,w,h,DXGI_FORMAT_B8G8R8A8_UNORM_SRGB,D3D11_BIND_SHADER_RESOURCE);
        result.create(device,w,h,DXGI_FORMAT_B8G8R8A8_UNORM,D3D11_BIND_RENDER_TARGET);
        read.create(device,w,h,DXGI_FORMAT_B8G8R8A8_UNORM,0);
    }
    Surface &buffer(ID3D11Device *device,unsigned index) {
        auto &s=cache.at(index);
        if(!s.tex)s.create(device,w,h,DXGI_FORMAT_R16G16B16A16_FLOAT,
                           D3D11_BIND_RENDER_TARGET|D3D11_BIND_SHADER_RESOURCE);
        return s;
    }
};

class Renderer {
    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<ID3D11VertexShader> vertex;
    std::array<ComPtr<ID3D11PixelShader>,Count> pixels;
    std::array<ComPtr<ID3D11SamplerState>,2> samplers;
    ComPtr<ID3D11Buffer> constants;
    std::unique_ptr<Buffers> io;
    Params args{};
public:
    bool software;
    explicit Renderer(bool warp): software(warp) {
        D3D_FEATURE_LEVEL minimum=D3D_FEATURE_LEVEL_11_0;
        auto create=[&](D3D_DRIVER_TYPE driver) {
            device.Reset();context.Reset();
            return D3D11CreateDevice(nullptr,driver,nullptr,D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                &minimum,1,D3D11_SDK_VERSION,&device,nullptr,&context);
        };
        if(warp || FAILED(create(D3D_DRIVER_TYPE_HARDWARE))) {
            software=true;
            check(create(D3D_DRIVER_TYPE_WARP));
        }
        check(device->CreateVertexShader(programs[0].bytes,programs[0].count,nullptr,&vertex));
        for(int i=1;i<Count;++i)
            check(device->CreatePixelShader(programs[i].bytes,programs[i].count,nullptr,&pixels[i]));
        for(int i=0;i<2;++i) {
            D3D11_SAMPLER_DESC s{};
            s.AddressU=s.AddressV=s.AddressW=i ? D3D11_TEXTURE_ADDRESS_CLAMP : D3D11_TEXTURE_ADDRESS_BORDER;
            s.Filter=D3D11_FILTER_MIN_MAG_MIP_LINEAR;
            s.MaxAnisotropy=1; s.ComparisonFunc=D3D11_COMPARISON_NEVER;
            s.MaxLOD=D3D11_FLOAT32_MAX;
            check(device->CreateSamplerState(&s,&samplers[i]));
        }
        D3D11_BUFFER_DESC b{};
        b.ByteWidth=static_cast<UINT>(sizeof(Params));
        b.Usage=D3D11_USAGE_DEFAULT;
        b.BindFlags=D3D11_BIND_CONSTANT_BUFFER;
        check(device->CreateBuffer(&b,nullptr,&constants));
        context->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        context->VSSetShader(vertex.Get(),nullptr,0);
        context->PSSetConstantBuffers(0,1,constants.GetAddressOf());
        ID3D11SamplerState *states[]={samplers[0].Get(),samplers[1].Get()};
        context->PSSetSamplers(0,2,states);
    }
    void pass(unsigned shader,Surface &target,const Surface &input,const Surface *aux=nullptr,const Surface *third=nullptr) {
        context->UpdateSubresource(constants.Get(),0,nullptr,args.data(),0,0);
        ID3D11ShaderResourceView *refs[]={input.srv.Get(),aux?aux->srv.Get():nullptr,third?third->srv.Get():nullptr};
        context->OMSetRenderTargets(1,target.rtv.GetAddressOf(),nullptr);
        context->PSSetShaderResources(0,3,refs);
        context->PSSetShader(pixels[shader].Get(),nullptr,0);
        context->Draw(3,0);
        ID3D11ShaderResourceView *clear[3]={};
        context->PSSetShaderResources(0,3,clear);
        context->OMSetRenderTargets(0,nullptr,nullptr);
    }
    Surface &surface(unsigned n) { return io->buffer(device.Get(),n); }
    void filter(Surface &dst,const Surface &src,int mode,float x,float y,float radius) {
        args[28]=float(mode); args[29]=x; args[30]=y; args[31]=radius;
        pass(Filters,dst,src);
    }
    void depth() {
        const float radius=args[35];
        filter(surface(2),io->input,0,1,0,0.36f*radius);
        filter(surface(0),surface(2),0,0,1,0.36f*radius);
        filter(surface(2),io->input,0,1,0,radius);
        filter(surface(1),surface(2),0,0,1,radius);
        pass(Depth,io->result,io->input,&surface(0),&surface(1));
    }
    void lens(unsigned texture) {
        Surface *base=&io->input;
        if(texture && args[4]>0) {
            pass(Identity+texture,surface(0),*base);
            base=&surface(0);
        }
        Surface *current=base;
        unsigned next=1;
        if(args[26]>0) {
            pass(Shutter,surface(next),*current);
            current=&surface(next);
            next=3-next;
        }
        auto run=[&](int mode,float dx,float dy,float radius) {
            filter(surface(next),*current,mode,dx,dy,radius);
            current=&surface(next);
            next=3-next;
        };
        const float dx=args[28],dy=args[29],focus=args[30],zoom=args[31];
        float pan=std::hypot(dx,dy);
        if(pan>.35f)run(1,dx,dy,pan);
        if(focus>.15f) {
            run(0,1,0,focus);
            run(0,0,1,focus);
        }
        if(zoom>.15f) {
            const float pos=std::clamp(20.f*zoom-3.f,0.f,247.f);
            const int lo=int(pos),hi=std::min(247,lo+1);
            for(int i=0;i<100;++i) {
                const float tap=zoomTable[lo][i];
                args[parameterCount+i]=tap+(zoomTable[hi][i]-tap)*(pos-float(lo));
            }
            run(2,args[2],args[1]-args[3],zoom);
        }
        pass(Composite,io->result,*base,current);
    }
    void render(uint8_t *bytes,UINT width,UINT height,UINT row,unsigned texture,bool useDepth,const float *parameters) {
        if(!io || io->w!=width || io->h!=height) {
            io.reset();
            io=std::make_unique<Buffers>(device.Get(),width,height);
        }
        std::copy(parameters,parameters+parameterCount,args.begin());
        args[0]=float(width);args[1]=float(height);
        D3D11_VIEWPORT viewport{0,0,float(width),float(height),0,1};
        context->RSSetViewports(1,&viewport);
        context->UpdateSubresource(io->input.tex.Get(),0,nullptr,bytes,row,0);
        if(useDepth)depth();else lens(texture);
        context->CopyResource(io->read.tex.Get(),io->result.tex.Get());
        D3D11_MAPPED_SUBRESOURCE map{};
        check(context->Map(io->read.tex.Get(),0,D3D11_MAP_READ,0,&map));
        for(UINT y=0;y<height;++y) {
            std::memcpy(bytes+size_t(y)*row,static_cast<uint8_t*>(map.pData)+size_t(y)*map.RowPitch,width*4);
        }
        context->Unmap(io->read.tex.Get(),0);
        check(device->GetDeviceRemovedReason());
    }
};
std::mutex deviceLock;
std::unique_ptr<Renderer> active;
}
extern "C" __declspec(dllexport)
HRESULT dogsc_optics(uint8_t *pixels,UINT width,UINT height,UINT stride,UINT flags,
                    const float *parameters,UINT size) noexcept {
    if(!pixels || !width || !height || width>8192 || height>8192 ||
       stride<4*width || !parameters || size!=parameterCount || (flags&255)>6)return E_INVALIDARG;
    for(unsigned i=0;i<size;++i)if(!std::isfinite(parameters[i]))return E_INVALIDARG;
    const bool warp=(flags & 512)!=0;
    std::lock_guard<std::mutex> lock(deviceLock);
    try {
        for(int attempt=0;attempt<2;++attempt) {
            const bool cpu=warp || attempt!=0;
            try {
                if(!active || (cpu && !active->software))active=std::make_unique<Renderer>(cpu);
                active->render(pixels,width,height,stride,flags&255,(flags&256)!=0,parameters);
                return active->software? S_FALSE:S_OK;
            }catch(const Failure& ex) {
                active.reset();
                if(cpu)return ex.hr;
            }
        }
    }catch(const std::bad_alloc&) {return E_OUTOFMEMORY;}
    catch(...) {return E_FAIL;}
    return E_FAIL;
}
extern "C" __declspec(dllexport)
void dogsc_release_optics() noexcept {
    std::lock_guard<std::mutex> lock(deviceLock);
    active.reset();
}
