// CPU raster adapter for the original SharedFrameChromeRenderer operation DAG.
// Core Image coordinates are bottom-up. The target is premultiplied BGRA.
// No global render state or shared mutable buffers.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <vector>
#include <limits>
#include <atomic>
#include <memory>
#include <emmintrin.h>
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

namespace {
using std::max;
using std::min;
using std::pow;
using std::sqrt;
using std::abs;

template<class F> void rowsInParallel(int width,int height,F row) {
    // Use the Windows pool. The caller always processes rows itself too.
    struct Work {
        F &render;
        int h;
        std::atomic<int> next{0};
        void run() {
            for(int y=next.fetch_add(16);y<h;y=next.fetch_add(16))
                for(int j=y;j<min(y+16,h);++j)render(j);
        }
        static void CALLBACK apply(PTP_CALLBACK_INSTANCE,void *p,PTP_WORK) {
            static_cast<Work*>(p)->run();
        }
    } context{row,height};
    const int jobs=min(6,min(int(GetActiveProcessorCount(ALL_PROCESSOR_GROUPS))/2,width*height/70000));
    PTP_WORK worker=jobs>1 ? CreateThreadpoolWork(Work::apply,&context,nullptr):nullptr;
    if(worker)for(int k=1;k<jobs;k++)SubmitThreadpoolWork(worker);
    context.run();
    if(worker){
        WaitForThreadpoolWorkCallbacks(worker,TRUE);
        CloseThreadpoolWork(worker);
    }
}

struct vec2 {
    float x,y;
    explicit vec2(float xy):x(xy),y(xy){}
    vec2(float a,float b):x(a),y(b){}
    vec2 operator-(vec2 t)const{return {x-t.x,y-t.y};}
    vec2 operator+(vec2 t)const{return {x+t.x,y+t.y};}
    vec2 operator*(float s)const{return {x*s,y*s};}
};
struct vec4 { vec2 xy,zw; };
inline vec2 max(vec2 a,vec2 b){return {max(a.x,b.x),max(a.y,b.y)};}
inline vec2 abs(vec2 v){return {abs(v.x),abs(v.y)};}
inline float length(vec2 v){return sqrt(v.x*v.x+v.y*v.y);}
inline float mix(float x,float y,float s){return x+(y-x)*s;}
inline float clamp(float v,float a=0,float b=1){return max(a,min(b,v));}
#include "ContinuousCorner.h"

struct Pixel {
    float r,g,b,a;
    Pixel operator*(float f)const{return {r*f,g*f,b*f,a*f};}
    Pixel operator+(Pixel t)const{return {r+t.r,g+t.g,b+t.b,a+t.a};}
};
inline float decode(float v){
    return v<=0.04045f ? v/12.92f : pow((v+0.055f)/1.055f,2.4f);
}
static const auto srgb=[](){
    std::array<float,256> table{};
    for(unsigned i=0;i<256;++i)table[i]=decode(float(i)/255.f);
    return table;
}();
inline Pixel color(const double *p) {
    float a=clamp(float(p[3]));
    return {a*decode(float(p[0])),a*decode(float(p[1])),a*decode(float(p[2])),a};
}
inline uint8_t byte(float f){return uint8_t(clamp(f)*255.f+.5f);}
const auto encode=[](){
    std::array<float,16385> table{};
    for(unsigned i=0;i<table.size();++i){
        float v=float(i)/16384.f;
        table[i]=v<=0.0031308f?v*12.92f:1.055f*pow(v,1.f/2.4f)-.055f;
    }
    return table;
}();
inline void write(uint8_t *p,Pixel v) {
    if(v.a<=0){p[0]=p[1]=p[2]=p[3]=0;return;}
    float scale=16384.f/v.a;
    auto component=[&](float c){return byte(v.a*encode[unsigned(clamp(c*scale+.5f,0,16384))]);};
    p[0]=component(v.b);p[1]=component(v.g);p[2]=component(v.r);p[3]=byte(v.a);
}
inline Pixel read(const uint8_t *p) {
    if(p[3]==255)return {srgb[p[2]],srgb[p[1]],srgb[p[0]],1};
    if(!p[3])return {};
    float a=p[3]/255.f;
    return Pixel{decode(clamp(float(p[2])/p[3])),decode(clamp(float(p[1])/p[3])),
                 decode(clamp(float(p[0])/p[3])),1}*a;
}
inline Pixel over(Pixel v,Pixel back){return v+back*(1-v.a);}

// Identical transfer function for the common case of alpha == 1.
const auto opaque=[](){
    std::array<uint8_t,16385> table{};
    for(size_t i=0;i<table.size();++i)table[i]=byte(encode[i]);
    return table;
}();
inline uint8_t opaqueByte(float c){
    return opaque[unsigned(clamp(c*16384.f+.5f,0.f,16384.f))];
}
inline void opaqueWrite(uint8_t *p,Pixel v){
    p[0]=opaqueByte(v.b);p[1]=opaqueByte(v.g);p[2]=opaqueByte(v.r);p[3]=255;
}

struct Bounds {
    float x,y,x2,y2;
    bool inside(float a,float b)const{return a>=x && b>=y && a<x2 && b<y2;}
    float coverage(float a,float b)const{
        return clamp(min(x2,a+.5f)-max(x,a-.5f))*clamp(min(y2,b+.5f)-max(y,b-.5f));
    }
    Bounds pixels()const{
        return {std::floor(x),std::floor(y),std::ceil(x2),std::ceil(y2)};
    }
    Bounds intersect(const Bounds &v)const{
        return {max(x,v.x),max(y,v.y),min(x2,v.x2),min(y2,v.y2)};
    }
    Bounds unite(const Bounds &v)const{
        if(x2<=x || y2<=y)return v;
        if(v.x2<=v.x || v.y2<=v.y)return *this;
        return {min(x,v.x),min(y,v.y),max(x2,v.x2),max(y2,v.y2)};
    }
};
struct Bitmap {
    const uint8_t *pixels;
    int width,height,stride;
    float sample(int x,int y)const{
        if(x<0 || x>=width || y<0 || y>=height)return 0;
        return pixels[size_t(y)*stride+size_t(x)]/255.f;
    }
    float alpha(float x,float y)const{
        int i=int(std::floor(x)),j=int(std::floor(y));
        const float ax=x-i,ay=y-j;
        return mix(mix(sample(i,j),sample(i+1,j),ax),mix(sample(i,j+1),sample(i+1,j+1),ax),ay);
    }
    float repeat(float x,float y,float step,float zoom)const{
        // CIAffineTile repeats the integral extent of the transformed tile.
        // The last half point of an odd-sized @2x bitmap is transparent.
        x-=std::floor(x/step)*step;
        y-=std::floor(y/step)*step;
        float upper=step*zoom-1;
        return alpha(clamp(x*zoom-.5f,0,upper),height-1-clamp(y*zoom-.5f,0,upper));
    }
};

// Linear-light, premultiplied interpolation. sample bounds describe whole
// pixels inside the original crop. Clamp before interpolation, never after it.
struct Sampler {
    const Bitmap *texture=nullptr;
    float ax=0,ay=0,bx=0,by=0;
    int left=0,top=0,right=0,bottom=0;
    int mipWidth=0;
    std::vector<Pixel> mip;
    bool set(const Bitmap *map,Bounds target,const double *r){
        if(!map || !r || r[2]<=0 || r[3]<=0 || target.x>=target.x2 || target.y>=target.y2)return false;
        texture=map;
        ax=float(r[2]/(target.x2-target.x));ay=-float(r[3]/(target.y2-target.y));
        bx=float(r[0])-target.x*ax-.5f;by=float(r[1])-target.y2*ay-.5f;
        left=std::clamp(int(std::ceil(r[0])),0,map->width-1);
        top=std::clamp(int(std::ceil(r[1])),0,map->height-1);
        right=std::clamp(int(std::floor(r[0]+r[2]))-1,left,map->width-1);
        bottom=std::clamp(int(std::floor(r[1]+r[3]))-1,top,map->height-1);
        return true;
    }
    bool camera(const Bitmap *map,const float *v){
        if(!map || std::abs(v[0])<1.e-9f || std::abs(v[1])<1.e-9f)return false;
        texture=map;
        ax=1/v[0];ay=-1/v[1];bx=-v[2]*ax-.5f;by=map->height-v[3]*ay-.5f;
        left=top=0;right=map->width-1;bottom=map->height-1;
        return true;
    }
    void reduce(){
        // Core Image first reduces consecutive pairs of rows and columns
        // in linear light, then applies the remaining affine transform.
        int step=1;
        float ratio=min(std::abs(ax),std::abs(ay));
        // The transition on the synthetic mask test lies between 2.297
        // and 2.298 at all three sizes (1.2 octaves of minification).
        while(ratio>std::exp2(1.2f) && step<min(512,max(texture->width,texture->height))){
            step*=2;ratio*=.5f;
        }
        if(step==1)return;
        int w=(texture->width+step-1)/step,h=(texture->height+step-1)/step;
        if(size_t(w)*h>16777216)return;
        mipWidth=w;
        const int origin=texture->height-h*step;
        mip.resize(size_t(w)*h);
        rowsInParallel(w,h,[&](int j){
            auto out=mip.data()+size_t(j)*w;
            for(int y=j*step+origin;y<(j+1)*step+origin;++y){
                auto row=texture->pixels+size_t(std::clamp(y,top,bottom))*texture->stride;
                for(int i=0;i<w;++i){
                    Pixel sum={};
                    for(int x=i*step;x<(i+1)*step;++x)
                        sum=sum+read(row+4*std::clamp(x,left,right));
                    out[i]=out[i]+sum;
                }
            }
            float gain=1.f/(step*step);
            for(int i=0;i<w;++i)out[i]=out[i]*gain;
        });
        ax/=step;ay/=step;
        bx=(bx+.5f)/step-.5f;by=(by+.5f-origin)/step-.5f;
        left=top=0;right=w-1;bottom=h-1;
    }
    Pixel at(float x,float y)const{
        float u=clamp(ax*x+bx,float(left),float(right)),v=clamp(ay*y+by,float(top),float(bottom));
        int i=int(u),j=int(v);
        float fx=u-i,fy=v-j;
        if(mipWidth){
            auto a=mip.data()+size_t(j)*mipWidth+i;
            auto b=a+(j<bottom?mipWidth:0);
            int k=i<right?1:0;
            return (a[0]*(1-fx)+a[k]*fx)*(1-fy)+(b[0]*(1-fx)+b[k]*fx)*fy;
        }
        auto a=texture->pixels+size_t(j)*texture->stride+4*i;
        auto b=a+(j<bottom?texture->stride:0);
        int k=i<right?4:0;
        if(fx==0 && fy==0)return read(a);
        return (read(a)*(1-fx)+read(a+k)*fx)*(1-fy)+(read(b)*(1-fx)+read(b+k)*fx)*fy;
    }
};

// A conservative scanline interval. The graph determines which opaque
// pixels reach the output unchanged. No device-specific trim constants.
struct Span {
    float l=0,r=0;
    float width()const{return max(0.f,r-l);}
    Span clip(float a,float b)const{return {max(a,l),min(b,r)};}
    Span larger(Span b)const{return width()>=b.width()?*this:b;}
};
enum Code {Source=0,Transform=1,Blend=5,Solid=6,Over=7,Linear=9,Corner=10,SourceOut=11,Glyph=12,Caption=13,
           Tile=14,Radial=15,Cloud=16,Camera=17,Circular=18,WindowIcon=19};
struct Node {
    Code op;
    Bounds region,crop;
    const Node *a,*b,*c;
    Pixel lo,hi;
    float p[8];
    const Bitmap *image;
    const Sampler *sampler=nullptr;
    bool fusedRing=false;
    bool projected=false;
    bool hasSource;

