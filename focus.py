#!/usr/bin/python3
"""Read-only Linux VT dashboard for unit-s. No input, network listeners or config writes."""
import ctypes as C
import glob
import math
import os
import re
import socket
import subprocess
import sys
import time
import termios
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path

Gi = 1024**3
NIC = 'enp7s0'
SERVICES = {'ssh':'SSH', 'docker':'Docker', 'betelgeuse':'Betelgeuse', 'fail2ban':'Fail2ban',
            'mdmonitor':'RAID monitor', 'nvidia-persistenced':'NVIDIA'}
STEP = 2  # seconds per chart column
FRAME = 0.05
LARGE_SPEED_INTERVAL = 0.20  # seconds, only the two large network readouts
SMOOTH = 0.6  # sliding window for the network numerals

PAGES = os.sysconf('SC_PAGE_SIZE')
HZ = os.sysconf('SC_CLK_TCK')
BLACK, RED, GREEN, GPU_BG, PANEL, RX_BG, TX_BG, WHITE = range(8)
GPU, RX, TX, PROC, RULE, GRAPH, MUTED, BRIGHT = range(8,16)
LIGHT = WHITE
COLORS = ('050505 ff5252 50e58c 1b181f 161616 131c21 201b16 e0e0e0 '
          'b7a1db 81c6e1 e1b27b a7b9df 404040 717171 b4b4b4 ffffff').split()
ACCENT = {'gpu':GPU, 'rx':RX, 'tx':TX}
SAMPLES = 45
# The following glyphs belong only to the per-console focus.psf.
digits = {'0': ['\ue100\ue101\ue102\ue103\ue104', '\u2588   \u2588', '\u2588   \u2588', '\ue105\ue106\ue107\ue108\ue109'], '1': ['\ue10a\ue10b\u2588  ', '  \u2588  ', '  \u2588  ', '\ue10c\ue107\u2588\ue107\ue10d'], '2': ['\ue10e\ue10f\ue102\ue110\ue111', '\ue112\ue113\ue114\ue115\ue116', '\ue117\ue118\ue119\ue11a\ue11b', '\ue11c\ue11d\ue107\ue107\ue107'], '3': ['\ue11e\ue10f\ue102\ue110\ue111', ' \ue11f\ue114\ue115\ue116', ' \ue120\ue119\ue121\ue122', '\ue123\ue124\ue107\ue125\ue126'], '4': [' \ue127\ue128\u2588 ', '\ue129\ue12a \u2588 ', '\ue12b\ue12c\ue12d\u2588\ue12d', '   \u2588 '], '5': ['\u2588\ue102\ue102\ue102\ue102', '\u2588\ue114\ue114\ue12e\ue12f', '\ue119\ue119\ue119\ue121\ue122', '\ue130\ue124\ue107\ue125\ue126'], '6': ['\ue131\ue10f\ue102\ue110\ue132', '\u2588\ue114\ue114\ue12e\ue12f', '\u2588\ue118\ue119\ue121\ue122', '\ue130\ue124\ue107\ue125\ue126'], '7': ['\ue102\ue102\ue102\ue133\ue134', '  \ue135\ue136\ue137', ' \ue138\ue139\ue13a ', ' \ue13b\ue13c  '], '8': ['\ue131\ue10f\ue102\ue110\ue111', '\ue13d\ue13e\ue114\ue115\ue116', '\ue117\ue118\ue119\ue121\ue122', '\ue130\ue124\ue107\ue125\ue126'], '9': ['\ue131\ue10f\ue102\ue110\ue111', '\ue13d\ue13e\ue114\ue115\u2588', '\ue13f\ue140\ue119\ue119\u2588', '\ue141\ue124\ue107\ue125\ue126'], '-': ['     ', '\ue142\ue114\ue114\ue114\ue143', '\ue144\ue119\ue119\ue119\ue145', '     '], '.': [' ', ' ', ' ', '\ue107'], '%': ['   ', '   ', '\ue146\ue147\ue148', '\ue149\ue14a\ue14b']}
levels = ' \ue14c\ue14d\ue14e\ue14f\ue150\ue151\ue152\ue153\ue154\ue155'
dot = '\ue156'
bar = '\ue157'
arrows = ['\ue158\ue159', '\ue15a\ue15b']

