"""Deterministic primitives for AI Trading Lab Independent Replay v0.2.

This module is an independent implementation. It is not a reproduction of the
unavailable historical executable or event ledger. All timestamps are UTC ms.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Iterable
import hashlib

@dataclass(frozen=True)
class Candle:
    open_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    quote_volume: float
    close_time: int

    @classmethod
    def from_binance(cls, row):
        return cls(int(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5]), float(row[7]), int(row[6]))

def validate_candles(candles: Iterable[Candle], interval_ms: int):
    rows = sorted(candles, key=lambda x: x.open_time)
    if len({x.open_time for x in rows}) != len(rows): raise ValueError("duplicate candle open_time")
    gaps=[]
    for a,b in zip(rows,rows[1:]):
        if b.open_time-a.open_time != interval_ms: gaps.append((a.open_time,b.open_time))
    for c in rows:
        if not all(v>0 for v in (c.open,c.high,c.low,c.close)) or c.high<max(c.open,c.close) or c.low>min(c.open,c.close): raise ValueError(f"invalid OHLC at {c.open_time}")
        if c.quote_volume<0 or c.close_time<c.open_time: raise ValueError(f"invalid volume/time at {c.open_time}")
    return rows,gaps

def ema(values,n):
    out=[None]*len(values)
    if len(values)<n:return out
    prev=sum(values[:n])/n; out[n-1]=prev; alpha=2.0/(n+1)
    for i in range(n,len(values)):
        prev=values[i]*alpha+prev*(1-alpha); out[i]=prev
    return out

def atr(candles,n=14):
    tr=[]
    for i,c in enumerate(candles): tr.append(c.high-c.low if i==0 else max(c.high-c.low,abs(c.high-candles[i-1].close),abs(c.low-candles[i-1].close)))
    out=[None]*len(tr)
    if len(tr)<n:return out
    prev=sum(tr[:n])/n; out[n-1]=prev
    for i in range(n,len(tr)): prev=(prev*(n-1)+tr[i])/n; out[i]=prev
    return out

def rsi(closes,n=14):
    out=[None]*len(closes)
    if len(closes)<=n:return out
    ch=[closes[i]-closes[i-1] for i in range(1,len(closes))]
    gains=[max(x,0) for x in ch]; losses=[max(-x,0) for x in ch]
    ag=sum(gains[:n])/n; al=sum(losses[:n])/n
    def calc(g,l): return 100.0 if l==0 else 100.0-100.0/(1.0+g/l)
    out[n]=calc(ag,al)
    for i in range(n,len(ch)): ag=(ag*(n-1)+gains[i])/n; al=(al*(n-1)+losses[i])/n; out[i+1]=calc(ag,al)
    return out

def relative_volume(candles,i,recent=4,prior=16):
    if i<recent+prior-1:return None
    a=candles[i-recent+1:i+1]; b=candles[i-recent-prior+1:i-recent+1]
    den=sum(x.quote_volume for x in b)/prior
    return None if den<=0 else (sum(x.quote_volume for x in a)/recent)/den

def rolling_high(values,end_exclusive,n): return None if end_exclusive<n else max(values[end_exclusive-n:end_exclusive])
def rolling_low(values,end_exclusive,n): return None if end_exclusive<n else min(values[end_exclusive-n:end_exclusive])

def regime_4h(candles,i,ema50,atr14):
    if i<10 or ema50[i] is None or ema50[i-10] is None or atr14[i] is None:return None,None
    c=candles[i]
    trend="Bull" if c.close>ema50[i] and ema50[i]>ema50[i-10] else ("Bear" if c.close<ema50[i] and ema50[i]<ema50[i-10] else "Sideways")
    vals=[atr14[j]/candles[j].close for j in range(max(0,i-540),i) if atr14[j] is not None and candles[j].close>0]
    if len(vals)!=540:return trend,None
    rank=sum(v<atr14[i]/c.close for v in vals)/len(vals)
    return trend,("High" if rank>=.8 else ("Low" if rank<=.2 else "Normal"))

def net_return(entry_raw,exit_raw,slippage_bps,fee_bps=10,exit_reason=""):
    slip=slippage_bps/10000.0; fee=fee_bps/10000.0
    entry=entry_raw*(1+slip); exitp=exit_raw*(1-slip)
    return {"entry_fill":entry,"exit_fill":exitp,"gross_return":exit_raw/entry_raw-1,"net_return":(exitp*(1-fee))/(entry*(1+fee))-1,"entry_fee_bps":fee_bps,"exit_fee_bps":fee_bps,"slippage_bps_per_side":slippage_bps,"exit_reason":exit_reason}

def simulate_long(candles,entry_i,stop,horizon_bars,slippage_bps,fee_bps=10):
    entry_raw=candles[entry_i].open; entry_fill=entry_raw*(1+slippage_bps/10000)
    if stop>=entry_fill:return {"status":"REJECTED","reason":"STOP_NOT_BELOW_ENTRY"}
    target=entry_fill+2*(entry_fill-stop); end=min(len(candles)-1,entry_i+horizon_bars)
    for j in range(entry_i,end+1):
        c=candles[j]
        if c.open<=stop: exit_raw=c.open; reason="GAP_STOP"; break
        if c.open>=target: exit_raw=target; reason="TARGET_GAP_CAPPED"; break
        if c.low<=stop: exit_raw=stop; reason="STOP"; break
        if c.high>=target: exit_raw=target; reason="TARGET"; break
    else:
        exit_raw=candles[end].close; reason="TIME_EXIT" if end==entry_i+horizon_bars else "DATA_END_PENDING"
    if reason=="DATA_END_PENDING":return {"status":"MATURITY_PENDING","entry_index":entry_i,"last_available_index":end,"stop":stop,"target":target}
    out=net_return(entry_raw,exit_raw,slippage_bps,fee_bps,reason); out.update(status="CLOSED",entry_index=entry_i,exit_index=j,stop=stop,target=target,raw_entry=entry_raw,raw_exit=exit_raw)
    return out

def dataset_sha256(rows):
    payload="\\n".join(",".join(str(getattr(c,k)) for k in c.__dataclass_fields__) for c in rows)
    return hashlib.sha256(payload.encode()).hexdigest()

def metrics(trades):
    closed=[x for x in trades if x.get("status")=="CLOSED"]; wins=[x["net_return"] for x in closed if x["net_return"]>0]; losses=[x["net_return"] for x in closed if x["net_return"]<0]
    total=sum(x["net_return"] for x in closed); gp=sum(wins); gl=abs(sum(losses))
    import math
    return {"closed_trades":len(closed),"pending":sum(x.get("status")=="MATURITY_PENDING" for x in trades),"rejected":sum(x.get("status")=="REJECTED" for x in trades),"mean_net_return":total/len(closed) if closed else None,"profit_factor":gp/gl if gl else (None if not gp else float("inf")),"win_rate":len(wins)/len(closed) if closed else None,"total_compounded_net_return":math.prod(1+x["net_return"] for x in closed)-1 if closed else None}