    bool build(const double *input,const Node *pool,int index,const Bitmap *tex) {
        for(int i=0;i<24;i++)if(!std::isfinite(input[i]) || abs(input[i])>1.e8)return false;
        op=Code(int(input[0]));
        region={float(input[4]),float(input[5]),float(input[4]+input[6]),float(input[5]+input[7])};
        crop=region;
        region=region.pixels();
        auto edge=[&](double i)->const Node*{return i>=0 && i<index ? pool+int(i):nullptr;};
        a=edge(input[1]);b=edge(input[2]);c=edge(input[3]);
        hasSource=op==Source || op==Camera || (a && a->hasSource) || (b && b->hasSource);
        auto value=input+8;
        for(int i=0;i<8;i++)p[i]=float(value[i]);
        switch(op){
            case Source:case Camera:case WindowIcon:
                if(!tex || !tex->pixels || tex->width<1 || tex->height<1 || tex->width>16384 ||
                        tex->height>16384 || tex->stride<4*tex->width)return false;
                image=tex;
                if(op==Camera)crop=region={-1.e8f,-1.e8f,1.e8f,1.e8f};
                break;
            case Transform:
                if(!a || p[0]<=0 || p[3]<=0 || p[1]!=0 || p[2]!=0)return false;
                p[0]=1/p[0];p[3]=1/p[3];
                break;
            case Blend:
                if(!a || !b || !c)return false;
                // The chrome renderer blends only over a transparent base.
                if(b->op!=Solid || b->lo.a!=0)return false;
                region=region.intersect(a->region).intersect(c->region);
                break;
            case Solid:
                lo=color(value);
                if(lo.a==0)region={};
                break;
            case Over:
                if(!a || !b)return false;
                region=region.intersect(a->region.unite(b->region));
                break;
            case Linear:{
                lo=color(value+4);hi=color(value+8);
                float dx=p[2]-p[0],dy=p[3]-p[1],d=max(dx*dx+dy*dy,1.e-10f);
                p[2]=dx/d;p[3]=dy/d;
                break;
            }
            case Corner:case Circular:break;
            case SourceOut:
                if(!a || !b)return false;
                region=region.intersect(a->region);
                break;
            case Glyph:case Caption:case Tile:
                if(!tex || !tex->pixels || tex->width<1 || tex->height<1 || tex->stride<tex->width)return false;
                if(op==Tile){
                    if(p[0]<1 || p[0]>16384 || p[1]!=2)return false;
                    p[0]=std::ceil(p[0]);
                }
                image=tex;lo=color(value+(op==Tile?6:2));
                break;
            case Radial:case Cloud:
                lo=color(value+4);hi=color(value+8);
                if(op==Cloud)p[2]=1/max(1.e-8f,p[2]);
                else p[3]=1/max(1.e-8f,p[3]-p[2]);
                break;
            default:return false;
        }
        return true;
    }
    Span full(float y,Span s)const {
        if(op==Corner || op==Circular){
            const float dy=min(y-p[1],p[1]+p[3]-y);
            if(dy<.501f)return {};
            const float shoulder=min(p[4]*1.5f,min(p[2],p[3])*.5f)+1;
            const float dx=dy>=shoulder ? .501f:shoulder;
            return s.clip(p[0]+dx,p[0]+p[2]-dx);
        }
        if(op==Solid && lo.r==1 && lo.a==1 && y>=crop.y+.501f && y<=crop.y2-.501f)
            return s.clip(crop.x+.501f,crop.x2-.501f);
        return {};
    }
    Span clear(float y,Span s)const {
        if(!s.width() || y<region.y || y>=region.y2 || region.x>=s.r || region.x2<=s.l)return s;
        auto outside=s.clip(s.l,region.x-.001f).larger(s.clip(region.x2+.001f,s.r));
        switch(op){
            case SourceOut:return outside.larger(b->full(y,s));
            case Over:return outside.larger(a->clear(y,b->clear(y,s)));
            case Blend:return outside.larger(c->clear(y,s)).larger(a->clear(y,s));
            default:return outside;
        }
    }
    Span unchanged(float y,Span s)const {
        if(!hasSource || y<crop.y+.501f || y>crop.y2-.501f)return {};
        s=s.clip(crop.x+.501f,crop.x2-.501f);
        if(!s.width())return {};
        switch(op) {
            case Source:case Camera:return s;
            case Blend:return a->unchanged(y,c->full(y,s));
            case Over:return a->hasSource ? a->unchanged(y,s):a->clear(y,b->unchanged(y,s));
            default:return {};
        }
    }
    Pixel at(float x,float y)const {
        if(!region.inside(x,y))return {};
        switch(op) {
            case Camera:return sampler ? sampler->at(x,y):Pixel{};
            case Source:{
                // Adjacent source and mask crop operations are fused into
                // the blend's output crop. The source itself is edge-clamped.
                if(sampler)return sampler->at(x,y)*(projected ? crop.coverage(x,y):1.f);
                int u=std::clamp(int((x-p[0])*p[2]),0,image->width-1);
                int v=std::clamp(int((p[1]-y)*p[2]),0,image->height-1);
                auto src=image->pixels+size_t(v)*image->stride+4*u;
                auto factor=crop.coverage(x,y);
                if(src[3]==255)return Pixel{srgb[src[2]],srgb[src[1]],srgb[src[0]],1}*factor;
                if(!src[3])return {};
                float alpha=src[3]/255.f;
                return Pixel{decode(clamp(float(src[2])/src[3])),decode(clamp(float(src[1])/src[3])),
                             decode(clamp(float(src[0])/src[3])),1}*(alpha*factor);
            }
            case Transform:return a->at((x-p[4])*p[0],(y-p[5])*p[3]);
            case Blend:{
                if(fusedRing){
                    // The camera border colour and ring share the same
                    // primitive extent. Apply one crop to the masked colour.
                    const float outer=c->a->at(x,y).r;
                    const float inner=c->b->at(x,y).a;
                    return a->lo*(outer*(1-inner)*crop.coverage(x,y));
                }
                // masked() crops its input and its result. A raw solid or
                // gradient stores the input crop directly on its own node.
                float mask=c->at(x,y).r;
                if(!(a->op==Over && a->hasSource))
                    mask*=crop.coverage(x,y);
                if(a->op==Over && a->p[0]==1)mask*=a->crop.coverage(x,y);
                return mask>0 ? a->at(x,y)*mask:Pixel{};
            }
            case Solid:return lo*crop.coverage(x,y);
            case Over:{
                Pixel f=a->at(x,y);
                return f.a>=1 ? f:f+b->at(x,y)*(1-f.a);
            }
            case Linear:{
                float t=clamp((x-p[0])*p[2]+(y-p[1])*p[3]);
                return (lo*(1-t)+hi*t)*crop.coverage(x,y);
            }
            case Corner:{
                const auto mask=[&](float u,float v){
                    return continuousCornerMask({u,v},{{p[0],p[1]},{p[2],p[3]}},p[4]);
                };
                float alpha;
                if(projected){
                    float u=std::floor(x-.5f)+.5f,v=std::floor(y-.5f)+.5f;
                    alpha=mix(mix(mask(u,v),mask(u+1,v),x-u),
                              mix(mask(u,v+1),mask(u+1,v+1),x-u),y-v);
                }else alpha=mask(x,y);
                return {alpha,alpha,alpha,alpha};
            }
            case Circular:{
                const float radius=p[4];
                const float dx=max(p[0]+radius-x,x-p[0]-p[2]+radius);
                const float dy=max(p[1]+radius-y,y-p[1]-p[3]+radius);
                const float d=length(max(vec2(dx,dy),vec2(0)))+min(max(dx,dy),0.f)-radius;
                const float alpha=clamp(.5f-d)*crop.coverage(x,y);
                return {alpha,alpha,alpha,alpha};
            }
            case SourceOut:{
                float remain=1-b->at(x,y).a;
                return remain>0 ? a->at(x,y)*(remain*crop.coverage(x,y)):Pixel{};
            }
            case WindowIcon:{
                // A small premultiplied BGRA texture, independent of the video
                // sampler, so the whole title bar projects as one surface.
                const float u=x-crop.x-.5f,v=crop.y2-y-.5f;
                const int i=int(std::floor(u)),j=int(std::floor(v));
                const float dx=u-i,dy=v-j;
                auto texel=[&](int a,int b){
                    if(a<0 || a>=image->width || b<0 || b>=image->height)return Pixel{};
                    return read(image->pixels+size_t(b)*image->stride+4*a);
                };
                return (texel(i,j)*(1-dx)+texel(i+1,j)*dx)*(1-dy)
                     + (texel(i,j+1)*(1-dx)+texel(i+1,j+1)*dx)*dy;
            }
            case Glyph:case Caption:return lo*image->alpha(x-crop.x-.5f,crop.y2-y-.5f);
            case Tile:return lo*image->repeat(x-p[2],y-p[3],p[0],p[1]);
            case Radial:case Cloud:{
                float dx=x-p[0],dy=y-p[1],d=dx*dx+dy*dy;
                // CIGaussianGradient uses smoothstep over normalized radius.
                // Its outside colour is reached at the supplied radius.
                float t=op==Cloud ? clamp(sqrt(d)*p[2]):clamp((sqrt(d)-p[2])*p[3]);
                float w=1-(op==Cloud ? t*t*(3-2*t):t);
                return lo*w+hi*(1-w);
            }
            default:return {};
        }
    }
};
} // namespace

