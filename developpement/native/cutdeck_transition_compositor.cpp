#include <stdint.h>
#include <stddef.h>

#if defined(_WIN32) && !defined(CUTDECK_COFF_BRIDGE)
#define CD_EXPORT extern "C" __declspec(dllexport)
#else
#define CD_EXPORT extern "C" __attribute__((visibility("default")))
#endif

#if defined(_WIN32)
extern "C" int _fltused = 0;
#endif

#if defined(_WIN32) && defined(CUTDECK_STANDALONE_DLL)
/* Freestanding cross-build entry point. The compositor owns no process-wide
   state, so DLL attach/detach require no CRT work. */
extern "C" int _DllMainCRTStartup(void*, unsigned long, void*) { return 1; }
/* clang may lower zero-fill loops to memset even with no CRT linked. Keep the
   tiny compositor self-contained for the Windows package. */
extern "C" void* memset(void* dst, int value, size_t count) {
    unsigned char* p = (unsigned char*)dst;
    for (size_t i = 0; i < count; ++i) p[i] = (unsigned char)value;
    return dst;
}
#endif

static inline float cd_abs(float x){ return x < 0.0f ? -x : x; }
static inline float cd_min(float a,float b){ return a < b ? a : b; }
static inline float cd_max(float a,float b){ return a > b ? a : b; }
static inline float cd_clamp(float x,float a,float b){ return cd_min(b, cd_max(a,x)); }
static inline int cd_clampi(int x,int a,int b){ return x < a ? a : (x > b ? b : x); }
static inline uint8_t cd_u8(float x){ x=cd_clamp(x,0.0f,255.0f); return (uint8_t)(x+0.5f); }
static inline float cd_floorf(float x){ int i=(int)x; return (x < 0.0f && (float)i != x) ? (float)(i-1) : (float)i; }
static inline float cd_mod_pi(float x){ const float two_pi=6.2831853071795864769f; const float pi=3.14159265358979323846f; while(x>pi)x-=two_pi; while(x<-pi)x+=two_pi; return x; }
static inline float cd_sin(float x){
    const float pi=3.14159265358979323846f,half_pi=1.57079632679489661923f;
    x=cd_mod_pi(x);
    /* Reduce to [-pi/2, pi/2] before the polynomial.  The former 7th-order
       Taylor series ran directly to +/-pi (sin(pi) ~= 0.075), which made a
       spiral visibly wobble at quadrant boundaries. */
    if(x>half_pi)x=pi-x; else if(x<-half_pi)x=-pi-x;
    float x2=x*x;
    return x*(1.0f+x2*(-1.0f/6.0f+x2*(1.0f/120.0f+x2*(-1.0f/5040.0f+x2*(1.0f/362880.0f+x2*(-1.0f/39916800.0f))))));
}
static inline float cd_cos(float x){ return cd_sin(x+1.57079632679489661923f); }
static inline float cd_sqrt(float x){
    if(x<=0.0f)return 0.0f;
    /* IEEE-754 exponent seed + three Newton steps.  The previous seed used
       g=x and only seven iterations: on pixel-space distances (4K masks) it
       was still hundreds of pixels off, which distorted Mouse/Bites and could
       destabilise portal geometry. */
    union { float f; uint32_t i; } u; u.f=x;
    u.i=(u.i>>1)+0x1FC00000u;
    float g=u.f;
    g=0.5f*(g+x/g); g=0.5f*(g+x/g); g=0.5f*(g+x/g);
    return g;
}
static inline float cd_atan(float z){ float a=cd_abs(z); float s=a>1.0f?1.0f/a:a; float r=s*(0.97239411f - 0.19194795f*s*s); if(a>1.0f)r=1.57079632679f-r; return z<0.0f?-r:r; }
static inline float cd_atan2(float y,float x){ if(x>0.0f)return cd_atan(y/x); if(x<0.0f)return (y>=0.0f?3.14159265359f:-3.14159265359f)+cd_atan(y/x); if(y>0.0f)return 1.57079632679f; if(y<0.0f)return -1.57079632679f; return 0.0f; }
static inline uint32_t cd_hash32(uint32_t v){ v^=v>>16; v*=0x7FEB352Du; v^=v>>15; v*=0x846CA68Bu; v^=v>>16; return v; }
static inline float cd_smoother(float p){ p=cd_clamp(p,0.0f,1.0f); return p*p*p*(p*(p*6.0f-15.0f)+10.0f); }
static inline float cd_exp2(float x){
    x=cd_clamp(x,-8.0f,8.0f); int whole=(int)cd_floorf(x); float f=x-(float)whole;
    /* Fifth-order exp(f*ln(2)); sufficient for colour grading and CRT-free. */
    const float l=0.69314718056f; float z=f*l;
    float e=1.0f+z*(1.0f+z*(0.5f+z*(0.16666667f+z*(0.04166667f+z*0.00833333f))));
    if(whole>=0){while(whole--)e*=2.0f;}else{while(whole++)e*=0.5f;} return e;
}

CD_EXPORT uint32_t cutdeck_transition_abi(){ return 8u; }

CD_EXPORT void cutdeck_blend_rgba(const uint8_t* a,const uint8_t* b,const uint8_t* mask,uint8_t* out,uint64_t count){
    if(!a||!b||!mask||!out)return;
    for(uint64_t i=0;i<count;i++){
        uint32_t m=mask[i], inv=255u-m; uint64_t o=i*4u;
        for(int c=0;c<4;c++) out[o+c]=(uint8_t)((a[o+c]*inv+b[o+c]*m+127u)/255u);
    }
}

CD_EXPORT int cutdeck_alpha_over_rgba(const uint8_t* base,const uint8_t* overlay,uint8_t* out,uint32_t w,uint32_t h){
    if(!base||!overlay||!out||!w||!h)return 0;
    uint64_t n=(uint64_t)w*h;
    for(uint64_t i=0;i<n;i++){
        uint64_t o=i*4u;
        uint32_t sa=overlay[o+3], da=base[o+3];
        uint32_t inv=255u-sa;
        uint32_t oa=sa + (da*inv+127u)/255u;
        if(!oa){out[o]=out[o+1]=out[o+2]=out[o+3]=0;continue;}
        for(int c=0;c<3;c++){
            uint64_t prem=(uint64_t)overlay[o+c]*sa*255u + (uint64_t)base[o+c]*da*inv;
            out[o+c]=(uint8_t)((prem + ((uint64_t)oa*255u)/2u)/((uint64_t)oa*255u));
        }
        out[o+3]=(uint8_t)oa;
    }
    return 1;
}

