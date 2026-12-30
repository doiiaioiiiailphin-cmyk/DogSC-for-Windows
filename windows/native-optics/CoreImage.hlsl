// Sampler and colour-space boundary for the stock Core Image kernels.
// b0 size + lens, b1 amount/time/magnification/scanlines, b2 projected axes,
// b3..5 measured exposure, b6 cap/vignette, b7 filter, b8 focal plane.
cbuffer Arguments : register(b0) {
    float4 b0,b1,b2,b3,b4,b5,b6,b7,b8;
    float4 zoomOffsets[25];
};
Texture2D<float4> t0 : register(t0);
Texture2D<float4> t1 : register(t1);
Texture2D<float4> t2 : register(t2);
SamplerState edge : register(s0);
SamplerState clampEdge : register(s1);
static float2 current;
void setPos(float2 p) { current=float2(p.x,b0.y-p.y); }
float2 destCoord() { return current; }
float2 toUV(float2 pos) { return float2(pos.x,b0.y-pos.y)/b0.xy; }
float4 ciSample(Texture2D<float4> src,float2 p) {
    return src.SampleLevel(edge,toUV(p),0);
}
#define samplerTransform(s,p) (p)
float3 rgb3(float scalar) { return scalar.xxx; }
float3 rgb3(float3 vectorValue) { return vectorValue; }
float3 rgb3(float a,float b,float c) { return float3(a,b,c); }
float4 finish(float4 colour) {
    float3 straight=max(0.,colour.rgb/max(colour.a,0.00001));
    float3 srgb=straight<=0.0031308 ? 12.92*straight : 1.055*pow(straight,1.0/2.4)-0.055;
    return float4(saturate(srgb)*colour.a,colour.a);
}