extern "C" __declspec(dllexport)
int dogsc_draw_chrome(uint8_t *dst,int width,int height,int stride,float x,float y,float pixel,
                     const double *rows,int count,const Bitmap *textures) noexcept {
    if(!dst || !rows || width<1 || width>16384 || height<1 || height>16384 || stride<4*width ||
       !std::isfinite(x) || !std::isfinite(y) || !std::isfinite(pixel) || pixel<=0 || count<1 || count>512)return 0;
    try {
        std::vector<Node> nodes(count);
        const Bitmap *source=nullptr;
        for(int i=0;i<count;++i){
            auto &node=nodes[i];
            if(!node.build(rows+24*i,nodes.data(),i,textures ? textures+i:nullptr))return -1-i;
            if(node.op==Source){
                node.p[0]=x;node.p[1]=y;node.p[2]=1.f/pixel;
                if(width==node.image->width && height==node.image->height && pixel==1)source=node.image;
            }
        }
        const auto &last=nodes.back();
        rowsInParallel(width,height,[&](int j) {
            uint8_t *line=dst+size_t(stride)*j;
            float v=y-(j+.5f)*pixel;
            int start=0,stop=0;
            if(source){
                auto s=last.unchanged(v,{x,x+width});
                if(s.width()>1){
                    start=max(0,int(std::ceil(s.l-x-.5f)));
                    stop=min(width,int(std::ceil(s.r-x-.5f)));
                    auto in=source->pixels+size_t(j)*source->stride;
                    for(int i=start;i<stop;i++){
                        if(in[4*i+3]!=255)write(line+4*i,last.at(x+(i+.5f),v));
                        else std::memcpy(line+4*i,in+4*i,4);
                    }
                }
            }
            for(int i=0;i<start;i++)write(line+4*i,last.at(x+(i+.5f)*pixel,v));
            for(int i=stop;i<width;i++)write(line+4*i,last.at(x+(i+.5f)*pixel,v));
        });
        return 1;
    }catch(...){return 0;}
}