HIST = defaultdict(lambda:deque(maxlen=SAMPLES))
cache = {}
raw = defaultdict(deque)
gpu_stats = None
def periodic(name,t,interval,fn,*args):
    # Separate clocks for inexpensive live readings and slow system scans.
    due,value=cache.get(name,(0,None))
    if t >= due:
        value=fn(*args)
        cache[name]=(due+interval if due+interval>t else t+interval,value)
    return value

def history(now,gpu_load,rx,tx):
    """Align the rolling charts to real time, even when frames are skipped."""
    global gpu_stats
    for name,value in [('gpu',gpu_load),('rx',rx),('tx',tx)]:
        points=raw[name]
        # Coalesce the five 50 ms samples in each quarter-second. Keep
        # network maxima, and only one sample per NVML reporting interval.
        if value is not None:
            if points and int(now*4)==int(points[-1][0]*4):
                if name=='gpu' or value>points[-1][1]:
                    points[-1]=(now,value)
            else:
                points.append((now,value))
        while points and now-points[0][0]>=SAMPLES*STEP:
            points.popleft()
        bins=[None]*SAMPLES
        if name=='gpu':
            # Avoid overvaluing a transient GPU spike. Preserve its peak in text.
            totals=[0]*SAMPLES
            counts=[0]*SAMPLES
            peak=0
            for stamp,v in points:
                i=SAMPLES-1-int((now-stamp)/STEP)
                totals[i]+=v
                counts[i]+=1
                if v>peak: peak=v
            bins=[s/n if n else None for s,n in zip(totals,counts)]
            gpu_stats=(sum(totals)/len(points),peak) if points else None
        else:
            # Show short bursts, using peaks of the same rates as the readout.
            for stamp,v in points:
                i=SAMPLES-1-int((now-stamp)/STEP)
                if bins[i] is None or bins[i]<v: bins[i]=v
        HIST[name]=bins


previous = {}
def read(path, default=''):
    try:
        return Path(path).read_text(errors='replace').strip()
    except OSError:
        return default

def rate(key, values, now):
    old_t, old = previous.get(key,(now-STEP,values))
    previous[key] = now, values
    return [max(0,a-b)/max(.01, now-old_t) for a,b in zip(values,old)]

def processors(t):
    loads = []
    for line in read('/proc/stat').splitlines():
        if not line.startswith('cpu'):
            break
        fields=line.split()
        ticks = rate(fields[0],list(map(int,fields[1:9])),t)
        total=sum(ticks)
        loads.append(100*(total-ticks[3]-ticks[4])/total if total else 0)
    temps=[int(s)/1000 for p in glob.glob('/sys/class/hwmon/*/temp1_input')
           if read(Path(p).parent/'name')=='coretemp' and (s:=read(p)).isdigit()]
    return loads, max(temps,default=None)

class Nvidia:
    def __init__(self):
        self.lib=None
        self.retry=0
    def sample(self,t):
        if t<self.retry:
            return {}
        try:
            if self.lib is None:
                self.lib=C.CDLL('libnvidia-ml.so.1')
                if self.lib.nvmlInit_v2():
                    self.lib=None
                    raise ValueError
            h=C.c_void_p()
            if self.lib.nvmlDeviceGetHandleByIndex_v2(0,C.byref(h)):
                raise ValueError
            def query(fn,typ=C.c_uint,*args):
                v=typ()
                try:
                    if not getattr(self.lib,'nvmlDeviceGet'+fn)(h,*args,C.byref(v)):
                        return v
                except (AttributeError, OSError):
                    pass
                return None
            def number(fn,*args,div=1):
                n=query(fn,C.c_uint,*args)
                return n.value/div if n is not None else None
            mem=query('MemoryInfo',C.c_ulonglong*3)
            util=query('UtilizationRates',C.c_uint*2)
            result=dict(load=util[0] if util is not None else None,
                        memload=util[1] if util is not None else None,
                        temp=number('Temperature',0), used=mem[2] if mem is not None else None,
                        total=mem[0] if mem is not None else None,
                        watts=number('PowerUsage',div=1000), limit=number('EnforcedPowerLimit',div=1000),
                        fan=number('FanSpeed'), core=number('ClockInfo',0),
                        memory=number('ClockInfo',2), state=number('PerformanceState'))
            return result
        except (AttributeError,ValueError,OSError):
            self.retry=t+10
            return {}
gpu=Nvidia()

