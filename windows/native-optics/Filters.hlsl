// Sampling adapter for CI motion blur, zoom blur and Gaussian blur.
// b7.x selects the filter, b7.yz direction, b7.w standard deviation or amount.
float4 main(float4 pos:SV_POSITION):SV_Target {
    float2 uv=pos.xy/b0.xy;
    float4 sum=0.;
    float weights=0.;
    float r=b7.w;
    if (b7.x==2.) {
        float2 axis=b7.yz/b0.xy-uv;
        [loop] for(int j=0;j<25;j++) {
            float4 offset=zoomOffsets[j];
            sum+=t0.SampleLevel(clampEdge,uv+axis*offset.x,0);
            sum+=t0.SampleLevel(clampEdge,uv+axis*offset.y,0);
            sum+=t0.SampleLevel(clampEdge,uv+axis*offset.z,0);
            sum+=t0.SampleLevel(clampEdge,uv+axis*offset.w,0);
        }
        return sum * 0.01;
    } else {
        int n=clamp((int)ceil(3.25*r),1,120);
        float2 step=(b7.x==1.? normalize(b7.yz) : b7.yz)/b0.xy;
        float inv=-0.5/(r*r);
        sum=t0.SampleLevel(clampEdge,uv,0);
        weights=1.;
        // Two consecutive Gaussian taps are combined into one bilinear read.
        for(int i=1;i<=n;i+=2){
            float a=exp(float(i*i)*inv);
            float b=exp(float((i+1)*(i+1))*inv);
            float w=a+b;
            float2 delta=(float(i)+b/max(w,1.e-12))*step;
            sum+=w*(t0.SampleLevel(clampEdge,uv-delta,0)+t0.SampleLevel(clampEdge,uv+delta,0));
            weights+=2.*w;
        }
    }
    return sum/weights;
}