// Source and destination are BGRA premultiplied sRGB. Blend with the
// background in the same linear space as the original image graph.
extern "C" __declspec(dllexport)
int dogsc_compose_card(uint8_t *dst,int width,int height,int stride,const double *rows,
                       int count,const Bitmap *textures,const double *params,const uint8_t *shadow) noexcept {
    if(!dst || !rows || !textures || !params || width<1 || width>16384 || height<1 ||
       height>16384 || stride<4*width || count<1 || count>512)return 0;
    for(int i=0;i<6;i++)if(!std::isfinite(params[i]) || std::abs(params[i])>1.e8)return 0;
    try {
        Sampler sampler;
        std::vector<Node> nodes(count);
        for(int i=0;i<count;++i){
            auto &node=nodes[i];
            if(!node.build(rows+24*i,nodes.data(),i,textures+i))return -1-i;
            if(node.op==Blend && sampler.texture && node.a->op==Solid && node.c->op==SourceOut &&
                node.a->lo.a==1 && nodes.front().op==Camera)node.fusedRing=true;
            if(node.op==Source || node.op==Camera){
                if(sampler.texture)return 0;
                if(node.op==Camera){
                    if(!sampler.camera(node.image,node.p))return 0;
                }else if(!sampler.set(node.image,node.crop,params))return 0;
                node.sampler=&sampler;
            }
        }
        if(!sampler.texture)return 0;
        sampler.reduce();
        const auto &last=nodes.back();
        const float opacity=clamp(float(params[4])),strength=clamp(float(params[5]))/255.f;
        const int x0=shadow ? 0:int(clamp(last.region.x,0,float(width)));
        const int x1=shadow ? width:int(clamp(last.region.x2,0,float(width)));
        if(x1<=x0 || opacity<=0)return 1;
        const bool copy=!sampler.mipWidth && sampler.ax==1 && sampler.ay==-1 && opacity==1 &&
            std::floor(sampler.bx+.5f)==sampler.bx+.5f && std::floor(sampler.by+.5f)==sampler.by+.5f;
        struct Location { int x, next; float fx; };
        std::vector<Location> columns;
        if(!copy && !sampler.mipWidth && opacity==1){
            columns.resize(x1);
            for(int x=x0;x<x1;++x){
                float u=clamp(sampler.ax*(x+.5f)+sampler.bx,float(sampler.left),float(sampler.right));
                int i=int(u);
                columns[x]={4*i,4*(i+(i<sampler.right)),u-i};
            }
        }
        rowsInParallel(x1-x0,height,[&](int j){
            uint8_t *line=dst+size_t(stride)*j;
            float y=height-j-.5f;
            if(!shadow && (y<last.region.y || y>=last.region.y2))return;
            auto s=last.unchanged(y,{float(x0),float(x1)});
            int start=std::clamp(int(std::ceil(s.l-.5f)),x0,x1);
            int stop=std::clamp(int(std::ceil(s.r-.5f)),start,x1);
            auto m=shadow ? shadow+size_t(width)*j:nullptr;
            auto blend=[&](int i,Pixel value){
                uint8_t *p=line+4*i;
                if(m && value.a<1)value.a+=(1-value.a)*m[i]*strength;
                if(opacity<1)value=value*opacity;
                if(value.a>0)write(p,value.a>=1 ? value:over(value,read(p)));
            };
            // Outside the node's integer extent at() always returns transparent.
            // Skip empty lanes of the shadow plane without touching the canvas.
            auto shadowOnly=[&](int left,int right){
                if(!m || strength==0)return;
                while(left+8<=right){
                    uint64_t mask;
                    std::memcpy(&mask,m+left,sizeof(mask));
                    if(mask)for(int k=left;k<left+8;++k)if(m[k])blend(k,{});
                    left+=8;
                }
                for(int k=left;k<right;++k)if(m[k])blend(k,{});
            };
            auto edge=[&](int left,int right){
                if(right<=left)return;
                if(y<last.region.y || y>=last.region.y2){
                    shadowOnly(left,right);
                    return;
                }
                int l=std::clamp(int(last.region.x),left,right);
                int r=std::clamp(int(last.region.x2),l,right);
                shadowOnly(left,l);
                for(int i=l;i<r;++i)blend(i,last.at(i+.5f,y));
                shadowOnly(r,right);
            };
            edge(x0,start);
            edge(stop,x1);
            if(copy && stop>start){
                int u=start+int(sampler.bx+.5f),v=int(-y+sampler.by);
                if(u>=sampler.left && u+stop-start-1<=sampler.right && v>=sampler.top && v<=sampler.bottom){
                    auto src=sampler.texture->pixels+size_t(v)*sampler.texture->stride+4*u;
                    for(int i=start;i<stop;++i,src+=4){
                        if(src[3]==255)std::memcpy(line+4*i,src,4);
                        else blend(i,last.at(i+.5f,y));
                    }
                    return;
                }
            }
            if(!columns.empty() && start<stop){
                float v=clamp(sampler.ay*y+sampler.by,float(sampler.top),float(sampler.bottom));
                int iy=int(v);
                float fy=v-iy;
                auto a=sampler.texture->pixels+size_t(iy)*sampler.texture->stride;
                auto b=a+(iy<sampler.bottom?sampler.texture->stride:0);
                for(int i=start;i<stop;++i){
                    auto column=columns[i];
                    auto aa=a+column.x,ab=a+column.next,ba=b+column.x,bb=b+column.next;
                    auto out=line+4*i;
                    uint32_t p,q,r,t;
                    std::memcpy(&p,aa,4);std::memcpy(&q,ab,4);
                    std::memcpy(&r,ba,4);std::memcpy(&t,bb,4);
                    if(((p&q&r&t)>>24)!=255){
                        Pixel original=sampler.at(i+.5f,y);
                        if(original.a>=1)write(out,original);
                        else blend(i,last.at(i+.5f,y));
                    }else if(((q^p)|(r^p)|(t^p))==0){
                        // Four identical opaque samples round-trip through sRGB.
                        std::memcpy(out,&p,4);
                    }else{
                        float fx=column.fx;
                        for(int channel=0;channel<3;++channel){
                            float u=srgb[aa[channel]]*(1-fx)+srgb[ab[channel]]*fx;
                            float w=srgb[ba[channel]]*(1-fx)+srgb[bb[channel]]*fx;
                            out[channel]=opaqueByte(u*(1-fy)+w*fy);
                        }
                        out[3]=255;
                    }
                }
                return;
            }
            for(int i=start;i<stop;++i){
                Pixel v=sampler.at(i+.5f,y);
                if(v.a==1 && opacity==1)opaqueWrite(line+4*i,v);
                else if(v.a>=1 && opacity==1)write(line+4*i,v);
                else blend(i,v.a<1?last.at(i+.5f,y):v);
            }
        });
        return 1;
    }catch(...){return 0;}
}