def memory():
    m={k:int(v.split()[0])*1024 for k,v in (line.split(':',1) for line in read('/proc/meminfo').splitlines())}
    return m['MemTotal']-m['MemAvailable'],m['MemTotal'],m['SwapTotal']-m['SwapFree'],m['SwapTotal']

def processes(t):
    table={}
    procs=[]
    old_t,old=previous.get('pid',(t-STEP,{}))
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        try:
            fd=os.open('/proc/'+pid+'/stat',os.O_RDONLY)
            try:
                line=os.read(fd,4096)
            finally:
                os.close(fd)
            left,right=line.rsplit(b')',1)
            f=right.split()
            rss=int(f[21])*PAGES
            if not rss or int(pid)==os.getpid():
                continue
            key=pid,f[19]
            ticks=int(f[11])+int(f[12])
            table[key]=ticks
            pct=max(0,ticks-old.get(key,ticks))*100/HZ/max(.01,t-old_t)
            name=re.sub('[^a-zA-Z0-9_.:+@/-]', '?',left.split(b'(',1)[1].decode('ascii','replace'))
            procs.append((pct,rss,name,pid))
        except (OSError,ValueError,IndexError):
            continue
    previous['pid']=t,table
    return sorted(procs,reverse=True)

def storage(path,t):
    try:
        if not os.path.ismount(path):
            return None
        dev=os.stat(path).st_dev
        block=Path(f'/sys/dev/block/{os.major(dev)}:{os.minor(dev)}').resolve()
        fs=os.statvfs(path)
        used=(fs.f_blocks-fs.f_bfree)*fs.f_frsize
        free=fs.f_bavail*fs.f_frsize
        stats=read(block/'stat').split()
        io=rate(str(block),[int(stats[i])*512 for i in (2,6)],t) if len(stats)>6 else [None,None]
        md=block/'md'
        raid=None
        if md.is_dir():
            n=int(read(md/'raid_disks'))
            raid=(n-int(read(md/'degraded')),n,read(md/'sync_action'),read(md/'level'))
        # ProtectSystem makes statvfs report read-only inside this service.
        host_opts=next((r.split()[3] for r in read('/proc/1/mounts').splitlines()
                       if r.split()[1]==path), '')
        return used,free,io,raid,'ro' in host_opts.split(',')
    except (OSError,ValueError):
        return None

def network(t):
    base=Path('/sys/class/net')/NIC
    online=read(base/'operstate')=='up'
    s=periodic('speed',t,1,read,base/'speed') if online else ''
    speed=int(s) if s.isdigit() and 0<int(s)<4294967295 else None
    duplex=periodic('duplex',t,1,read,base/'duplex') if online else ''
    data={}
    # One snapshot of all counters avoids eight separate driver queries.
    fields=[]
    for line in read('/proc/net/dev').splitlines():
        device,_,numbers=line.partition(':')
        if device.strip()==NIC:
            fields=numbers.split()
            break
    if len(fields)>=16 and all(n.isdigit() for n in fields):
        for i,key in enumerate(('bytes','packets','errors','dropped')):
            data['rx',key]=int(fields[i])
            data['tx',key]=int(fields[i+8])
    else:
        for key in ('bytes','packets','errors','dropped'):
            for name in ('rx','tx'):
                val=read(base/'statistics'/f'{name}_{key}')
                data[name,key]=int(val) if val.isdigit() else None
    # A missing interface or a counter reset is a gap, never a zero sample.
    window=previous.setdefault(NIC,deque())
    if not online:
        cache.pop('speed',None)
        cache.pop('duplex',None)
    if not online or (window and (t-window[-1][0]>2 or any(
            x is None or window[-1][1][k] is None or x<window[-1][1][k]
            for k,x in data.items() if k[1] in ('bytes','packets')))):
        window.clear()
    if online:
        window.append((t,data))
    while len(window)>2 and t-window[1][0]>=SMOOTH:
        window.popleft()
    old_t,old=window[0] if window else (t,{})
    def per_sec(name,key):
        a,b=data[name,key],old.get((name,key))
        if online and a is not None and b is not None and a>=b and t>old_t:
            return (a-b)/(t-old_t)
        return None
    rates={s:per_sec(s,'bytes') for s in ('rx','tx')}
    packets={s:per_sec(s,'packets') for s in ('rx','tx')}
    faults={s:per_sec(s,'errors') for s in ('rx','tx')}
    return online,speed,data,rates,packets,faults,duplex

