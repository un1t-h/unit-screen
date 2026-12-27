#!/usr/bin/python3
"""Read-only Linux VT dashboard for unit-s. No input, network listeners or config writes."""
import ctypes as C
import glob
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
STEP = 2
PAGES = os.sysconf('SC_PAGE_SIZE')
HZ = os.sysconf('SC_CLK_TCK')
BLACK, RED, GREEN, GOLD, PANEL, LILAC, CYAN, WHITE = range(8)
MUTED, BRIGHT = 8, 15
COLORS = '080f19 ff696e 64e6ac ffca69 132233 c19aff 57dfff e3edf7 8faac1 ff9999 80efbd ffe799 81afff d6bbff 94eaff ffffff'.split()
DIGITS = ('75557','26227','71747','71717','55711','74717','74757','71111','75757','75717','00070')
HIST = defaultdict(lambda:deque(maxlen=180))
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
                if not getattr(self.lib,'nvmlDeviceGet'+fn)(h,*args,C.byref(v)):
                    return v
                raise ValueError
            mem=query('MemoryInfo',C.c_ulonglong*3)
            return dict(load=query('UtilizationRates',C.c_uint*2)[0],
                        temp=query('Temperature',C.c_uint,0).value, used=mem[2], total=mem[0],
                        watts=query('PowerUsage').value/1000, fan=query('FanSpeed').value)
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
            left,right=read('/proc/'+pid+'/stat').rsplit(')',1)
            f=right.split()
            rss=int(f[21])*PAGES
            if not rss or int(pid)==os.getpid():
                continue
            key=pid,f[19]
            ticks=int(f[11])+int(f[12])
            table[key]=ticks
            pct=max(0,ticks-old.get(key,ticks))*100/HZ/max(.01,t-old_t)
            name=re.sub('[^a-zA-Z0-9_.:+@/-]', '?',left.split('(',1)[1])
            procs.append((pct,rss,name,pid))
        except (ValueError,IndexError):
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
    speed=read(base/'speed')
    data=[int(read(base/'statistics'/(s+'_bytes'),'0')) for s in ('rx','tx')]
    return online,speed,data,rate(NIC,data,t)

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
    cpu,tmp=processors(t)
    g=gpu.sample(t)
    m=memory()
    net=network(t)
    disks=[storage(p,t) for p in ('/','/srv/files')]
    st,fl=services(t)
    tasks=processes(t)
    for k,v in [('cpu',cpu[0]),('gpu',g.get('load',0)),('ram',100*m[0]/m[1]),('rx',net[3][0]),('tx',net[3][1])]:
        HIST[k].append(v)
    up=int(float(read('/proc/uptime').split()[0]))
    warnings=[]
    if not net[0]: warnings.append('Нет связи по кабелю')
    if not g: warnings.append('Нет данных NVIDIA')
    if tmp is None: warnings.append('Нет температуры CPU')
    if (tmp or 0)>=85: warnings.append('CPU ≥ 85°C')
    if g.get('temp',0)>=83: warnings.append('GPU ≥ 83°C')
    if m[0]/m[1]>.95: warnings.append('Свободно менее 5% ОЗУ')
    for path,d in zip(('/','/srv/files'),disks):
        if not d:
            warnings.append(path+' недоступен')
            continue
        a,b,_,raid,ro=d
        if ro: warnings.append(path+' только для чтения')
        if b<.1*(a+b): warnings.append(path+' свободно менее 10%')
        if path=='/srv/files' and (not raid or raid[0]<raid[1] or raid[1]<2 or raid[3]!='raid1'):
            warnings.append('Проверьте RAID1')
    for name,status in zip(SERVICES.values(),st):
        if status!='active': warnings.append(name+' без подтверждения работы' if status=='unknown' else name+' не активна')
    if fl: warnings.append('Сбои systemd: '+', '.join(re.sub('[^A-Za-z0-9@_:.-]','?',s) for s in fl))
    return cpu,tmp,g,m,net,disks,st,tasks,up,warnings

