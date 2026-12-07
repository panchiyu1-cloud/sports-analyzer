import json, gzip, os, numpy as np, datetime as dt
from zoneinfo import ZoneInfo
NY=ZoneInfo('America/New_York'); TP=ZoneInfo('Asia/Taipei')
def read_long(folder):
    """cfd-long-data 分支的格式：report.json + <id>.csv.gz（t,o,h,l,c,v）。回傳和原本 read_klines 一樣的商品清單。"""
    rep=json.load(open(os.path.join(folder,'report.json'),encoding='utf-8')); inst=[]
    for iid,info in rep['inst'].items():
        p=os.path.join(folder,iid+'.csv.gz')
        if not os.path.exists(p): continue
        a=np.loadtxt(gzip.open(p,'rt'),delimiter=',',ndmin=2)
        x={'id':iid,'cls':info['cls'],'src':info['src'],'tf':'1h','n':len(a)}
        x['t']=a[:,0].astype(np.int64); x['o']=a[:,1]; x['h']=a[:,2]; x['l']=a[:,3]; x['c']=a[:,4]; x['v']=a[:,5]; x['b']=np.full(len(a),np.nan)
        inst.append(x)
    return rep,inst
def ny_parts(t):
    d=dt.datetime.fromtimestamp(int(t),NY); return d.weekday(), d.hour+d.minute/60   # Mon=0..Sun=6
def closed(cls,t):
    """IG-style weekend closure in New York time (from the page's Mkt.sched)."""
    wd,h=ny_parts(t)
    if cls=='crypto':
        return (wd==4 and h>=17) or (wd==5 and h<3)
    if cls=='fx':
        return (wd==4 and h>=17) or wd==5 or (wd==6 and h<16)
    if cls in('metal','cmdty','index'):
        return (wd==4 and h>=17) or wd==5 or (wd==6 and h<18)
    if cls in('stock','etf'):
        return (wd==4 and h>=20) or wd==5 or (wd==6 and h<20)
    return False