last_check=-100
def services(t):
    global last_check,states,failed
    if t-last_check>=10:
        last_check=t
        def systemctl(*args):
            return subprocess.run(['systemctl','--no-pager','--plain','--no-legend',*args],
                timeout=2,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        try:
            st=systemctl('is-active',*SERVICES)
            fl=systemctl('list-units','--failed')
            states=st.stdout.split()
            if len(states)!=len(SERVICES) or fl.returncode:
                raise ValueError
            failed=[line.split()[0] for line in fl.stdout.splitlines() if line.strip()]
        except (ValueError,OSError,subprocess.TimeoutExpired):
            states=['unknown']*len(SERVICES)
            failed=[]
    return states,failed

def fmt(n):
    if n is None:
        return '—'
    for u in ['Б','КиБ','МиБ','ГиБ','ТиБ']:
        if n<1024 or u=='ТиБ':
            return (f'{n:.1f}' if .1<=n<100 and u!='Б' else f'{n:.0f}')+' '+u
        n/=1024

def duo(a,b):
    return f'{a/Gi:.1f} / {b/Gi:.1f} ГиБ'

def snapshot():
    t=time.monotonic()
    first='cpu' not in cache
    net=network(t)
    g=periodic('gpu',t,.25,gpu.sample,t)
    history(t,g.get('load'),net[3]['rx'],net[3]['tx'])
    cpu,tmp=periodic('cpu',t,.25,processors,t)
    if first:
        cpu=[None]*len(cpu)
        cache['cpu']=(cache['cpu'][0],(cpu,tmp))
    m=periodic('ram',t,.5,memory)
    disks=periodic('drives',t,3,lambda:[storage(p,t) for p in ('/','/srv/files')])
    tasks=periodic('processes',t,1,processes,t)
    st,fl=services(t)
    up=int(time.clock_gettime(time.CLOCK_BOOTTIME))
    warnings=[]
    if not net[0]: warnings.append('Нет связи по кабелю')
    elif any(net[5].values()): warnings.append('Ошибки Ethernet')
    elif any(net[2][s,'bytes'] is None for s in ('rx','tx')): warnings.append('Нет данных о трафике')
    if not g: warnings.append('Нет данных NVIDIA')
    elif g['load'] is None or g['temp'] is None: warnings.append('Нет данных датчика GPU')
    if tmp is None: warnings.append('Нет температуры CPU')
    if (tmp or 0)>=85: warnings.append('CPU ≥ 85°C')
    if (g.get('temp') or 0)>=83: warnings.append('GPU ≥ 83°C')
    if m[0]/m[1]>=.95: warnings.append('ОЗУ: доступно 5% или меньше')
    for path,d in zip(('/','/srv/files'),disks):
        if not d:
            warnings.append(path+' недоступен')
            continue
        a,b,_,raid,ro=d
        if ro: warnings.append(path+' только для чтения')
        if b<=.1*(a+b): warnings.append(path+' свободно 10% или меньше')
        if path=='/srv/files' and (not raid or raid[0]<raid[1] or raid[1]<2 or raid[3]!='raid1'):
            warnings.append('Проверьте RAID1')
    for name,status in zip(SERVICES.values(),st):
        if status!='active': warnings.append(name+' без подтверждения работы' if status=='unknown' else name+' не активна')
    if fl: warnings.append('Сбои systemd: '+', '.join(re.sub('[^A-Za-z0-9@_:.-]','?',s) for s in fl))
    return cpu,tmp,g,m,net,disks,st,tasks,up,warnings

class Canvas:
    def __init__(self,w,h):
        self.w,self.h=w,h
        self.surface=PANEL
        self.cells=[[(' ',WHITE,BLACK)]*w for _ in range(h)]
    def put(self,x,y,text,c=WHITE,b=None):
        if 0<=y<self.h and 0<=x<self.w:
            s=str(text)[:self.w-x]
            self.cells[y][x:x+len(s)]=[(ch,c,self.surface if b is None else b) for ch in s]
    def right(self,x,y,text,c=WHITE,b=None):
        self.put(x-len(text),y,text,c,b)
    def panel(self,x,y,w,h):
        fill=[(' ',WHITE,self.surface)]*w
        for row in range(y,y+h):
            self.cells[row][x:x+w]=fill
    def meter(self,x,y,w,pct,c):
        if pct is None:
            self.put(x,y,'·' * w,RULE)
            return
        take=max(0,min(w,round(pct*w/100)))
        self.put(x,y,bar*take,c)
        self.put(x+take,y,bar*(w-take),RULE)
    def big(self,x,y,text,c):
        for i in range(4):
            self.put(x,y+i,' '.join(digits[k][i] for k in text),c)
    def chart(self,x,y,k,scale):
        vals=list(HIST[k])[-SAMPLES:]
        bg=self.surface
        ticks=[('·',GRAPH,bg) if i%6==0 else (' ',WHITE,bg) for i in range(SAMPLES)]
        shades=[(ch,ACCENT[k],bg) for ch in levels]
        for j in range(4):
            self.cells[y+j][x:x+SAMPLES]=ticks
        for i,v in enumerate(vals):
            if v is None:
                continue
            height=min(40,max(1,round(40*v/max(1,scale))))
            xx=x+SAMPLES-len(vals)+i
            for j in range(4):
                n=height-j*10
                if n>0:
                    self.cells[y+3-j][xx]=shades[min(10,n)]
    @staticmethod
    def encoded(row):
        out=[]
        prev=None
        for ch,c,b in row:
            if prev!=(c,b):
                out.append(f'\033[0;{"1;" if c>7 else ""}{30+c%8};{40+b}m')
                prev=c,b
            out.append(ch)
        return ''.join(out)
    def lines(self):
        for row in self.cells:
            yield self.encoded(row)
    def delta(self,old):
        for y,row in enumerate(self.cells):
            if not old:
                yield f'\033[{y+1};1H'+self.encoded(row)
                continue
            before=old[y]
            if row==before: continue
            start=last=None
            for x,ch in enumerate(row):
                if before[x]==ch: continue
                if start is None:
                    start=x
                elif x-last>8:
                    yield f'\033[{y+1};{start+1}H'+self.encoded(row[start:last+1])
                    start=x
                last=x
            yield f'\033[{y+1};{start+1}H'+self.encoded(row[start:last+1])

def tone(pct,low=30,high=85):
    if pct is None: return MUTED
    if pct>=high: return RED
    if pct<=low: return GREEN
    return BRIGHT

def ratio(a,b):
    if a is not None and b:
        return 100*a/b

def number(a,unit='',places=0):
    return '—' if a is None else f'{a:.{places}f}'+unit

def speed_value(v):
    if v is None:
        return '-','Мбит/с'
    bits=v*8
    for divisor,unit in [(1e9,'Гбит/с'),(1e6,'Мбит/с'),(1e3,'Кбит/с'),(1,'бит/с')]:
        if bits>=divisor*.9995 or (bits==0 and divisor==1e6) or divisor==1:
            val=bits/divisor
            return number(val,'',0 if val>=99.95 or not val else 1 if val>=9.995 else 2),unit

def speed(v):
    return ' '.join(speed_value(v)) if v is not None else '—'

def large_speeds(rates, now):
    """Keep RX and TX in sync. Signal loss and recovery bypass the timer."""
    previous_pair = cache.get('large_speeds')
    if previous_pair:
        held = previous_pair[1]
        if any((held[k] is None) != (rates[k] is None) for k in ('rx', 'tx')):
            del cache['large_speeds']
    return periodic('large_speeds', now, LARGE_SPEED_INTERVAL, rates.copy)

def values(k):
    return [v for v in list(HIST[k])[-SAMPLES:] if v is not None]

def scale_for(peak):
    if peak<=0: return 125000
    base=10**int(math.floor(math.log10(peak*8)))
    return next(base*k/8 for k in (1,2,2.5,5,10) if base*k/8>=peak)

def raid_label(disks):
    raid=disks[1][3] if disks[1] else None
    if not raid: return 'RAID1   нет данных',RED
    ok,total,action,level=raid
    suffix={'idle':'','check':'  проверка','resync':'  синхронизация','recover':'  восстановление'}.get(action,'  '+action)
    return f'{level.upper()}   {ok}/{total}'+suffix, GREEN if ok==total and total>=2 and level=='raid1' else RED

def render(w,h,data):
    cpu,tmp,g,m,net,disks,st,tasks,up,warnings=data
    d=Canvas(w,h)
    time_label=datetime.now().strftime('%d.%m.%Y     %H:%M:%S')+'  НСК'
    uptime=f'{up//86400} д {up//3600%24:02} ч {up//60%60:02} мин'
    online,link,counts,rates,pps,faults,duplex=net
    capacity=link*125000 if link else None
    load=g.get('load')
    ram=ratio(*m[:2])
    temp=g.get('temp')
    vram=ratio(g.get('used'),g.get('total'))
    power=ratio(g.get('watts'),g.get('limit'))
    net_use={key:ratio(rates[key],capacity) for key in rates}
    alerts=warnings[int(time.monotonic()/6)%len(warnings)] if warnings else ''
    if w<160 or h<45:
        rows=[('UNIT-S    '+time_label,BRIGHT),(alerts or 'Сбоев нет', RED if warnings else GREEN),
              ('GPU       '+number(load,'%')+'    '+number(temp,'°C')+'    '+number(g.get('watts'),' Вт'),tone(load)),
              ('VRAM      '+(duo(g['used'],g['total']) if vram is not None else '—'),tone(vram,30,95)),
              ('Ethernet  '+(number(link,' Мбит/с') if online else 'Нет связи'),WHITE if online else RED),
              ('Приём     '+speed(rates['rx']),tone(net_use['rx'])),
              ('Передача  '+speed(rates['tx']),tone(net_use['tx'])),
              ('CPU       '+number(cpu[0],'%')+'    '+number(tmp,'°C'),tone(cpu[0])),
              ('ОЗУ       '+duo(*m[:2]),tone(ram,30,95)),
              ('Службы    '+str(st.count('active'))+' / '+str(len(st)),GREEN if all(s=='active' for s in st) else RED)]
        rows.extend((f'{name:17} {p:6.1f}%  {fmt(r):>10}',RED if p>=85 else PROC) for p,r,name,_ in tasks[:5])
        rows.append(raid_label(disks))
        for label,s in zip(['/','/srv/files'],disks):
            rows.append((label.ljust(13)+(f'{fmt(s[1])} свободно' if s else '—'),WHITE if s else RED))
        for i,(text,c) in enumerate(rows): d.put(1,i,text,c,BLACK)
        return d
    a=(w-156)//2
    b=a+156
    # Margins remain stable as numbers change width.
    d.put(a,1,'  UNIT-S  ',BLACK,WHITE)
    d.put(a+13,1,'DEBIAN 13',WHITE,BLACK)
    d.put(a+26,1,'В работе   '+uptime,MUTED,BLACK)
    if warnings:
        d.put(a+53,1,('!  '+alerts)[:68],RED,BLACK)
    else:
        d.put(a+71,1,dot,GREEN,BLACK)
        d.put(a+74,1,'СБОЕВ НЕТ',WHITE,BLACK)
    d.right(b,1,time_label,BRIGHT,BLACK)
    x=a+2
    r=x+73
    xx=x+79
    rr=xx+73
    for start in (x,xx):
        d.surface=GPU_BG if start==x else PANEL
        d.panel(start-2,3,77,23)
        d.put(start,5,'─'*73,RULE)
    d.surface=GPU_BG
    d.put(x,4,'ВИДЕОКАРТА',GPU)
    d.put(x+14,4,'NVIDIA GeForce RTX 3060',MUTED)
    d.right(r,4,'Режим   —' if g.get('state') is None else f'Режим   P{g["state"]:.0f}',MUTED)
    d.put(x,6,'ЗАГРУЗКА GPU',GPU)
    d.big(x,8,'-' if load is None else number(load,'%'),tone(load))
    vals=values('gpu')
    d.put(x+28,6,f'Последние {SAMPLES*STEP} с',MUTED)
    if vals:
        mean,peak=gpu_stats or (sum(vals)/len(vals),max(vals))
        d.right(r,6,'Средняя  '+number(mean,'%')+'     Пик  '+number(peak,'%'),MUTED)
    d.chart(x+28,8,'gpu',100)
    vram_text=duo(g['used'],g['total']) if vram is not None else '—'
    draw=number(g.get('watts'))
    watts=(draw+' / '+number(g.get('limit'),' Вт')) if power is not None else number(g.get('watts'),' Вт')
    for j,(label,pct,text,col) in enumerate((
        ('Видеопамять',vram,vram_text,tone(vram,30,95)),
        ('Активность памяти',g.get('memload'),number(g.get('memload'),'%'),tone(g.get('memload'))),
        ('Температура',temp,number(temp,'°C'),tone(temp,65,83)),
        ('Потребление',power,watts,tone(power)),
        ('Вентилятор',g.get('fan'),number(g.get('fan'),'%'),tone(g.get('fan'),30,90)))):
        y=13+2*j
        d.put(x,y,label,WHITE)
        d.meter(x+19,y,33,pct,RED if col==RED else GPU)
        d.right(r,y,text,col)
    d.put(x,23,'─'*73,RULE)
    d.put(x,24,'Частота ядра',MUTED)
    d.put(x+15,24,number(g.get('core'),' МГц'),WHITE)
    d.put(x+49,24,'Частота памяти',MUTED)
    d.right(r,24,number(g.get('memory'),' МГц'),WHITE)
    # The charts share a scale. Link utilization always uses the physical link.
    d.surface=PANEL
    d.put(xx,4,'СЕТЬ',BRIGHT)
    d.put(xx+8,4,NIC,MUTED)
    state=number(link,' Мбит/с') if link else 'Скорость неизвестна'
    if online and duplex=='full': state+='   ·   Полный дуплекс'
    if not online: state='Нет связи'
    d.right(rr,4,state,WHITE if online else RED)
    d.put(rr-len(state)-3,4,dot,GREEN if online else RED)
    peaks={key:max(values(key),default=None) for key in ('rx','tx')}
    scale=scale_for(max(v or 0 for v in peaks.values()))
    shown=large_speeds(rates,time.monotonic())
    for i,(key,label) in enumerate([('rx','ПРИЁМ'),('tx','ПЕРЕДАЧА')]):
        y=6+i*9
        d.surface=RX_BG if i==0 else TX_BG
        d.panel(xx-2,y,77,8)
        accent=ACCENT[key]
        val,unit=speed_value(shown[key])
        large_color=tone(ratio(shown[key],capacity))
        percent=net_use[key]
        col=tone(percent)
        d.put(xx,y,arrows[i],accent)
        d.put(xx+3,y,label,accent)
        d.put(xx+14,y,unit,accent)
        d.put(xx+28,y,f'Последние {SAMPLES*STEP} с',MUTED)
        d.right(rr,y,'Пик  '+speed(peaks[key]),MUTED)
        d.big(xx,y+2,val,RED if large_color==RED else MUTED if shown[key] is None else accent)
        d.chart(xx+28,y+2,key,scale)
        d.put(xx,y+7,'Загрузка',WHITE)
        d.put(xx+10,y+7,number(percent,'%',1),col)
        d.put(xx+28,y+7,number(pps[key],' пак./с'),MUTED)
        d.right(rr,y+7,'Всего  '+fmt(counts[key,'bytes']),MUTED)
    d.surface=PANEL
    d.put(xx,14,'─'*73,RULE)
    d.put(xx,23,'─'*73,RULE)
    d.put(xx,24,'Шкала  0 — '+speed(scale),MUTED)
    for k,title,offset in [('errors','Ошибки',33),('dropped','Отброшено',53)]:
        vals=[counts[name,k] for name in ('rx','tx')]
        total=sum(vals) if None not in vals else None
        d.put(xx+offset,24,title,MUTED)
        d.put(xx+offset+len(title)+2,24,number(total),RED if k=='errors' and any(faults.values()) else WHITE)
    # Secondary metrics, top processes and unit state.
    p=a+56
    s=a+113
    d.panel(a,27,52,13)
    d.panel(p-2,27,55,13)
    d.panel(s-2,27,45,13)
    d.put(x,28,'CPU',BRIGHT)
    d.put(x+6,28,'Xeon E5-2670 v3',MUTED)
    d.right(x+38,28,number(tmp,'°C'),tone(tmp,65,85))
    d.right(x+48,28,number(cpu[0],'%'),tone(cpu[0]))
    for j,v in enumerate(cpu[1:25]):
        d.put(x+j*2,30,levels[max(1,min(10,round(v/10)))] if v is not None else '·',RED if (v or 0)>=85 else LIGHT)
    d.put(x,32,'24 потока',MUTED)
    d.right(x+48,32,'1 / 5 / 15 мин    '+'  '.join(periodic('loadavg',time.monotonic(),1,read,'/proc/loadavg').split()[:3]),MUTED)
    d.put(x,33,'─'*48,RULE)
    d.put(x,34,'ОЗУ',BRIGHT)
    d.put(x+6,34,duo(*m[:2]),WHITE)
    d.right(x+48,34,number(ram,'%'),tone(ram,30,95))
    d.meter(x,36,48,ram,RED if ram>=95 else LIGHT)
    d.put(x,38,'Доступно  '+fmt(m[1]-m[0]),MUTED)
    d.right(x+48,38,'Swap  '+duo(*m[2:]),MUTED)
    d.put(p,28,'ПРОЦЕССЫ',PROC)
    d.right(p+51,28,'100% CPU = 1 поток',MUTED)
    d.put(p,29,'─'*51,RULE)
    d.put(p,30,'Имя',MUTED)
    for offset,title in [(25,'PID'),(13,'CPU'),(0,'ОЗУ (RSS)')]:
        d.right(p+51-offset,30,title,MUTED)
    for y,(pct,rss,name,pid) in enumerate(tasks[:7],32):
        d.put(p,y,name[:17],PROC)
        d.right(p+26,y,pid,MUTED)
        d.right(p+38,y,f'{pct:.1f}%',RED if pct>=85 else WHITE if pct>=1 else MUTED)
        d.right(p+51,y,fmt(rss),RED if rss>=.85*m[1] else WHITE if rss>=Gi else MUTED)
    d.put(s,28,'СЛУЖБЫ',BRIGHT)
    d.right(s+41,28,f'Активны   {st.count("active")} / {len(st)}',WHITE if st.count('active')==len(st) else RED)
    d.put(s,29,'─'*41,RULE)
    for i,(name,status) in enumerate(list(zip(SERVICES.values(),st))[n] for n in (0,3,1,2,4,5)):
        y=31+i+(i//2)
        c=GREEN if status=='active' else MUTED if status in ('activating','unknown') else RED
        d.put(s,y,dot,c)
        d.put(s+3,y,name)
        d.right(s+41,y,{'active':'работает','inactive':'остановлена','failed':'сбой','activating':'запуск','unknown':'нет данных'}.get(status,status),MUTED if c!=RED else RED)
    d.panel(a,41,156,3)
    d.put(x,42,'ДИСКИ',MUTED)
    for pos,label,drive in zip([x+10,x+62],['/','/srv/files'],disks):
        d.put(pos,42,label)
        if drive:
            used,free,_,_,ro=drive
            full=100*used/max(1,used+free)
            d.put(pos+len(label)+3,42,f'{full:.0f}% занято   ·   свободно {fmt(free)}',RED if full>=90 or ro else MUTED)
        else:
            d.put(pos+len(label)+3,42,'Недоступно',RED)
    label,c=raid_label(disks)
    d.right(rr,42,label,c)
    return d

def notify(msg):
    if 'NOTIFY_SOCKET' in os.environ:
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sock:
            sock.sendto(msg.encode(),os.environ['NOTIFY_SOCKET'].replace('@','\0',1))

def main():
    preview='--preview' in sys.argv
    if not preview:
        tty=termios.tcgetattr(1)
        tty[0] &= ~termios.IXON
        tty[3] &= ~(termios.ECHO|termios.ISIG)
        termios.tcsetattr(1,termios.TCSANOW,tty)
    old=[]
    refresh=watch=0
    due=time.monotonic()
    size=None
    while True:
        t=time.monotonic()
        data=snapshot()
        if preview:
            w,h=(map(int,sys.argv[2:4]) if len(sys.argv)>3 else (160,45))
        else:
            w,h=os.get_terminal_size(1)
        frame=render(w,h,data)
        if preview:
            print('\n'.join(''.join(cell[0] for cell in row) for row in frame.cells))
            return
        output=[]
        if t>=refresh or size!=(w,h):
            output.append('\033%G\033[?25l\033[?7l'+''.join(f'\033]P{i:x}{rgb}' for i,rgb in enumerate(COLORS)))
            refresh=t+30
            old=[]
        size=(w,h)
        output.extend(frame.delta(old))
        if output:
            sys.stdout.write(''.join(output)+'\033[0m')
            sys.stdout.flush()
        old=frame.cells
        if t>=watch:
            notify('WATCHDOG=1')
            watch=t+2.
        due+=FRAME
        now=time.monotonic()
        if due<=now:
            due+=FRAME*(1+int((now-due)/FRAME))
        time.sleep(due-now)
if __name__=='__main__':
    main()