CD_EXPORT int cutdeck_blend_mode_rgba(const uint8_t* a,const uint8_t* b,const uint8_t* mask,uint8_t* out,uint32_t w,uint32_t h,uint32_t mode){
    if(!a||!b||!mask||!out||!w||!h)return 0; uint64_t n=(uint64_t)w*h;
    for(uint64_t i=0;i<n;i++){
        float m=mask[i]/255.0f; uint64_t o=i*4u; float ba=b[o+3]/255.0f; float alpha=m*ba;
        for(int c=0;c<3;c++){
            float av=a[o+c]/255.0f,bv=b[o+c]/255.0f,e=bv;
            if(mode==1)e=av*bv; else if(mode==2)e=1.0f-(1.0f-av)*(1.0f-bv); else if(mode==3)e=cd_min(1.0f,av+bv); else if(mode==4)e=av<=0.5f?2.0f*av*bv:1.0f-2.0f*(1.0f-av)*(1.0f-bv);
            out[o+c]=cd_u8((av*(1.0f-alpha)+e*alpha)*255.0f);
        }
        float aa=a[o+3]/255.0f; out[o+3]=cd_u8((aa+alpha*(1.0f-aa))*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_solid_rgba(uint8_t* out,uint32_t w,uint32_t h,uint8_t r,uint8_t g,uint8_t b,uint8_t a){
    if(!out||!w||!h)return 0; uint64_t n=(uint64_t)w*h; for(uint64_t i=0;i<n;i++){uint64_t o=i*4u;out[o]=r;out[o+1]=g;out[o+2]=b;out[o+3]=a;} return 1;
}

CD_EXPORT int cutdeck_mask_linear(uint8_t* out,uint32_t w,uint32_t h,float progress,float feather,uint32_t direction){
    if(!out||!w||!h)return 0; feather=cd_max(0.001f,feather); progress=cd_clamp(progress,0.0f,1.0f);
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float xn=((float)x+0.5f)/(float)w, yn=((float)y+0.5f)/(float)h, c=xn;
        if(direction==1)c=1.0f-xn; else if(direction==2)c=1.0f-yn; else if(direction==3)c=yn;
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp((progress-c)/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mask_circle(uint8_t* out,uint32_t w,uint32_t h,float cx,float cy,float radius,float feather){
    if(!out||!w||!h)return 0; feather=cd_max(0.001f,feather);
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float xn=((float)x+0.5f)/(float)w,yn=((float)y+0.5f)/(float)h; float dx=xn-cx,dy=yn-cy; float d=cd_sqrt(dx*dx+dy*dy);
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp((radius-d)/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mask_noise(uint8_t* out,uint32_t w,uint32_t h,float threshold,float feather,uint32_t octaves,uint32_t seed){
    if(!out||!w||!h)return 0; feather=cd_max(0.001f,feather); octaves=octaves<1?1:(octaves>6?6:octaves);
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float sum=0.0f,weight=0.0f,amp=1.0f; uint32_t scale=1;
        for(uint32_t o=0;o<octaves;o++){ uint32_t sx=x/scale,sy=y/scale; uint32_t v=cd_hash32(sx*0x1F123BB5u ^ sy*0x9E3779B9u ^ seed ^ (o*0xA511E9B3u)); sum += ((v&0xFFFFu)/65535.0f)*amp; weight+=amp; amp*=0.55f; scale*=2u; }
        float n=sum/cd_max(weight,0.0001f); out[(uint64_t)y*w+x]=cd_u8(cd_clamp((threshold-n)/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mask_sectors(uint8_t* out,uint32_t w,uint32_t h,float progress,float cx,float cy,uint32_t sectors,float stagger,float feather,float rotation){
    if(!out||!w||!h)return 0; const float pi=3.14159265358979323846f,two_pi=6.2831853071795864769f;
    progress=cd_clamp(progress,0.0f,1.0f); sectors=sectors<2?2:(sectors>64?64:sectors);
    stagger=cd_clamp(stagger,0.0f,0.9f); feather=cd_max(0.001f,feather);
    float farx=cd_max(cx,1.0f-cx),fary=cd_max(cy,1.0f-cy),maxr=cd_sqrt(farx*farx+fary*fary);
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float dx=((float)x+0.5f)/(float)w-cx,dy=((float)y+0.5f)/(float)h-cy;
        float angle=cd_atan2(dy,dx)+rotation*pi/180.0f; while(angle<0.0f)angle+=two_pi; while(angle>=two_pi)angle-=two_pi;
        uint32_t sector=(uint32_t)(angle/two_pi*(float)sectors); if(sector>=sectors)sector=sectors-1;
        /* Alternating from the first/last wedge avoids a slow one-way fan. */
        uint32_t rank=(sector&1u)?(sectors-1u-sector/2u):(sector/2u);
        float phase=(float)rank/(float)(sectors-1u); float local=cd_clamp((progress-phase*stagger)/cd_max(0.001f,1.0f-stagger),0.0f,1.0f);
        float radius=cd_sqrt(dx*dx+dy*dy),reveal=local*(maxr+feather)-feather*0.5f;
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp((reveal-radius)/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mask_tiles(uint8_t* out,uint32_t w,uint32_t h,float progress,uint32_t columns,uint32_t rows,float stagger,float feather,uint32_t order,uint32_t seed){
    if(!out||!w||!h)return 0; progress=cd_clamp(progress,0.0f,1.0f); columns=columns<1?1:(columns>32?32:columns); rows=rows<1?1:(rows>32?32:rows);
    stagger=cd_clamp(stagger,0.0f,0.9f); feather=cd_max(0.001f,feather); uint32_t total=columns*rows;
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float gx=((float)x+0.5f)/(float)w*(float)columns,gy=((float)y+0.5f)/(float)h*(float)rows;
        uint32_t tx=(uint32_t)cd_clampi((int)gx,0,(int)columns-1),ty=(uint32_t)cd_clampi((int)gy,0,(int)rows-1),index=ty*columns+tx,rank=index;
        if(order==1u)rank=((tx+ty)&1u)*(total/2u)+index/2u;
        else if(order==2u)rank=cd_hash32(index^seed)%total;
        float phase=total>1?(float)rank/(float)(total-1u):0.0f;
        float local=cd_clamp((progress-phase*stagger)/cd_max(0.001f,1.0f-stagger),0.0f,1.0f);
        float lx=gx-cd_floorf(gx)-0.5f,ly=gy-cd_floorf(gy)-0.5f,metric=cd_max(cd_abs(lx),cd_abs(ly))*2.0f;
        float reveal=local*(1.0f+feather)-feather*0.5f;
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp((reveal-metric)/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mask_luma_noise(uint8_t* out,uint32_t w,uint32_t h,float progress,float feather,uint32_t octaves,uint32_t seed,float contrast,uint32_t invert){
    if(!out||!w||!h)return 0; progress=cd_clamp(progress,0.0f,1.0f); feather=cd_max(0.001f,feather); octaves=octaves<1?1:(octaves>6?6:octaves); contrast=cd_clamp(contrast,0.1f,4.0f);
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float sum=0.0f,weight=0.0f,amp=1.0f; uint32_t scale=64u;
        for(uint32_t o=0;o<octaves;o++){
            uint32_t cell=scale?scale:1u,sx=x/cell,sy=y/cell;
            uint32_t v=cd_hash32(sx*0x1F123BB5u ^ sy*0x9E3779B9u ^ seed ^ (o*0xA511E9B3u));
            sum+=((v&0xFFFFu)/65535.0f)*amp;weight+=amp;amp*=0.55f;scale=scale>1u?scale/2u:1u;
        }
        float n=sum/cd_max(weight,0.0001f); n=cd_clamp((n-0.5f)*contrast+0.5f,0.0f,1.0f); if(invert)n=1.0f-n;
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp((progress-n)/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mask_film_luma(uint8_t* out,uint32_t w,uint32_t h,float progress,float feather,float scale,float contrast,uint32_t seed,uint32_t invert){
    if(!out||!w||!h)return 0;const float pi=3.14159265358979323846f,two_pi=6.2831853071795864769f;
    progress=cd_clamp(progress,0.0f,1.0f);feather=cd_max(0.001f,feather);scale=cd_clamp(scale,0.5f,12.0f);contrast=cd_clamp(contrast,0.1f,4.0f);float phase=(float)(seed&2047u)/2047.0f*two_pi,freq=scale*pi;
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float xn=((float)x+0.5f)/(float)w,yn=((float)y+0.5f)/(float)h;
        float n=0.5f+0.18f*cd_sin(xn*freq+0.75f*cd_sin(yn*freq*0.70f+phase))+0.14f*cd_sin(yn*freq*1.47f-phase*0.60f)+0.10f*cd_sin((xn+yn)*freq*2.13f+phase*1.30f)+0.06f*cd_sin((xn-yn)*freq*3.71f-phase*0.35f);
        n=cd_clamp((n-0.5f)*contrast+0.5f,0.0f,1.0f);if(invert)n=1.0f-n;
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp((progress-n)/feather+0.5f,0.0f,1.0f)*255.0f);
    }return 1;
}

CD_EXPORT int cutdeck_mask_split_half(uint8_t* out,uint32_t w,uint32_t h,float progress,float feather,uint32_t side){
    if(!out||!w||!h)return 0; progress=cd_smoother(progress); feather=cd_max(0.001f,feather);
    float boundary=side?0.5f*(1.0f+progress):0.5f*(1.0f-progress);
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float xn=((float)x+0.5f)/(float)w; float value=side?(xn-boundary):(boundary-xn);
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp(value/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mask_radial_wipe(uint8_t* out,uint32_t w,uint32_t h,float progress,float cx,float cy,float rotation,float feather,uint32_t clockwise){
    if(!out||!w||!h)return 0; const float pi=3.14159265358979323846f,two_pi=6.2831853071795864769f;
    progress=cd_clamp(progress,0.0f,1.0f); feather=cd_max(0.001f,feather); float start=rotation*pi/180.0f;
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float xn=((float)x+0.5f)/(float)w,yn=((float)y+0.5f)/(float)h;
        float angle=cd_atan2(yn-cy,xn-cx)-start; while(angle<0.0f)angle+=two_pi;while(angle>=two_pi)angle-=two_pi;
        float phase=angle/two_pi;if(!clockwise){phase=1.0f-phase;if(phase>=1.0f)phase=0.0f;}
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp((progress-phase)/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mask_panel_flip(uint8_t* out,uint32_t w,uint32_t h,float progress,uint32_t panels,float stagger,float feather,uint32_t reverse){
    if(!out||!w||!h)return 0; progress=cd_clamp(progress,0.0f,1.0f);panels=panels<2?2:(panels>24?24:panels);stagger=cd_clamp(stagger,0.0f,0.85f);feather=cd_max(0.001f,feather);
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float xn=((float)x+0.5f)/(float)w,gx=xn*(float)panels;uint32_t panel=(uint32_t)cd_clampi((int)gx,0,(int)panels-1);uint32_t rank=reverse?(panels-1u-panel):panel;
        float phase=(float)rank/(float)(panels-1u);float local=cd_clamp((progress-phase*stagger)/cd_max(0.001f,1.0f-stagger),0.0f,1.0f);float metric=cd_abs((gx-cd_floorf(gx))-0.5f)*2.0f;
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp((local-metric)/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mask_diagonal(uint8_t* out,uint32_t w,uint32_t h,float progress,uint32_t bands,float stagger,float feather,uint32_t backslash){
    if(!out||!w||!h)return 0;progress=cd_clamp(progress,0.0f,1.0f);bands=bands<2?2:(bands>24?24:bands);stagger=cd_clamp(stagger,0.0f,0.85f);feather=cd_max(0.001f,feather);
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float xn=((float)x+0.5f)/(float)w,yn=((float)y+0.5f)/(float)h;float sweep=backslash?(xn+1.0f-yn)*0.5f:(xn+yn)*0.5f;float stripe=backslash?(xn+yn)*0.5f:(xn-yn+1.0f)*0.5f;
        uint32_t band=(uint32_t)cd_clampi((int)(stripe*bands),0,(int)bands-1);float phase=(float)band/(float)(bands-1u);float local=cd_clamp((progress-phase*stagger)/cd_max(0.001f,1.0f-stagger),0.0f,1.0f);
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp((local-sweep)/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mouse_bite_mask(uint8_t* out,uint32_t w,uint32_t h,float progress,uint32_t seed){
    if(!out||!w||!h)return 0;
    const float pi=3.14159265358979323846f;
    progress=cd_clamp(progress,0.0f,1.0f);
    uint64_t count_px=(uint64_t)w*h;
    for(uint64_t i=0;i<count_px;i++)out[i]=0;
    if(progress<=0.0f)return 1;
    if(progress>=1.0f){for(uint64_t i=0;i<count_px;i++)out[i]=255;return 1;}
    const uint32_t count=13u;
    const float minwh=(float)(w<h?w:h);
    const float feather=cd_max(1.0f,minwh*0.018f);
    const float diagonal=cd_sqrt((float)w*(float)w+(float)h*(float)h);
    const float finish=cd_clamp((progress-0.68f)/0.32f,0.0f,1.0f);
    const float finish2=finish*finish;
    for(uint32_t index=0;index<count;index++){
        float phase=(float)index/(float)(count-1u);
        float activation=0.04f+phase*0.66f;
        float local=cd_clamp((progress-activation)/0.105f,0.0f,1.0f);
        uint32_t r0=cd_hash32((seed^0x4D4F5553u)^(index*0x9E3779B9u));
        uint32_t r1=cd_hash32(r0^0xA511E9B3u);
        float jitter=((r0&0xFFFFu)/65535.0f-0.5f)*0.08f;
        float cx=(1.02f-0.94f*phase)*(float)w;
        float cy=(0.50f+0.16f*cd_sin(phase*4.2f*pi)+jitter)*(float)h;
        float base=minwh*(0.095f+0.035f*((r1&0xFFFFu)/65535.0f));
        float expansion=diagonal*(0.70f+0.08f*(((r1>>16)&0xFFFFu)/65535.0f));
        float radius=base*local+expansion*finish2;
        if(radius<=0.001f)continue;
        float far0=cd_sqrt(cx*cx+cy*cy);
        float far1=cd_sqrt(((float)w-cx)*((float)w-cx)+cy*cy);
        float far2=cd_sqrt(cx*cx+((float)h-cy)*((float)h-cy));
        float far3=cd_sqrt(((float)w-cx)*((float)w-cx)+((float)h-cy)*((float)h-cy));
        float far=cd_max(cd_max(far0,far1),cd_max(far2,far3));
        if(radius-feather*0.5f>=far){for(uint64_t i=0;i<count_px;i++)out[i]=255;return 1;}
        int x0=cd_clampi((int)(cx-radius-feather-1.0f),0,(int)w-1);
        int x1=cd_clampi((int)(cx+radius+feather+1.0f),0,(int)w-1);
        int y0=cd_clampi((int)(cy-radius-feather-1.0f),0,(int)h-1);
        int y1=cd_clampi((int)(cy+radius+feather+1.0f),0,(int)h-1);
        float inner=cd_max(0.0f,radius-feather*0.5f), outer=radius+feather*0.5f;
        float inner2=inner*inner, outer2=outer*outer;
        for(int y=y0;y<=y1;y++)for(int x=x0;x<=x1;x++){
            float dx=((float)x+0.5f)-cx,dy=((float)y+0.5f)-cy,d2=dx*dx+dy*dy;
            uint8_t v=0;
            if(d2<=inner2)v=255;
            else if(d2<outer2){
                float dist=cd_sqrt(d2);
                v=cd_u8(cd_clamp((radius-dist)/feather+0.5f,0.0f,1.0f)*255.0f);
            }
            if(v){uint64_t o=(uint64_t)y*w+(uint32_t)x;if(v>out[o])out[o]=v;}
        }
    }
    return 1;
}


CD_EXPORT int cutdeck_mask_iris(uint8_t* out,uint32_t w,uint32_t h,float progress,float cx,float cy,float feather){
    if(!out||!w||!h)return 0; progress=cd_clamp(progress,0.0f,1.0f); feather=cd_max(0.001f,feather);
    /* Six-blade aperture metric.  It is intentionally algebraic (no heap,
       no trig table) so the same mask is deterministic on CPU and WARP. */
    float radius=progress*0.88f;
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float dx=(((float)x+0.5f)/(float)w)-cx;
        float dy=(((float)y+0.5f)/(float)h)-cy;
        float ax=cd_abs(dx), ay=cd_abs(dy);
        float m1=ax;
        float m2=0.5f*ax+0.86602540378f*ay;
        float metric=cd_max(m1,m2);
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp((radius-metric)/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mask_bands(uint8_t* out,uint32_t w,uint32_t h,float progress,float feather,uint32_t direction,uint32_t complexity,float stagger){
    if(!out||!w||!h)return 0; progress=cd_clamp(progress,0.0f,1.0f); feather=cd_max(0.001f,feather); complexity=complexity<3?3:(complexity>32?32:complexity); stagger=cd_clamp(stagger,0.0f,0.95f);
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float xn=((float)x+0.5f)/(float)w,yn=((float)y+0.5f)/(float)h;
        float c=xn,cross=yn;
        if(direction==1){c=1.0f-xn;cross=yn;} else if(direction==2){c=1.0f-yn;cross=xn;} else if(direction==3){c=yn;cross=xn;}
        uint32_t band=(uint32_t)cd_clampi((int)(cross*complexity),0,(int)complexity-1);
        float phase=(float)(band%3u)/2.0f;
        float local=cd_clamp(progress*(1.0f+stagger*0.35f)-phase*stagger*0.35f,0.0f,1.0f);
        out[(uint64_t)y*w+x]=cd_u8(cd_clamp((local-c)/feather+0.5f,0.0f,1.0f)*255.0f);
    } return 1;
}

CD_EXPORT int cutdeck_mask_bites(uint8_t* out,uint32_t w,uint32_t h,float progress,float feather,uint32_t direction,uint32_t complexity,float intensity,uint32_t seed){
    if(!out||!w||!h)return 0;
    progress=cd_clamp(progress,0.0f,1.0f);
    intensity=cd_clamp(intensity,0.1f,1.0f);
    complexity=complexity<4?4:(complexity>18?18:complexity);
    uint64_t count_px=(uint64_t)w*h;
    for(uint64_t i=0;i<count_px;i++)out[i]=0;
    if(progress<=0.0f)return 1;
    if(progress>=1.0f){for(uint64_t i=0;i<count_px;i++)out[i]=255;return 1;}
    const float finish_at=0.72f;
    const float minwh=(float)(w<h?w:h);
    const float diagonal=cd_sqrt((float)w*(float)w+(float)h*(float)h);
    /* Keep the old Transition Studio softness semantics. The caller supplies
       normalized feather, convert it to the pixel-space matte softness. */
    float feather_px=cd_max(1.0f,feather*minwh);
    float finish=cd_clamp((progress-finish_at)/(1.0f-finish_at),0.0f,1.0f);
    float expansion=diagonal*0.74f*finish*finish;
    for(uint32_t index=0;index<complexity;index++){
        float phase=(float)index/(float)(complexity-1u);
        float activation=phase*finish_at*0.82f;
        float along=0.08f+0.82f*phase;
        uint32_t r0=cd_hash32(seed^(index*0x9E3779B9u)^0xB17E5u);
        uint32_t r1=cd_hash32(r0^0xA511E9B3u);
        float across=0.08f+0.84f*((r0&0xFFFFu)/65535.0f);
        float cx=0.5f*(float)w,cy=0.5f*(float)h;
        if(direction==1u){cx=(float)w*along;cy=(float)h*across;}       /* left */
        else if(direction==2u){cx=(float)w*across;cy=(float)h*along;}   /* up */
        else if(direction==3u){cx=(float)w*across;cy=(float)h*(1.0f-along);} /* down */
        else {cx=(float)w*(1.0f-along);cy=(float)h*across;}             /* right */
        float denom=cd_max(0.08f,finish_at-activation);
        float local=cd_clamp((progress-activation)/denom,0.0f,1.0f);
        float random_radius=(r1&0xFFFFu)/65535.0f;
        float base=minwh*(0.055f+0.075f*random_radius)*(0.65f+0.75f*intensity);
        float radius=cd_max(base*local,expansion);
        if(radius<=0.001f)continue;
        float far0=cd_sqrt(cx*cx+cy*cy);
        float far1=cd_sqrt(((float)w-cx)*((float)w-cx)+cy*cy);
        float far2=cd_sqrt(cx*cx+((float)h-cy)*((float)h-cy));
        float far3=cd_sqrt(((float)w-cx)*((float)w-cx)+((float)h-cy)*((float)h-cy));
        float far=cd_max(cd_max(far0,far1),cd_max(far2,far3));
        if(radius-feather_px*0.5f>=far){for(uint64_t i=0;i<count_px;i++)out[i]=255;return 1;}
        int x0=cd_clampi((int)(cx-radius-feather_px-1.0f),0,(int)w-1);
        int x1=cd_clampi((int)(cx+radius+feather_px+1.0f),0,(int)w-1);
        int y0=cd_clampi((int)(cy-radius-feather_px-1.0f),0,(int)h-1);
        int y1=cd_clampi((int)(cy+radius+feather_px+1.0f),0,(int)h-1);
        float inner=cd_max(0.0f,radius-feather_px*0.5f), outer=radius+feather_px*0.5f;
        float inner2=inner*inner, outer2=outer*outer;
        for(int y=y0;y<=y1;y++)for(int x=x0;x<=x1;x++){
            float dx=((float)x+0.5f)-cx,dy=((float)y+0.5f)-cy,d2=dx*dx+dy*dy;
            uint8_t v=0;
            if(d2<=inner2)v=255;
            else if(d2<outer2){
                float dist=cd_sqrt(d2);
                v=cd_u8(cd_clamp((radius-dist)/feather_px+0.5f,0.0f,1.0f)*255.0f);
            }
            if(v){uint64_t o=(uint64_t)y*w+(uint32_t)x;if(v>out[o])out[o]=v;}
        }
    }
    return 1;
}


static inline void cd_sample_bilinear(const uint8_t* src,uint32_t w,uint32_t h,float x,float y,uint8_t* p){
    x=cd_clamp(x,0.0f,(float)(w-1)); y=cd_clamp(y,0.0f,(float)(h-1)); int x0=(int)cd_floorf(x),y0=(int)cd_floorf(y); int x1=cd_clampi(x0+1,0,(int)w-1),y1=cd_clampi(y0+1,0,(int)h-1); float fx=x-x0,fy=y-y0;
    for(int c=0;c<4;c++){ float a=src[((uint64_t)y0*w+x0)*4+c]*(1.0f-fx)+src[((uint64_t)y0*w+x1)*4+c]*fx; float b=src[((uint64_t)y1*w+x0)*4+c]*(1.0f-fx)+src[((uint64_t)y1*w+x1)*4+c]*fx; p[c]=cd_u8(a*(1.0f-fy)+b*fy); }
}

static inline float cd_mirror_coordinate(float value,float maximum){
    if(maximum<=0.0f)return 0.0f; float period=maximum*2.0f;
    while(value<0.0f)value+=period; while(value>period)value-=period;
    return value>maximum?period-value:value;
}
static inline void cd_sample_bilinear_mode(const uint8_t* src,uint32_t w,uint32_t h,float x,float y,uint32_t border,uint8_t* p){
    if(border==1u){x=cd_mirror_coordinate(x,(float)(w-1));y=cd_mirror_coordinate(y,(float)(h-1));}
    cd_sample_bilinear(src,w,h,x,y,p);
}

static inline void cd_sample_linear_x(const uint8_t* src,uint32_t w,uint32_t h,float x,uint32_t y,uint32_t border,uint8_t* p){
    if(border==1u)x=cd_mirror_coordinate(x,(float)(w-1));
    x=cd_clamp(x,0.0f,(float)(w-1)); y=(uint32_t)cd_clampi((int)y,0,(int)h-1);
    int x0=(int)cd_floorf(x),x1=cd_clampi(x0+1,0,(int)w-1); float fx=x-x0;
    uint64_t a=((uint64_t)y*w+(uint32_t)x0)*4u,b=((uint64_t)y*w+(uint32_t)x1)*4u;
    for(int c=0;c<4;c++)p[c]=cd_u8(src[a+c]*(1.0f-fx)+src[b+c]*fx);
}
static inline void cd_sample_linear_y(const uint8_t* src,uint32_t w,uint32_t h,uint32_t x,float y,uint32_t border,uint8_t* p){
    if(border==1u)y=cd_mirror_coordinate(y,(float)(h-1));
    y=cd_clamp(y,0.0f,(float)(h-1)); x=(uint32_t)cd_clampi((int)x,0,(int)w-1);
    int y0=(int)cd_floorf(y),y1=cd_clampi(y0+1,0,(int)h-1); float fy=y-y0;
    uint64_t a=((uint64_t)(uint32_t)y0*w+x)*4u,b=((uint64_t)(uint32_t)y1*w+x)*4u;
    for(int c=0;c<4;c++)p[c]=cd_u8(src[a+c]*(1.0f-fy)+src[b+c]*fy);
}

CD_EXPORT int cutdeck_transform_rgba(const uint8_t* src,uint8_t* out,uint32_t w,uint32_t h,float angle,float scale,float tx,float ty){
    if(!src||!out||!w||!h||scale<=0.001f)return 0; const float pi=3.14159265358979323846f; float r=-angle*pi/180.0f,c=cd_cos(r)/scale,s=cd_sin(r)/scale; float cx=(w-1)*0.5f+tx,cy=(h-1)*0.5f+ty,ocx=(w-1)*0.5f,ocy=(h-1)*0.5f;
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){ float dx=x-cx,dy=y-cy,sx=c*dx-s*dy+ocx,sy=s*dx+c*dy+ocy; cd_sample_bilinear(src,w,h,sx,sy,&out[((uint64_t)y*w+x)*4]); } return 1;
}

CD_EXPORT int cutdeck_transform_rgba_ex(const uint8_t* src,uint8_t* out,uint32_t w,uint32_t h,float angle,float scale,float tx,float ty,uint32_t border,uint32_t auto_overscan){
    if(!src||!out||!w||!h||scale<=0.001f)return 0; const float pi=3.14159265358979323846f;
    float radians=angle*pi/180.0f,ac=cd_abs(cd_cos(radians)),as=cd_abs(cd_sin(radians));
    if(auto_overscan){
        float cover_x=ac+((float)h/(float)w)*as+2.0f*cd_abs(tx)/(float)w;
        float cover_y=ac+((float)w/(float)h)*as+2.0f*cd_abs(ty)/(float)h;
        scale=cd_max(scale,cd_max(cover_x,cover_y));
    }
    float r=-radians,c=cd_cos(r)/scale,s=cd_sin(r)/scale; float cx=(w-1)*0.5f+tx,cy=(h-1)*0.5f+ty,ocx=(w-1)*0.5f,ocy=(h-1)*0.5f;
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float dx=x-cx,dy=y-cy,sx=c*dx-s*dy+ocx,sy=s*dx+c*dy+ocy;
        cd_sample_bilinear_mode(src,w,h,sx,sy,border,&out[((uint64_t)y*w+x)*4]);
    } return 1;
}

CD_EXPORT int cutdeck_directional_blur_rgba(const uint8_t* src,uint8_t* out,uint32_t w,uint32_t h,float radius,float angle,uint32_t samples,uint32_t border){
    if(!src||!out||!w||!h)return 0; radius=cd_clamp(radius,0.0f,96.0f); samples=samples<3?3:(samples>24?24:samples); if(!(samples&1u))samples++;
    if(radius<0.01f){for(uint64_t i=0;i<(uint64_t)w*h*4;i++)out[i]=src[i];return 1;}
    const float pi=3.14159265358979323846f; float dx=cd_cos(angle*pi/180.0f)*radius,dy=cd_sin(angle*pi/180.0f)*radius;
    bool horizontal=cd_abs(dy)<0.0001f,vertical=cd_abs(dx)<0.0001f;
    /* Horizontal and vertical motion blurs dominate the CutDeck catalogue.
       Use a contiguous sliding box over the same +/-radius/2 footprint instead
       of 7-15 bilinear taps per pixel. The visual result is smoother and the
       cost becomes O(width*height), independent of the authored sample count. */
    if(horizontal){
        int r=cd_clampi((int)(cd_abs(dx)*0.5f+0.5f),1,48); uint32_t count=(uint32_t)(2*r+1);
        for(uint32_t y=0;y<h;y++){
            uint64_t sums[4]={0,0,0,0};
            for(int k=-r;k<=r;k++){
                int ix=k;
                if(border==1u){float m=cd_mirror_coordinate((float)ix,(float)(w-1));ix=(int)(m+0.5f);}else ix=cd_clampi(ix,0,(int)w-1);
                uint64_t o=((uint64_t)y*w+(uint32_t)ix)*4u;for(int c=0;c<4;c++)sums[c]+=src[o+c];
            }
            for(uint32_t x=0;x<w;x++){
                uint64_t o=((uint64_t)y*w+x)*4u;for(int c=0;c<4;c++)out[o+c]=(uint8_t)((sums[c]+count/2u)/count);
                if(x+1u<w){
                    int rem=(int)x-r,add=(int)x+r+1;
                    if(border==1u){rem=(int)(cd_mirror_coordinate((float)rem,(float)(w-1))+0.5f);add=(int)(cd_mirror_coordinate((float)add,(float)(w-1))+0.5f);}else{rem=cd_clampi(rem,0,(int)w-1);add=cd_clampi(add,0,(int)w-1);}
                    uint64_t ro=((uint64_t)y*w+(uint32_t)rem)*4u,ao=((uint64_t)y*w+(uint32_t)add)*4u;for(int c=0;c<4;c++){sums[c]-=src[ro+c];sums[c]+=src[ao+c];}
                }
            }
        }
        return 1;
    }
    if(vertical){
        int r=cd_clampi((int)(cd_abs(dy)*0.5f+0.5f),1,48); uint32_t count=(uint32_t)(2*r+1);
        for(uint32_t x=0;x<w;x++){
            uint64_t sums[4]={0,0,0,0};
            for(int k=-r;k<=r;k++){
                int iy=k;
                if(border==1u){float m=cd_mirror_coordinate((float)iy,(float)(h-1));iy=(int)(m+0.5f);}else iy=cd_clampi(iy,0,(int)h-1);
                uint64_t o=((uint64_t)(uint32_t)iy*w+x)*4u;for(int c=0;c<4;c++)sums[c]+=src[o+c];
            }
            for(uint32_t y=0;y<h;y++){
                uint64_t o=((uint64_t)y*w+x)*4u;for(int c=0;c<4;c++)out[o+c]=(uint8_t)((sums[c]+count/2u)/count);
                if(y+1u<h){
                    int rem=(int)y-r,add=(int)y+r+1;
                    if(border==1u){rem=(int)(cd_mirror_coordinate((float)rem,(float)(h-1))+0.5f);add=(int)(cd_mirror_coordinate((float)add,(float)(h-1))+0.5f);}else{rem=cd_clampi(rem,0,(int)h-1);add=cd_clampi(add,0,(int)h-1);}
                    uint64_t ro=((uint64_t)(uint32_t)rem*w+x)*4u,ao=((uint64_t)(uint32_t)add*w+x)*4u;for(int c=0;c<4;c++){sums[c]-=src[ro+c];sums[c]+=src[ao+c];}
                }
            }
        }
        return 1;
    }
    float offset_x[25],offset_y[25];
    for(uint32_t i=0;i<samples;i++){float t=samples>1?(float)i/(float)(samples-1u)-0.5f:0.0f;offset_x[i]=dx*t;offset_y[i]=dy*t;}
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        uint32_t sums[4]={0,0,0,0};
        for(uint32_t i=0;i<samples;i++){uint8_t p[4];cd_sample_bilinear_mode(src,w,h,(float)x+offset_x[i],(float)y+offset_y[i],border,p);for(int c=0;c<4;c++)sums[c]+=p[c];}
        uint64_t o=((uint64_t)y*w+x)*4;for(int c=0;c<4;c++)out[o+c]=(uint8_t)((sums[c]+samples/2u)/samples);
    } return 1;
}

CD_EXPORT int cutdeck_directional_blur_rgba_fast(const uint8_t* src,uint8_t* scratch,uint8_t* out,uint32_t w,uint32_t h,float radius,float angle,uint32_t samples,uint32_t border){
    if(!src||!scratch||!out||!w||!h)return 0;
    uint64_t pixels=(uint64_t)w*h;uint32_t downsample=1u;
    if(radius>=12.0f){
        if(pixels>=3840ull*2160ull)downsample=6u;
        else if(pixels>=1920ull*1080ull)downsample=3u;
        else if(pixels>=1280ull*720ull)downsample=2u;
    }
    if(downsample>=2u){
        uint32_t sw=(w+downsample-1u)/downsample,sh=(h+downsample-1u)/downsample;
        uint64_t small_bytes=(uint64_t)sw*sh*4u,full_bytes=(uint64_t)w*h*4u;
        if(small_bytes*2u<=full_bytes){
            uint8_t* low=scratch;uint8_t* blurred=scratch+small_bytes;
            for(uint32_t sy=0;sy<sh;sy++)for(uint32_t sx=0;sx<sw;sx++){
                uint32_t x=cd_clampi((int)(sx*downsample+downsample/2u),0,(int)w-1),y=cd_clampi((int)(sy*downsample+downsample/2u),0,(int)h-1);
                uint64_t a=((uint64_t)y*w+x)*4u,b=((uint64_t)sy*sw+sx)*4u;
                low[b]=src[a];low[b+1]=src[a+1];low[b+2]=src[a+2];low[b+3]=src[a+3];
            }
            if(!cutdeck_directional_blur_rgba(low,blurred,sw,sh,radius/(float)downsample,angle,samples,border))return 0;
            for(uint32_t y=0;y<h;y++){
                uint32_t sy=cd_clampi((int)(y/downsample),0,(int)sh-1);
                for(uint32_t x=0;x<w;x++){
                    uint32_t sx=cd_clampi((int)(x/downsample),0,(int)sw-1);uint64_t a=((uint64_t)sy*sw+sx)*4u,b=((uint64_t)y*w+x)*4u;
                    out[b]=blurred[a];out[b+1]=blurred[a+1];out[b+2]=blurred[a+2];out[b+3]=blurred[a+3];
                }
            }
            return 1;
        }
    }
    const float pi=3.14159265358979323846f;float dx=cd_cos(angle*pi/180.0f)*radius,dy=cd_sin(angle*pi/180.0f)*radius;
    if(cd_abs(dx)>=0.0001f || cd_abs(dy)<0.0001f)return cutdeck_directional_blur_rgba(src,out,w,h,radius,angle,samples,border);
    int r=cd_clampi((int)(cd_abs(dy)*0.5f+0.5f),1,48);uint32_t count=(uint32_t)(2*r+1);
    /* Transpose once so every vertical source read is contiguous. The final
       writes are strided but write-combining is considerably cheaper than the
       former strided read/modify loop on 1080p/4K frames. */
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        uint64_t a=((uint64_t)y*w+x)*4u,b=((uint64_t)x*h+y)*4u;
        scratch[b]=src[a];scratch[b+1]=src[a+1];scratch[b+2]=src[a+2];scratch[b+3]=src[a+3];
    }
    for(uint32_t x=0;x<w;x++){
        const uint8_t* row=scratch+(uint64_t)x*h*4u;uint64_t sums[4]={0,0,0,0};
        for(int k=-r;k<=r;k++){
            int iy=k;if(border==1u)iy=(int)(cd_mirror_coordinate((float)iy,(float)(h-1))+0.5f);else iy=cd_clampi(iy,0,(int)h-1);
            uint64_t o=(uint64_t)(uint32_t)iy*4u;for(int c=0;c<4;c++)sums[c]+=row[o+c];
        }
        for(uint32_t y=0;y<h;y++){
            uint64_t o=((uint64_t)y*w+x)*4u;for(int c=0;c<4;c++)out[o+c]=(uint8_t)((sums[c]+count/2u)/count);
            if(y+1u<h){
                int rem=(int)y-r,add=(int)y+r+1;
                if(border==1u){rem=(int)(cd_mirror_coordinate((float)rem,(float)(h-1))+0.5f);add=(int)(cd_mirror_coordinate((float)add,(float)(h-1))+0.5f);}else{rem=cd_clampi(rem,0,(int)h-1);add=cd_clampi(add,0,(int)h-1);}
                uint64_t ro=(uint64_t)(uint32_t)rem*4u,ao=(uint64_t)(uint32_t)add*4u;for(int c=0;c<4;c++){sums[c]-=row[ro+c];sums[c]+=row[ao+c];}
            }
        }
    }
    return 1;
}

CD_EXPORT int cutdeck_radial_blur_rgba(const uint8_t* src,uint8_t* out,uint32_t w,uint32_t h,uint32_t effect,float amount,float cxn,float cyn,uint32_t samples,uint32_t border){
    if(!src||!out||!w||!h)return 0; amount=cd_clamp(amount,0.0f,1.0f); samples=samples<3?3:(samples>24?24:samples); if(!(samples&1u))samples++; float cx=cxn*w,cy=cyn*h;
    if(amount<0.0001f){for(uint64_t i=0;i<(uint64_t)w*h*4;i++)out[i]=src[i];return 1;}
    float factors[25],cosines[25],sines[25];
    for(uint32_t i=0;i<samples;i++){
        float t=samples>1?(float)i/(float)(samples-1u)-0.5f:0.0f;
        factors[i]=1.0f+t*amount*0.42f;float a=t*amount*0.42f;cosines[i]=cd_cos(a);sines[i]=cd_sin(a);
    }
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float vx=x-cx,vy=y-cy;uint32_t sums[4]={0,0,0,0};
        for(uint32_t i=0;i<samples;i++){
            float sx=(float)x,sy=(float)y;
            if(effect==0u){sx=cx+vx*factors[i];sy=cy+vy*factors[i];}
            else {sx=cx+vx*cosines[i]-vy*sines[i];sy=cy+vx*sines[i]+vy*cosines[i];}
            uint8_t p[4];cd_sample_bilinear_mode(src,w,h,sx,sy,border,p);for(int c=0;c<4;c++)sums[c]+=p[c];
        }
        uint64_t o=((uint64_t)y*w+x)*4;for(int c=0;c<4;c++)out[o+c]=(uint8_t)((sums[c]+samples/2u)/samples);
    } return 1;
}

/* Fast radial blur for HD/4K preview.  Scratch is a caller-owned full-frame
   buffer; for downsample >= 2 it safely holds both low-resolution source and
   low-resolution blurred output.  No heap allocation occurs in the DLL. */
CD_EXPORT int cutdeck_radial_blur_rgba_fast(const uint8_t* src,uint8_t* scratch,uint8_t* out,uint32_t w,uint32_t h,uint32_t effect,float amount,float cxn,float cyn,uint32_t samples,uint32_t border,uint32_t downsample){
    if(!src||!scratch||!out||!w||!h)return 0;
    if(downsample<2u)return cutdeck_radial_blur_rgba(src,out,w,h,effect,amount,cxn,cyn,samples,border);
    downsample=downsample>12u?12u:downsample;
    uint32_t sw=(w+downsample-1u)/downsample,sh=(h+downsample-1u)/downsample;
    uint64_t small_bytes=(uint64_t)sw*sh*4u,full_bytes=(uint64_t)w*h*4u;
    if(small_bytes*2u>full_bytes)return cutdeck_radial_blur_rgba(src,out,w,h,effect,amount,cxn,cyn,samples,border);
    uint8_t* low=scratch; uint8_t* blurred=scratch+small_bytes;
    /* Centre-sample each block. Radial blur itself hides sub-pixel detail and
       this keeps the downsample stage deterministic and extremely cheap. */
    for(uint32_t sy=0;sy<sh;sy++)for(uint32_t sx=0;sx<sw;sx++){
        uint32_t x=cd_clampi((int)(sx*downsample+downsample/2u),0,(int)w-1);
        uint32_t y=cd_clampi((int)(sy*downsample+downsample/2u),0,(int)h-1);
        uint64_t a=((uint64_t)y*w+x)*4u,b=((uint64_t)sy*sw+sx)*4u;
        low[b]=src[a];low[b+1]=src[a+1];low[b+2]=src[a+2];low[b+3]=src[a+3];
    }
    if(!cutdeck_radial_blur_rgba(low,blurred,sw,sh,effect,amount,cxn,cyn,samples,border))return 0;
    /* Nearest reconstruction is intentional: the low-resolution image has
       already been motion-blurred.  Avoiding a second bilinear pass makes two
       simultaneous radial blurs practical in a 1080p live transition. */
    for(uint32_t y=0;y<h;y++){
        uint32_t sy=cd_clampi((int)(y/downsample),0,(int)sh-1);
        for(uint32_t x=0;x<w;x++){
            uint32_t sx=cd_clampi((int)(x/downsample),0,(int)sw-1);
            uint64_t a=((uint64_t)sy*sw+sx)*4u,b=((uint64_t)y*w+x)*4u;
            out[b]=blurred[a];out[b+1]=blurred[a+1];out[b+2]=blurred[a+2];out[b+3]=blurred[a+3];
        }
    }
    return 1;
}

CD_EXPORT int cutdeck_deform_rgba(const uint8_t* src,uint8_t* out,uint32_t w,uint32_t h,uint32_t effect,float progress,float cxn,float cyn,float strength,float zoom,float turns){
    if(!src||!out||!w||!h)return 0; const float pi=3.14159265358979323846f; float cx=cxn*w,cy=cyn*h; zoom=cd_max(0.05f,zoom); float minwh=(float)(w<h?w:h);
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){ float dx=(x-cx)/(float)w,dy=(y-cy)/(float)h,r=cd_sqrt(dx*dx+dy*dy),sx=(float)x,sy=(float)y;
        if(effect==0){
            /* Rotate the source vector directly.  This removes atan2 from the
               hot loop, avoids angle reconstruction noise and makes Portail
               spirale substantially cheaper per pixel. */
            float delta=turns*2.0f*pi*(1.0f-cd_clamp(r*1.7f,0.0f,1.0f))*strength;
            float c=cd_cos(delta),s=cd_sin(delta);
            sx=cx+(dx*c-dy*s)*(float)w/zoom;
            sy=cy+(dx*s+dy*c)*(float)h/zoom;
        }
        else if(effect==1){ float amount=strength*minwh*0.06f; sx=x+cd_sin(((float)y/cd_max(1.0f,(float)h))*pi*8.0f+progress*pi*2.0f)*amount; }
        else { float amount=cd_sin(r*55.0f-progress*pi*6.0f)*strength*0.018f; sx=x+dx*amount*w; sy=y+dy*amount*h; }
        cd_sample_bilinear(src,w,h,sx,sy,&out[((uint64_t)y*w+x)*4]);
    } return 1;
}

CD_EXPORT int cutdeck_box_blur_rgba_ex(const uint8_t* src,uint8_t* scratch,uint8_t* out,uint32_t w,uint32_t h,uint32_t radius){
    if(!src||!scratch||!out||!w||!h)return 0;
    if(radius==0){uint64_t n=(uint64_t)w*h*4;for(uint64_t i=0;i<n;i++)out[i]=src[i];return 1;}
    radius=radius>64?64:radius;
    /* Separable sliding-window box blur.  Keep the four channels in the same
       hot loop so every cache line is consumed once instead of traversing the
       image four times per pass. */
    for(uint32_t y=0;y<h;y++){
        uint64_t sum0=0,sum1=0,sum2=0,sum3=0; uint32_t count=0;
        uint32_t initial_end=radius < w ? radius : w-1;
        for(uint32_t xx=0;xx<=initial_end;xx++){
            uint64_t o=((uint64_t)y*w+xx)*4u;
            sum0+=src[o];sum1+=src[o+1];sum2+=src[o+2];sum3+=src[o+3];count++;
        }
        for(uint32_t x=0;x<w;x++){
            uint64_t o=((uint64_t)y*w+x)*4u; uint32_t half=count/2u;
            scratch[o]=(uint8_t)((sum0+half)/count);scratch[o+1]=(uint8_t)((sum1+half)/count);
            scratch[o+2]=(uint8_t)((sum2+half)/count);scratch[o+3]=(uint8_t)((sum3+half)/count);
            uint32_t add=x+radius+1u;
            if(add<w){uint64_t a=((uint64_t)y*w+add)*4u;sum0+=src[a];sum1+=src[a+1];sum2+=src[a+2];sum3+=src[a+3];count++;}
            if(x>=radius){uint32_t rem=x-radius;uint64_t r=((uint64_t)y*w+rem)*4u;sum0-=src[r];sum1-=src[r+1];sum2-=src[r+2];sum3-=src[r+3];count--;}
        }
    }
    for(uint32_t x=0;x<w;x++){
        uint64_t sum0=0,sum1=0,sum2=0,sum3=0; uint32_t count=0;
        uint32_t initial_end=radius < h ? radius : h-1;
        for(uint32_t yy=0;yy<=initial_end;yy++){
            uint64_t o=((uint64_t)yy*w+x)*4u;
            sum0+=scratch[o];sum1+=scratch[o+1];sum2+=scratch[o+2];sum3+=scratch[o+3];count++;
        }
        for(uint32_t y=0;y<h;y++){
            uint64_t o=((uint64_t)y*w+x)*4u; uint32_t half=count/2u;
            out[o]=(uint8_t)((sum0+half)/count);out[o+1]=(uint8_t)((sum1+half)/count);
            out[o+2]=(uint8_t)((sum2+half)/count);out[o+3]=(uint8_t)((sum3+half)/count);
            uint32_t add=y+radius+1u;
            if(add<h){uint64_t a=((uint64_t)add*w+x)*4u;sum0+=scratch[a];sum1+=scratch[a+1];sum2+=scratch[a+2];sum3+=scratch[a+3];count++;}
            if(y>=radius){uint32_t rem=y-radius;uint64_t r=((uint64_t)rem*w+x)*4u;sum0-=scratch[r];sum1-=scratch[r+1];sum2-=scratch[r+2];sum3-=scratch[r+3];count--;}
        }
    }
    return 1;
}
CD_EXPORT int cutdeck_box_blur_rgba_fast(const uint8_t* src,uint8_t* scratch,uint8_t* out,uint32_t w,uint32_t h,uint32_t radius,uint32_t downsample){
    if(!src||!scratch||!out||!w||!h)return 0;
    if(downsample<2u)return cutdeck_box_blur_rgba_ex(src,scratch,out,w,h,radius);
    downsample=downsample>12u?12u:downsample;
    uint32_t sw=(w+downsample-1u)/downsample,sh=(h+downsample-1u)/downsample;
    uint64_t small_bytes=(uint64_t)sw*sh*4u,full_bytes=(uint64_t)w*h*4u;
    if(small_bytes*3u>full_bytes)return cutdeck_box_blur_rgba_ex(src,scratch,out,w,h,radius);
    uint8_t* low=scratch;uint8_t* temp=scratch+small_bytes;uint8_t* blurred=scratch+small_bytes*2u;
    for(uint32_t sy=0;sy<sh;sy++)for(uint32_t sx=0;sx<sw;sx++){
        uint32_t x=cd_clampi((int)(sx*downsample+downsample/2u),0,(int)w-1);
        uint32_t y=cd_clampi((int)(sy*downsample+downsample/2u),0,(int)h-1);
        uint64_t a=((uint64_t)y*w+x)*4u,b=((uint64_t)sy*sw+sx)*4u;
        low[b]=src[a];low[b+1]=src[a+1];low[b+2]=src[a+2];low[b+3]=src[a+3];
    }
    uint32_t small_radius=radius/downsample; if(radius && small_radius==0u)small_radius=1u;
    if(!cutdeck_box_blur_rgba_ex(low,temp,blurred,sw,sh,small_radius))return 0;
    for(uint32_t y=0;y<h;y++){
        uint32_t sy=cd_clampi((int)(y/downsample),0,(int)sh-1);
        for(uint32_t x=0;x<w;x++){
            uint32_t sx=cd_clampi((int)(x/downsample),0,(int)sw-1);
            uint64_t a=((uint64_t)sy*sw+sx)*4u,b=((uint64_t)y*w+x)*4u;
            out[b]=blurred[a];out[b+1]=blurred[a+1];out[b+2]=blurred[a+2];out[b+3]=blurred[a+3];
        }
    }
    return 1;
}

CD_EXPORT int cutdeck_box_blur_rgba(const uint8_t* src,uint8_t* out,uint32_t w,uint32_t h,uint32_t radius){
    if(!src||!out||!w||!h)return 0; if(radius==0){uint64_t n=(uint64_t)w*h*4;for(uint64_t i=0;i<n;i++)out[i]=src[i];return 1;} radius=radius>16?16:radius;
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++)for(int c=0;c<4;c++){uint64_t sum=0;uint32_t count=0;int ya=cd_clampi((int)y-(int)radius,0,(int)h-1),yb=cd_clampi((int)y+(int)radius,0,(int)h-1),xa=cd_clampi((int)x-(int)radius,0,(int)w-1),xb=cd_clampi((int)x+(int)radius,0,(int)w-1);for(int yy=ya;yy<=yb;yy++)for(int xx=xa;xx<=xb;xx++){sum+=src[((uint64_t)yy*w+xx)*4+c];count++;}out[((uint64_t)y*w+x)*4+c]=(uint8_t)((sum+count/2)/count);} return 1;
}

CD_EXPORT int cutdeck_shader_rgba(const uint8_t* src,uint8_t* out,uint32_t w,uint32_t h,uint32_t effect,float amount){
    if(!src||!out||!w||!h)return 0; amount=cd_max(0.0f,amount);
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){uint64_t o=((uint64_t)y*w+x)*4u;
        if(effect==0){if(amount<=0.0001f){for(int c=0;c<4;c++)out[o+c]=src[o+c];continue;}int off=cd_clampi((int)(amount*w*0.025f+0.5f),1,(int)w-1);int xr=cd_clampi((int)x-off,0,(int)w-1),xb=cd_clampi((int)x+off,0,(int)w-1);out[o]=src[((uint64_t)y*w+xr)*4];out[o+1]=src[o+1];out[o+2]=src[((uint64_t)y*w+xb)*4+2];out[o+3]=src[o+3];}
        else if(effect==1){float gray=(src[o]+src[o+1]+src[o+2])/3.0f;for(int c=0;c<3;c++)out[o+c]=cd_u8(src[o+c]*(1.0f-amount)+gray*amount);out[o+3]=src[o+3];}
        else {float xn=(float)x/w-0.5f,yn=(float)y/h-0.5f,d=cd_sqrt(xn*xn+yn*yn),g=cd_clamp(1.0f-d*1.7f,0.0f,1.0f)*amount*85.0f;for(int c=0;c<3;c++)out[o+c]=cd_u8(src[o+c]+g);out[o+3]=src[o+3];}
    } return 1;
}
CD_EXPORT int cutdeck_color_grade_rgba(const uint8_t* src,uint8_t* out,uint32_t w,uint32_t h,float exposure,float temperature,float tint,float saturation,float contrast){
    if(!src||!out||!w||!h)return 0; float gain=cd_exp2(exposure); temperature=cd_clamp(temperature,-1.0f,1.0f);tint=cd_clamp(tint,-1.0f,1.0f);saturation=cd_clamp(saturation,0.0f,3.0f);contrast=cd_clamp(contrast,0.0f,3.0f);
    uint64_t n=(uint64_t)w*h;for(uint64_t i=0;i<n;i++){uint64_t o=i*4u;
        float r=src[o]/255.0f*gain*(1.0f+temperature*0.20f-tint*0.04f);
        float g=src[o+1]/255.0f*gain*(1.0f+tint*0.12f);
        float b=src[o+2]/255.0f*gain*(1.0f-temperature*0.20f-tint*0.04f);
        float luma=r*0.2126f+g*0.7152f+b*0.0722f;r=luma+(r-luma)*saturation;g=luma+(g-luma)*saturation;b=luma+(b-luma)*saturation;
        r=(r-0.5f)*contrast+0.5f;g=(g-0.5f)*contrast+0.5f;b=(b-0.5f)*contrast+0.5f;
        out[o]=cd_u8(r*255.0f);out[o+1]=cd_u8(g*255.0f);out[o+2]=cd_u8(b*255.0f);out[o+3]=src[o+3];
    }return 1;
}

CD_EXPORT int cutdeck_light_gradient_rgba(uint8_t* out,uint32_t w,uint32_t h,float progress,float angle,float width,float softness,float intensity,uint8_t r,uint8_t g,uint8_t b,uint8_t a){
    if(!out||!w||!h)return 0;const float pi=3.14159265358979323846f;progress=cd_clamp(progress,0.0f,1.0f);width=cd_clamp(width,0.01f,1.5f);softness=cd_max(0.001f,softness);intensity=cd_clamp(intensity,0.0f,4.0f);
    // Traverse the full visible projection and cross its centre at p=0.5.
    float radians=angle*pi/180.0f,c=cd_cos(radians),s=cd_sin(radians),position=-0.75f+progress*1.5f;
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float xn=((float)x+0.5f)/(float)w-0.5f,yn=((float)y+0.5f)/(float)h-0.5f,projection=xn*c+yn*s;
        float distance=cd_abs(projection-position),edge=width*0.5f;float alpha=1.0f-cd_clamp((distance-edge)/softness,0.0f,1.0f);alpha=cd_smoother(alpha)*intensity*(a/255.0f);
        uint64_t o=((uint64_t)y*w+x)*4u;out[o]=r;out[o+1]=g;out[o+2]=b;out[o+3]=cd_u8(alpha*255.0f);
    }return 1;
}

CD_EXPORT int cutdeck_light_texture_rgba(uint8_t* out,uint32_t w,uint32_t h,float progress,uint32_t style,float intensity,float scale,float softness,uint32_t seed,uint8_t r,uint8_t g,uint8_t b,uint8_t a){
    if(!out||!w||!h)return 0;const float pi=3.14159265358979323846f;
    progress=cd_clamp(progress,0.0f,1.0f);intensity=cd_clamp(intensity,0.0f,4.0f);scale=cd_clamp(scale,0.25f,3.0f);softness=cd_clamp(softness,0.01f,1.0f);
    float seed_phase=(float)(seed&1023u)/1023.0f*pi*2.0f;
    for(uint32_t y=0;y<h;y++)for(uint32_t x=0;x<w;x++){
        float xn=((float)x+0.5f)/(float)w,yn=((float)y+0.5f)/(float)h,alpha=0.0f;
        if(style==0u){
            float cx=-0.18f+progress*1.36f,cy=0.53f+0.14f*cd_sin(progress*pi*2.0f+seed_phase);
            float dx=(xn-cx)/(0.55f*scale),dy=(yn-cy)/(0.32f*scale),d1=cd_sqrt(dx*dx+dy*dy);
            float dx2=(xn-(cx-0.18f))/(0.32f*scale),dy2=(yn-(cy+0.18f))/(0.48f*scale),d2=cd_sqrt(dx2*dx2+dy2*dy2);
            float field=cd_max(1.0f-d1,0.62f*(1.0f-d2));
            float texture=0.78f+0.12f*cd_sin(xn*19.0f+yn*7.0f+seed_phase)+0.10f*cd_sin(yn*31.0f-xn*5.0f-seed_phase);
            alpha=cd_smoother(cd_clamp(field/softness,0.0f,1.0f))*cd_clamp(texture,0.5f,1.0f)*intensity;
        }else if(style==1u){
            float cx=-0.22f+progress*1.44f,cy=0.5f+0.025f*cd_sin(seed_phase);
            float dx=(xn-cx)/(0.34f*scale),dy=(yn-cy)/(0.34f*scale),halo=cd_max(0.0f,1.0f-cd_sqrt(dx*dx+dy*dy));
            float line=1.0f-cd_clamp(cd_abs(yn-cy)/(0.018f+0.055f*softness),0.0f,1.0f);
            float core=1.0f-cd_clamp(cd_abs(xn-cx)/(0.055f+0.08f*softness),0.0f,1.0f);
            alpha=cd_max(halo*0.72f,cd_smoother(line)*0.52f+cd_smoother(core)*0.34f)*intensity;
        }else{
            float irregular=0.055f*cd_sin(yn*17.0f+seed_phase)+0.025f*cd_sin(yn*43.0f-seed_phase*0.7f);
            float edge=-0.12f+progress*1.24f+irregular,distance=cd_abs(xn-edge);
            float ring=1.0f-cd_clamp(distance/(0.025f+0.09f*softness),0.0f,1.0f);
            float haze=1.0f-cd_clamp(distance/(0.12f+0.18f*softness),0.0f,1.0f);
            alpha=(cd_smoother(ring)*0.85f+cd_smoother(haze)*0.28f)*intensity;
        }
        alpha=cd_clamp(alpha*(a/255.0f),0.0f,1.0f);uint64_t o=((uint64_t)y*w+x)*4u;
        out[o]=r;out[o+1]=g;out[o+2]=b;out[o+3]=cd_u8(alpha*255.0f);
    }return 1;
}
CD_EXPORT int cutdeck_bloom_combine_rgba(const uint8_t* src,const uint8_t* blurred,uint8_t* out,uint32_t w,uint32_t h,float amount){
    if(!src||!blurred||!out||!w||!h)return 0; uint64_t n=(uint64_t)w*h;for(uint64_t i=0;i<n;i++){uint64_t o=i*4;for(int c=0;c<3;c++)out[o+c]=cd_u8(src[o+c]+blurred[o+c]*amount*0.45f);out[o+3]=src[o+3];}return 1;
}

static inline void cd_copy(const uint8_t* s,uint8_t* d,uint64_t n){for(uint64_t i=0;i<n;i++)d[i]=s[i];}
CD_EXPORT int cutdeck_sprite_rgba(const uint8_t* base,const uint8_t* sprite,uint8_t* out,uint32_t w,uint32_t h,uint32_t sw,uint32_t sh,float center_x,float center_y,float scale,float rotation,float opacity,uint32_t mode){
    if(!base||!sprite||!out||!w||!h||!sw||!sh)return 0; cd_copy(base,out,(uint64_t)w*h*4); scale=cd_max(0.02f,scale); opacity=cd_clamp(opacity,0.0f,1.0f); if(opacity<=0.0001f)return 1; const float pi=3.14159265358979323846f;float r=-rotation*pi/180.0f,c=cd_cos(r),s=cd_sin(r);float cx=(sw-1)*0.5f,cy=(sh-1)*0.5f;float dcx=center_x*w,dcy=center_y*h;
    /* Exact axis-aligned extent of the rotated/scaled rectangle.  The former
       0.72 heuristic clipped long rectangular sprites near 45/135 degrees. */
    float ac=cd_abs(c),as=cd_abs(s);
    int halfw=(int)(scale*(ac*(float)sw+as*(float)sh)*0.5f+3.0f);
    int halfh=(int)(scale*(as*(float)sw+ac*(float)sh)*0.5f+3.0f);
    int x0=cd_clampi((int)dcx-halfw,0,(int)w-1),x1=cd_clampi((int)dcx+halfw,0,(int)w-1),y0=cd_clampi((int)dcy-halfh,0,(int)h-1),y1=cd_clampi((int)dcy+halfh,0,(int)h-1);
    for(int y=y0;y<=y1;y++)for(int x=x0;x<=x1;x++){float dx=(x-dcx)/scale,dy=(y-dcy)/scale,sx=c*dx-s*dy+cx,sy=s*dx+c*dy+cy;if(sx<0||sy<0||sx>sw-1||sy>sh-1)continue;uint8_t p[4];cd_sample_bilinear(sprite,sw,sh,sx,sy,p);float a=(p[3]/255.0f)*opacity;if(a<=0)continue;uint64_t o=((uint64_t)y*w+x)*4;for(int ch=0;ch<3;ch++){float dst=out[o+ch]/255.0f,src=p[ch]/255.0f,e=src;if(mode==1)e=dst*src;else if(mode==2)e=1.0f-(1.0f-dst)*(1.0f-src);else if(mode==3)e=cd_min(1.0f,dst+src);else if(mode==4)e=dst<=0.5f?2.0f*dst*src:1.0f-2.0f*(1.0f-dst)*(1.0f-src);out[o+ch]=cd_u8((dst*(1.0f-a)+e*a)*255.0f);}float da=out[o+3]/255.0f;out[o+3]=cd_u8((da+a*(1.0f-da))*255.0f);}
    return 1;
}

CD_EXPORT int cutdeck_particles_rgba(const uint8_t* base,uint8_t* out,uint32_t w,uint32_t h,float progress,uint32_t count,uint32_t size,float gravity,uint32_t seed,const uint8_t* colors,uint32_t color_count){
    if(!base||!out||!w||!h||!colors||!color_count)return 0;cd_copy(base,out,(uint64_t)w*h*4);count=count>500?500:count;size=size<1?1:size;
    for(uint32_t i=0;i<count;i++){uint32_t r=cd_hash32(seed^(i*0x9E3779B9u));float sx=(r&0xFFFFu)/65535.0f,delay=((r>>16)&0xFFu)/255.0f*0.45f,local=cd_clamp((progress-delay)/cd_max(0.01f,1.0f-delay),0.0f,1.0f),drift=(((r>>24)&0xFFu)/255.0f-0.5f)*0.28f;int px=(int)((sx+drift*cd_sin(local*3.14159265f))*w+0.5f),py=(int)((-0.08f+local*(0.65f+gravity*local))*h+0.5f),half=(int)size+(int)(i%3)-1;half=half<1?1:half;const uint8_t* col=&colors[(i%color_count)*4];int x0=cd_clampi(px-half,0,(int)w-1),x1=cd_clampi(px+half,0,(int)w-1),y0=cd_clampi(py-half,0,(int)h-1),y1=cd_clampi(py+half,0,(int)h-1);for(int y=y0;y<=y1;y++)for(int x=x0;x<=x1;x++){uint64_t o=((uint64_t)y*w+x)*4;out[o]=col[0];out[o+1]=col[1];out[o+2]=col[2];out[o+3]=col[3];}}
    return 1;
}