// CIPerspectiveTransformWithExtent on one native-resolution card. The
// affine crop and the final perspective are never sampled as two textures.
extern "C" __declspec(dllexport)
int dogsc_project_card(uint8_t *dst,int width,int height,int stride,const double *rows,
                       int count,const Bitmap *textures,const double *params) noexcept {
    if(!dst || !rows || !textures || !params || width<1 || width>16384 || height<1 ||
       height>16384 || stride<4*width || count<1 || count>512)return 0;
    for(int i=0;i<13;++i)if(!std::isfinite(params[i]) || std::abs(params[i])>1.e9)return 0;
    if(params[2]<=0 || params[3]<=0 || params[2]>16384 || params[3]>16384)return 0;
    try {
        Sampler sampler;
        std::vector<Node> nodes(count);
        for(int i=0;i<count;++i){
            auto &node=nodes[i];
            if(!node.build(rows+24*i,nodes.data(),i,textures+i))return -1-i;
            // The recipe emits a foreground, source and then the chrome
            // underneath. Sample the pre-rendered background masks at
            // texel centres. Foreground details use continuous coordinates.
            node.projected=node.op!=Corner || sampler.texture!=nullptr;
            if(node.op!=Corner && node.op!=Circular){
                node.region.x-=.5f;node.region.y-=.5f;node.region.x2+=.5f;node.region.y2+=.5f;
            }
            if(node.op==Source){
                if(sampler.texture || !sampler.set(node.image,node.crop,params))return 0;
                node.sampler=&sampler;
            }
        }
        if(!sampler.texture)return 0;
        const auto &last=nodes.back();
        const int n=int(std::ceil(params[3]));
        std::vector<Span> spans(n+1);
        for(int j=0;j<n;++j)spans[j]=last.unchanged(j+.5f,{0,float(params[2])});
        const auto *t=params+4;
        rowsInParallel(width,height,[&](int j){
            auto line=dst+size_t(j)*stride;
            const double y=j+.5;
            double sx=t[1]*y+t[2],sy=t[4]*y+t[5],sd=t[7]*y+t[8];
            std::memset(line,0,size_t(4)*width);
            for(int i=0;i<width;++i){
                const double x=i+.5,divisor=t[6]*x+sd;
                if(std::abs(divisor)<1.e-12)continue;
                double iz=1/divisor;
                float u=float((t[0]*x+sx)*iz),v=float((t[3]*x+sy)*iz);
                if(u<last.region.x-.5f || u>last.region.x2+.5f ||
                   v<last.region.y-.5f || v>last.region.y2+.5f)continue;
                int k=int(std::floor(v-.5f));
                if(k>=0 && k<n){
                    Span a=spans[k],b=spans[k+1];
                    if(u>=max(a.l,b.l)+.5f && u<min(a.r,b.r)-.5f){
                        Pixel px=sampler.at(u,v);
                        if(px.a>=1){write(line+4*i,px);continue;}
                    }
                }
                write(line+4*i,last.at(u,v));
            }
        });
        return 1;
    }catch(...){return 0;}
}

