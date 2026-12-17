// ARM64 Linux 单用途合成图形来宾。无 shell、网络、外部文件或第三方运行库。
typedef unsigned int U;
typedef unsigned long L;

static long call(long nr, long a, long b, long c, long d, long e, long f) {
    register long x8 __asm__("x8") = nr;
    register long x0 __asm__("x0") = a, x1 __asm__("x1") = b, x2 __asm__("x2") = c;
    register long x3 __asm__("x3") = d, x4 __asm__("x4") = e, x5 __asm__("x5") = f;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8),"r"(x1),"r"(x2),"r"(x3),"r"(x4),"r"(x5) : "memory");
    return x0;
}
#define SYS(n,a,b,c) call(n,(long)(a),(long)(b),(long)(c),0,0,0)
#define OPEN(path,mode) SYS(56,-100,path,mode)
static void pause_tick(void) {
    long ts[] = {0, 100000000};
    SYS(101,ts,0,0);
}
static long tty;
#define SAY(msg) SYS(64,tty,"DEMO-" msg "\n",sizeof("DEMO-" msg "\n")-1)
#define FAIL(msg) do { SAY("FAIL-" msg); for (;;) pause_tick(); } while(0)

// DRM KMS 固定大小的 Linux 用户态接口。只使用首个显示器与一块合成缓冲区。
struct mode { U clock; unsigned short timing[10]; U refresh,flags,type; char name[32]; };
static struct mode modes[128];
static U outputs[16], crtcs[16];
static struct {
    L fbs, crtcs, connectors, encoders;
    U nf, nc, no, ne, minw, maxw, minh, maxh;
} resources;
static struct {
    L encoders, modes, props, values;
    U nm, np, ne, encoder, id, type, index, connection, width, height, subpixel, pad;
} connector;
static struct { U height,width,bpp,flags,handle,pitch; L size; } surface;
static struct { U id,width,height,pitch,bpp,depth,handle; } fb;
static struct { U handle,pad; L offset; } mapping;
static struct { L outputs; U count,id,fb,x,y,gamma,valid; struct mode mode; } crtc;
static struct { U id,flags,color,count; L clips; } dirty;
#define DRM(cmd,obj) SYS(29,card,0xc0006400UL | (cmd) | (sizeof(obj)<<16),&(obj))

// 先验证真实指针设备存在，再由无继承描述符的普通用户进程检查访问权限。
static void check_peer(void) {
    char input[] = "/dev/input/event0";
    int found = 0;
    for (int retry=0; retry<40 && !found; ++retry) {
        for (char i='0'; i<='9'; ++i) {
            input[16]=i;
            long fd=OPEN(input,0);
            if (fd<0) continue;
            U keys[16]={0};
            long n=SYS(29,fd,0x80404521UL,keys); // EVIOCGBIT(EV_KEY,64)
            SYS(57,fd,0,0);
            if (n>34 && (keys[8] & (1U<<16))) { found=1; break; }
        }
        if (!found) pause_tick();
    }
    if (!found) FAIL("POINTER");
    long pid=call(220,17,0,0,0,0,0); // clone(SIGCHLD)，私有地址空间
    if (pid<0) FAIL("FORK");
    if (!pid) {
        for (int i=0; i<32; ++i) SYS(57,i,0,0);
        int bad=SYS(159,0,0,0) || SYS(144,65534,0,0) || SYS(146,65534,0,0);
        if (!bad) {
            bad=OPEN("/dev/dri/card0",2)!=-13 || OPEN(input,0)!=-13 ||
                OPEN(input,1)!=-13 || OPEN("/dev/hvc0",1)!=-13;
        }
        SYS(93,bad,0,0);
        __builtin_unreachable();
    }
    int status=0;
    if (call(260,pid,(long)&status,0,0,0,0)!=pid || status) FAIL("PEER");
    SAY("PEER-DENIED");
}

void _start(void) {
    tty = OPEN("/dev/hvc0", 1);
    if (tty < 0) tty = 1;
    SAY("BOOT");
    long card = -1;
    for (int i=0; i<50 && card<0; ++i) {
        card = OPEN("/dev/dri/card0", 2);
        if (card < 0) pause_tick();
    }
    if (card < 0) FAIL("CARD");
    check_peer();
    resources.crtcs = (L)crtcs;
    resources.connectors = (L)outputs;
    resources.nc = resources.no = 16;
    if (DRM(0xa0,resources)<0 || resources.no!=1 || resources.nc!=1) FAIL("OUTPUT");
    connector.id = outputs[0];
    if (DRM(0xa7,connector)<0 || !connector.nm || connector.nm>128) FAIL("CONNECTOR");
    connector.modes = (L)modes;
    connector.ne = connector.np = 0;
    if (DRM(0xa7,connector)<0 || connector.connection!=1) FAIL("MODE");
    if (modes[0].timing[0]!=800 || modes[0].timing[5]!=600) FAIL("SIZE");
    for (int pass=0; pass<2; ++pass) {
        surface.width=800; surface.height=600; surface.bpp=32;
        if (DRM(0xb2,surface)<0 || surface.pitch<3200 || surface.size<600UL*surface.pitch) FAIL("BUFFER");
        fb.width=800; fb.height=600; fb.pitch=surface.pitch; fb.bpp=32; fb.depth=24; fb.handle=surface.handle;
        if (DRM(0xae,fb)<0) FAIL("FB");
        mapping.handle=surface.handle;
        if (DRM(0xb3,mapping)<0) FAIL("OFFSET");
        long ptr=call(222,0,surface.size,3,1,card,mapping.offset);
        if (ptr<0) FAIL("MAP");
        for (int y=0; y<600; ++y) {
            U *row=(U *)(ptr+y*surface.pitch);
            for (int x=0; x<800; ++x) {
                int dx=x-400, dy=y-300;
                U color=pass ? 0x754326 : 0x102940;
                if (dx*dx+dy*dy<112*112) color=pass ? 0xdc6a28 : 0x147e70;
                if ((dx>=-58 && dx<=-16 && dy-dx>38 && dy-dx<58) ||
                    (dx>=-16 && dx<=62 && dy+dx>6 && dy+dx<26)) color=0xffffff;
                row[x]=color;
            }
        }
        crtc.outputs=(L)outputs; crtc.count=1; crtc.id=crtcs[0]; crtc.fb=fb.id; crtc.valid=1;
        for (L i=0; i<sizeof(crtc.mode); ++i) ((volatile char *)&crtc.mode)[i]=((char *)modes)[i];
        if (DRM(0xa2,crtc)<0) FAIL("SET");
        dirty.id=fb.id;
        if (DRM(0xb1,dirty)<0) FAIL("REFRESH");
        static U first;
        if (pass==0) {
            first=fb.id;
            SAY("READY");
#ifndef TEST_SWITCH
            break;
#endif
            for (int i=0; i<30; ++i) pause_tick();
        } else {
            if (fb.id==first) FAIL("SAME");
            crtc.fb=0;
            if (DRM(0xa1,crtc)<0 || crtc.fb!=fb.id) FAIL("QUERY");
            SAY("SECOND-SCANOUT-BUFFER");
        }
    }
    for (;;) pause_tick();
}
