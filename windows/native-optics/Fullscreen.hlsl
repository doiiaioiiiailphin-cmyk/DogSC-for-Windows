// Full-screen triangle at logical pixel boundaries.
float4 main(uint id:SV_VertexID):SV_POSITION {
    return float4((id==1u)?3.0:-1.0,(id==2u)?-3.0:1.0,0.,1.);
}