extern "C" __declspec(dllexport)
int dogsc_merge_card(uint8_t *dst,int width,int height,int stride,const Bitmap *src,
                     const uint8_t *shadow,float opacity,float strength) noexcept {
    if(!dst || !src || !src->pixels || width<1 || width>16384 || height<1 || height>16384 ||
       stride<4*width || src->width!=width || src->height!=height || src->stride<4*width ||
       !std::isfinite(opacity) || !std::isfinite(strength))return 0;
    opacity=clamp(opacity);strength=clamp(strength)/255.f;
    rowsInParallel(width,height,[&](int j){
        auto d=dst+size_t(stride)*j;
        auto s=src->pixels+size_t(src->stride)*j;
        auto m=shadow ? shadow+size_t(width)*j:nullptr;
        for(int i=0;i<width;++i,s+=4,d+=4) {
            if(s[3]==255 && opacity==1){std::memcpy(d,s,4);continue;}
            if(!s[3] && (!m || !m[i]))continue;
            auto value=read(s);
            if(m)value.a+=(1-value.a)*m[i]*strength;
            write(d,over(value*opacity,read(d)));
        }
    });
    return 1;
}

// An A8 plane can be used directly for the screen, sticker and camera edge.
extern "C" __declspec(dllexport)
int dogsc_corner_coverage(uint8_t *dst,int width,int height,int stride,const double *rect) noexcept {
    if(!dst || !rect || width<1 || width>16384 || height<1 || height>16384 || stride<width)return 0;
    for(int i=0;i<5;i++)if(!std::isfinite(rect[i]))return 0;
    const vec4 box={{float(rect[0]),float(rect[1])},{float(rect[2]),float(rect[3])}};
    const Bounds exact={box.xy.x,box.xy.y,box.xy.x+box.zw.x,box.xy.y+box.zw.y};
    rowsInParallel(width,height,[&](int j){
        auto p=dst+size_t(j)*stride;
        for(int i=0;i<width;i++)p[i]=byte(rect[4]<=0 ? exact.coverage(i+.5f,j+.5f)
                                      :continuousCornerMask({i+.5f,j+.5f},box,float(rect[4])));
    });
    return 1;
}

