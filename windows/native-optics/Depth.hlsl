// Two smooth linear gradients and maximum compositing from diagonalDepth.
// Both blurred inputs sample the same resolved desktop and projected screen.
float4 main(float4 pos:SV_POSITION):SV_Target {
    int3 at=int3(pos.xy,0);
    float2 delta=(pos.xy-b8.xy)/min(b0.x,b0.y);
    float d=abs(dot(delta,float2(sin(b8.z),-cos(b8.z))));
    float4 image=t0.Load(at);
    float4 middle=lerp(image,t1.Load(at),smoothstep(.11,.30,d));
    return finish(lerp(middle,t2.Load(at),smoothstep(.21,.52,d)));
}