class Canvas:
    def __init__(self,w,h):
        self.w,self.h=w,h
        self.cells=[[(' ',WHITE,BLACK)]*w for _ in range(h)]
    def put(self,x,y,text,c=WHITE,b=PANEL):
        if 0<=y<self.h and 0<=x<self.w:
            s=str(text)[:self.w-x]
            self.cells[y][x:x+len(s)]=[(ch,c,b) for ch in s]
    def right(self,x,y,text,c=WHITE,b=PANEL):
        self.put(x-len(text),y,text,c,b)
    def panel(self,x,y,w,h):
        for row in range(y,y+h):
            self.put(x,row,' '*w)
    def bar(self,x,y,w,frac,c):
        used=min(w,max(0,round(w*frac)))
        self.put(x,y,'█'*used,c)
        self.put(x+used,y,'░'*(w-used),MUTED)
    def big(self,x,y,value,c):
        s='-' if value is None else str(round(value))
        for i,k in enumerate(s):
            for j,bits in enumerate(DIGITS[10 if k=='-' else int(k)]):
                self.put(x+i*7,y+j,''.join('██' if int(bits)&b else '  ' for b in (4,2,1)),c)
        if value is not None:
            self.put(x+len(s)*7,y+4,'%',c)
    def plot(self,x,y,w,h,k,c,scale):
        vals=list(HIST[k])[-w:]
        for j in range(h):
            self.put(x,y+j,('·'+' '*4)*((w-1)//5)+'·',MUTED)
        for i,v in enumerate(vals):
            height=h*v/max(1,scale)
            for j in range(h):
                level=height-j
                if level>0 or j==0:
                    ch='█' if level>=.72 else '▒' if level>=.32 else '░' if level>=.09 else '─'
                    self.put(x+w-len(vals)+i,y+h-1-j,ch,c)
    def lines(self):
        for row in self.cells:
            out=[]
            prev=None
            for ch,c,b in row:
                if prev!=(c,b):
                    out.append(f'\033[0;{"1;" if c>7 else ""}{30+c%8};{40+b}m')
                    prev=c,b
                out.append(ch)
            yield ''.join(out)

def render(w,h,data):
    cpu,tmp,g,m,net,disks,st,tasks,up,warnings=data
    d=Canvas(w,h)
    now=datetime.now()
    time_label=now.strftime('%d.%m.%Y    %H:%M:%S')+'  НСК'
    uptime=f'{up//86400} д {up//3600%24:02} ч {up//60%60:02} мин'
    status=f'●  ВНИМАНИЕ  {len(warnings)}' if warnings else '●  В НОРМЕ'
    sc=GOLD if warnings else GREEN
    def heat(v,lim):
        if v is None: return '—',MUTED
        return f'{v:.0f}°C',RED if v>=lim else GOLD if v>=lim-10 else WHITE
    if w<160 or h<45:
        rows=[('UNIT-S     '+status+'     '+time_label,sc),('В работе   '+uptime,WHITE),
              (f'CPU    {cpu[0]:3.0f}%   {heat(tmp,85)[0]}',CYAN),
              (f'GPU    {g["load"]:3.0f}%   {heat(g["temp"],83)[0]}    VRAM   '+duo(g['used'],g['total']) if g else 'GPU    —',LILAC),
              ('ОЗУ    '+duo(*m[:2])+'    Swap   '+duo(*m[2:]),GREEN)]
        for label,s in zip(['/','/srv/files'],disks):
            rows.append((label.ljust(13)+(f'{fmt(s[1])} свободно' if s else '—'),WHITE))
        rows.extend([('Сеть    ↓ '+fmt(net[3][0])+'/с    ↑ '+fmt(net[3][1])+'/с',CYAN),
                     ('Службы  '+str(st.count('active'))+' / '+str(len(st)),WHITE)])
        rows.extend((s,GOLD) for s in warnings)
        rows.extend((f'{name:18} {p:6.1f}%  {fmt(r):>10}',WHITE) for p,r,name,_ in tasks[:8])
        for i,(text,c) in enumerate(rows): d.put(1,i,text,c,BLACK)
        return d
    card=min(66,(w-10)//3)
    a=(w-(3*card+4))//2
    width=3*card+4
    b=a+width
    half=(width-2)//2
    mid=a+half+2
    d.put(a,1,'  UNIT-S  ',BLACK,CYAN)
    d.put(a+13,1,'DEBIAN 13',WHITE,BLACK)
    d.put(a+27,1,'В работе   '+uptime,MUTED,BLACK)
    d.put(w//2-len(status)//2,1,status,sc,BLACK)
    d.right(b,1,time_label,BRIGHT,BLACK)
    for i,(name,model,k,v,c) in enumerate([
            ('CPU','Xeon E5-2670 v3','cpu',cpu[0],CYAN),
            ('GPU','GeForce RTX 3060','gpu',g.get('load'),LILAC),
            ('ОЗУ','Оперативная память','ram',100*m[0]/m[1],GREEN)]):
        start=a+i*(card+2)
        d.panel(start,3,card,11)
        x=start+2
        end=start+card-2
        d.put(x,4,name,c)
        d.put(x+6,4,model)
        if i<2:
            text,col=heat(tmp if i==0 else g.get('temp'),85 if i==0 else 83)
            d.right(end,4,text,col)
        else:
            d.right(end,4,fmt(m[1]),WHITE)
        d.big(x,6,v,c)
        if v is not None:
            d.plot(x+23,6,end-x-23,5,k,c,100)
        if i==0:
            d.put(x,12,f'{len(cpu)-1} потока',MUTED)
            d.right(end,12,''.join('█' if v>=65 else '▒' if v>=30 else '░' if v>=5 else '·' for v in cpu[1:25]),c)
        if i==1 and g:
            d.put(x,12,'VRAM  '+duo(g['used'],g['total']),WHITE)
            d.right(end,12,f'{g["watts"]:.0f} Вт   Вент. {g["fan"]}%',MUTED)
        if i==2:
            d.put(x,12,'Занято  '+fmt(m[0]))
            d.right(end,12,'Доступно  '+fmt(m[1]-m[0]),MUTED)
    for start,size in [(a,half),(mid,b-mid)]:
        d.panel(start,15,size,12)
        d.panel(start,28,size,13)
    x=a+2
    end=a+half-2
    d.put(x,16,'ДИСКИ',CYAN)
    raid=disks[1][3] if disks[1] else None
    if raid:
        ok,total,action,level=raid
        state={'idle':'','check':'  ·  проверка','resync':'  ·  синхронизация','recover':'  ·  восстановление'}.get(action,'  ·  '+action)
        d.right(end,16,f'{level.upper()}   {ok}/{total} диска'+state,GREEN if ok==total and total>=2 and level=='raid1' else RED)
    else:
        d.right(end,16,'RAID1   нет данных',RED)
    for title,y,s in zip(['Система   /','Файлы     /srv/files'],[18,23],disks):
        d.put(x,y,title)
        if not s:
            d.right(end,y,'НЕДОСТУПНО',RED)
            continue
        used,free,io,_,ro=s
        frac=used/max(1,used+free)
        col=RED if frac>.9 or ro else GOLD if frac>.8 else CYAN
        d.right(end,y,f'{fmt(free)} свободно     {frac:3.0%} занято',col)
        d.bar(x,y+1,end-x,frac,col)
        d.put(x,y+2,'Занято  '+fmt(used),MUTED)
        d.right(end,y+2,'Чтение  '+fmt(io[0])+'/с     Запись  '+fmt(io[1])+'/с',MUTED)
    x2=mid+2
    end2=b-2
    d.put(x2,16,'СЕТЬ',CYAN)
    d.put(x2+8,16,NIC,MUTED)
    online,speed,totals,rates=net
    d.right(end2,16,(speed+' Мбит/с' if speed.isdigit() else 'Подключено') if online else 'Нет связи',GREEN if online else RED)
    for j,(k,title,col) in enumerate([('rx','↓  Приём',CYAN),('tx','↑  Передача',LILAC)]):
        length=(end2-x2-4)//2
        xx=x2+(length+4)*j
        finish=xx+length
        d.put(xx,18,title,col)
        d.right(finish,18,fmt(rates[j])+'/с')
        peak=max(list(HIST[k])[-length:])
        d.plot(xx,20,length,4,k,col,peak)
        d.put(xx,25,fmt(totals[j]),MUTED)
        d.right(finish,25,'Пик  '+fmt(peak)+'/с',MUTED)
    d.put(x,29,'ПРОЦЕССЫ',CYAN)
    d.right(end,29,'100% CPU = 1 поток',MUTED)
    d.put(x,31,'Имя',MUTED)
    for offset,title in [(33,'PID'),(17,'CPU'),(0,'ОЗУ (RSS)')]:
        d.right(end-offset,31,title,MUTED)
    for y,(pct,rss,name,pid) in enumerate(tasks[:7],32):
        d.put(x,y,name[:20])
        d.right(end-33,y,pid,MUTED)
        d.right(end-17,y,f'{pct:.1f}%',CYAN if pct>1 else WHITE)
        d.right(end,y,fmt(rss),GREEN if rss>Gi else WHITE)
    d.put(x2,29,'СЛУЖБЫ',CYAN)
    d.right(end2,29,f'Активны   {st.count("active")} / {len(st)}',GREEN if st.count('active')==len(st) else GOLD)
    for i,(name,s) in enumerate(zip(SERVICES.values(),st)):
        xx=x2+(end2-x2+5)//2*(i//3)
        y=31+(i%3)*2
        d.put(xx,y,'●',GREEN if s=='active' else RED)
        d.put(xx+3,y,name)
        d.right(xx+31,y,{'active':'работает','inactive':'остановлена','failed':'сбой','activating':'запуск','unknown':'нет данных'}.get(s,s),MUTED if s=='active' else GOLD)
    d.put(x2,37,'─'*(end2-x2),MUTED)
    d.put(x2,39,'Подкачка  '+duo(*m[2:]),MUTED)
    d.right(end2,39,'Нагрузка  1/5/15 мин    '+'  '.join(read('/proc/loadavg').split()[:3]),MUTED)
    if warnings:
        d.put(a,43,('▲  '+warnings[int(time.monotonic()/6)%len(warnings)])[:width],GOLD,BLACK)
    else:
        d.put(a,43,'Обновление каждые 2 с     Графики CPU / GPU / ОЗУ за '+str((card-27)*STEP)+' с',MUTED,BLACK)
        d.right(b,43,'Сеть   всего с запуска  ·  пик за '+str(length*STEP)+' с',MUTED,BLACK)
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
    refresh=0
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
        if t>=refresh or len(old)!=h:
            output.append('\033%G\033[?25l\033[?7l'+''.join(f'\033]P{i:x}{rgb}' for i,rgb in enumerate(COLORS)))
            refresh=t+30
            old=[]
        lines=list(frame.lines())
        for i,line in enumerate(lines):
            if not old or line!=old[i]:
                output.append(f'\033[{i+1};1H'+line)
        sys.stdout.write(''.join(output)+'\033[0m')
        sys.stdout.flush()
        old=lines
        notify('WATCHDOG=1')
        time.sleep(max(.1,STEP-(time.monotonic()-t)))
if __name__=='__main__':
    main()