// SharedFrameRenderer.fastGaussianBlur: work on a clamped linear-light,
// premultiplied plane. Do not transfer alpha through the sRGB curve.
namespace {
struct SampleAxis {
    int i,j;
    float mix;
    SampleAxis(int position,int source,int target) {
        float p=clamp((position+.5f)*float(source)/target-.5f,0.f,float(source-1));
        i=int(p);j=min(i+1,source-1);mix=p-i;
    }
};
inline Pixel blendAxis(Pixel l,Pixel r,float w) {return l*(1-w)+r*w;}

// Four components per register; four independent accumulators per group.
// Both axes use the same normalized kernel and replicated boundary samples.
struct GaussianLine {
    // Very narrow layers bypass the reduction pass, even at radius 96.
    static constexpr int maxTap=4*96;
    int reach;
    float weights[maxTap+1];
    explicit GaussianLine(float sigma) : reach(min(maxTap,int(std::ceil(4*sigma)))) {
        weights[0]=1;
        float sum=1;
        for(int i=1;i<=reach;++i) {
            weights[i]=std::exp(-.5f*i*i/(sigma*sigma));
            sum+=2*weights[i];
        }
        for(int i=0;i<=reach;++i)weights[i]/=sum;
    }
    static __m128 at(const Pixel *p){return _mm_loadu_ps(&p->r);}
    void apply(Pixel *out,const Pixel *row,int width,int step) const {
        const auto center=_mm_set1_ps(weights[0]);
        int x=0;
        for(;x+4<=width;x+=4) {
            auto a=_mm_mul_ps(center,at(row+x));
            auto b=_mm_mul_ps(center,at(row+x+1));
            auto c=_mm_mul_ps(center,at(row+x+2));
            auto d=_mm_mul_ps(center,at(row+x+3));
            for(int n=1;n<=reach;n++) {
                auto l=row+x-n*step,r=row+x+n*step;
                auto weight=_mm_set1_ps(weights[n]);
                a=_mm_add_ps(a,_mm_mul_ps(weight,_mm_add_ps(at(l),at(r))));
                b=_mm_add_ps(b,_mm_mul_ps(weight,_mm_add_ps(at(l+1),at(r+1))));
                c=_mm_add_ps(c,_mm_mul_ps(weight,_mm_add_ps(at(l+2),at(r+2))));
                d=_mm_add_ps(d,_mm_mul_ps(weight,_mm_add_ps(at(l+3),at(r+3))));
            }
            _mm_storeu_ps(&out[x].r,a);
            _mm_storeu_ps(&out[x+1].r,b);
            _mm_storeu_ps(&out[x+2].r,c);
            _mm_storeu_ps(&out[x+3].r,d);
        }
        for(;x<width;x++){
            auto a=_mm_mul_ps(center,at(row+x));
            for(int n=1;n<=reach;n++)
                a=_mm_add_ps(a,_mm_mul_ps(_mm_set1_ps(weights[n]),
                              _mm_add_ps(at(row+x-n*step),at(row+x+n*step))));
            _mm_storeu_ps(&out[x].r,a);
        }
    }
};
std::vector<SampleAxis> along(int source,int target) {
    std::vector<SampleAxis> result;
    result.reserve(target);
    for(int i=0;i<target;i++)result.emplace_back(i,source,target);
    return result;
}
}

extern "C" __declspec(dllexport)
int dogsc_sticker_blur(uint8_t *dst,int width,int height,int stride,double radius,int alpha) noexcept {
    if(!dst || width<1 || width>8192 || height<1 || height>8192 || stride<4*width ||
       !std::isfinite(radius) || radius<0 || radius>96) return 0;
    if(radius<=.01)return 1;
    try {
        const double scale=(radius>8 && min(width,height)>=64)?max(.25,min(.5,8./radius)):1.;
        const int w=int(std::ceil(width*scale)),h=int(std::ceil(height*scale));
        GaussianLine kernel{float(radius*scale)};
        const int pad=kernel.reach;
        std::unique_ptr<Pixel[]> horizontal(new Pixel[size_t(w)*(h+2*pad)]);
        auto middle=horizontal.get()+size_t(w)*pad;
        std::unique_ptr<Pixel[]> filtered(scale<1 ? new Pixel[size_t(w)*h] : nullptr);
        const auto xIn=along(width,w),xOut=along(w,width);
        // The pool estimates work from the first argument. A reduced pixel
        // can still require dozens of samples in each direction.
        const int work=w*min(pad+1,8);
        std::atomic<bool> failed{false};
        rowsInParallel(work,h,[&](int y) {
            std::unique_ptr<Pixel[]> storage(new(std::nothrow) Pixel[w+2*pad]);
            if(!storage) {failed.store(true);return;}
            auto line=storage.get()+pad;
            SampleAxis yi(y,height,h);
            const auto upper=dst+size_t(yi.i)*stride,lower=dst+size_t(yi.j)*stride;
            if(scale==1) {
                for(int x=0;x<w;++x)line[x]=read(upper+4*x);
            } else {
                for(int x=0;x<w;++x) {
                    auto u=xIn[x];
                    auto a=blendAxis(read(upper+4*u.i),read(upper+4*u.j),u.mix);
                    auto b=blendAxis(read(lower+4*u.i),read(lower+4*u.j),u.mix);
                    line[x]=blendAxis(a,b,yi.mix);
                }
            }
            std::fill_n(line-pad,pad,line[0]);
            std::fill_n(line+w,pad,line[w-1]);
            kernel.apply(middle+size_t(w)*y,line,w,1);
        });
        if(failed.load())return 0;
        for(int n=1;n<=pad;n++){
            std::copy_n(middle,w,middle-w*n);
            std::copy_n(middle+w*(h-1),w,middle+w*(h-1+n));
        }
        auto store=[alpha](uint8_t *p,Pixel v){
            if(alpha)write(p,v);else opaqueWrite(p,v);
        };
        rowsInParallel(work,h,[&](int y) {
            auto source=middle+size_t(w)*y;
            if(scale<1)kernel.apply(filtered.get()+size_t(w)*y,source,w,w);
            else {
                std::unique_ptr<Pixel[]> row(new(std::nothrow) Pixel[w]);
                if(!row){failed.store(true);return;}
                kernel.apply(row.get(),source,w,w);
                auto target=dst+size_t(stride)*y;
                for(int x=0;x<w;++x)store(target+4*x,row[x]);
            }
        });
        if(scale==1 || failed.load())return !failed.load();
        rowsInParallel(width,height,[&](int y) {
            SampleAxis v(y,h,height);
            auto upper=filtered.get()+size_t(v.i)*w, lower=filtered.get()+size_t(v.j)*w;
            auto target=dst+size_t(stride)*y;
            for(int x=0;x<width;x++) {
                const auto &u=xOut[x];
                auto a=blendAxis(upper[u.i],upper[u.j],u.mix);
                auto b=blendAxis(lower[u.i],lower[u.j],u.mix);
                store(target+4*x,blendAxis(a,b,v.mix));
            }
        });
        return 1;
    } catch(...){return 0;}
}
