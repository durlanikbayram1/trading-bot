"""FINNHUB / IEX / SIP KARŞILAŞTIRMA (sadece okuma; emir göndermez)
Bot'un kaydettiği Finnhub 1 dk mumlarını, aynı hisse+dakika için Alpaca IEX (ücretsiz) ve SIP (tüm piyasa) mumlarıyla
karşılaştırır: hacim kapsamı (% SIP), mum var/yok oranı, kapanış fiyat farkı ve %2+ hareketin hangi kaynakta görüldüğü.
"""
import os
import json
import pandas as pd
import bot
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.data.enums import DataFeed

NY = bot.NY
TARIH = os.environ.get("TARIH") or pd.Timestamp.now(tz=NY).strftime("%Y-%m-%d")
trading, veri = bot.istemciler()
cikti = []
yaz = lambda *a: cikti.append(" ".join(str(x) for x in a))


def mumlar(sem, bas, son, feed):
    parca = []
    for i in range(0, len(sem), 100):
        b = veri.get_stock_bars(StockBarsRequest(symbol_or_symbols=sem[i:i + 100], timeframe=TimeFrame.Minute,
                                                 start=bas.to_pydatetime(), end=son.to_pydatetime(), feed=feed)).df
        if b is not None and not b.empty:
            parca.append(b)
    b = pd.concat(parca).reset_index()
    b["zaman"] = b["timestamp"].dt.tz_convert(NY).dt.strftime("%Y-%m-%d %H:%M")
    return b.rename(columns={"symbol": "hisse"})[["hisse", "zaman", "close", "volume", "high", "low"]]


def ana():
    f = pd.read_csv(f"kayit_veri/{TARIH}/finnhub_mumlar.csv")
    g0 = pd.Timestamp(TARIH).tz_localize(NY)
    bas = g0 + pd.Timedelta(hours=4)
    son = min(g0 + pd.Timedelta(hours=20), pd.Timestamp.now(tz=NY) - pd.Timedelta(minutes=16))
    f = f[f["zaman"] <= son.strftime("%Y-%m-%d %H:%M")]
    sem = sorted(f["hisse"].unique())
    sip, iex = mumlar(sem, bas, son, DataFeed.SIP), mumlar(sem, bas, son, DataFeed.IEX)
    # sadece Finnhub'ın abone olduğu dakikalar: her hissenin Finnhub'daki ilk-son dakikası arası
    ar = f.groupby("hisse")["zaman"].agg(["min", "max"])
    def kirp(d):
        d = d.join(ar, on="hisse", how="inner")
        return d[(d["zaman"] >= d["min"]) & (d["zaman"] <= d["max"])].drop(columns=["min", "max"])
    sip, iex = kirp(sip), kirp(iex)
    yaz(f"=== {TARIH} · {len(sem)} hisse · Finnhub {f['zaman'].min()} → {f['zaman'].max()} (NY) ===")
    hs, hi, hf = sip["volume"].sum(), iex["volume"].sum(), f["hacim"].sum()
    yaz(f"Hacim (aynı hisse ve saatler): SIP {hs:,.0f} · IEX {hi:,.0f} (%{100*hi/hs:.1f}) · Finnhub {hf:,.0f} (%{100*hf/hs:.1f})")
    yaz(f"Mum (dakika) sayısı: SIP {len(sip)} · IEX {len(iex)} (%{100*len(iex)/len(sip):.0f}) · Finnhub {len(f)} (%{100*len(f)/len(sip):.0f})")
    m = sip.merge(f.rename(columns={"kapanis": "fk", "hacim": "fv"})[["hisse", "zaman", "fk", "fv"]], on=["hisse", "zaman"], how="left") \
           .merge(iex.rename(columns={"close": "ik", "volume": "iv"})[["hisse", "zaman", "ik", "iv"]], on=["hisse", "zaman"], how="left")
    for ad, k in (("Finnhub", "fk"), ("IEX", "ik")):
        x = m.dropna(subset=[k])
        fark = (100 * (x[k] - x["close"]).abs() / x["close"])
        yaz(f"{ad}: kapanış fiyatı SIP'ten ort. %{fark.mean():.3f} sapıyor (medyan %{fark.median():.3f}, %90'lık %{fark.quantile(.9):.3f})")
    # 5 dk'da %2+ yükseliş (SIP'e göre) hangi kaynakta aynı dakikada görülüyor
    m = m.sort_values(["hisse", "zaman"])
    m["sip5"] = m.groupby("hisse")["close"].pct_change(5) * 100
    olay = m[m["sip5"] >= 2]
    yaz(f"SIP'te 5 dk'da %2+ yükseliş olan dakika: {len(olay)} · o dakikada Finnhub mumu var: %{100*olay['fk'].notna().mean():.0f} · IEX mumu var: %{100*olay['ik'].notna().mean():.0f}")
    t = m.groupby("hisse").agg(sip=("volume", "sum"), iex=("iv", "sum"), fh=("fv", "sum"), dk=("zaman", "count"))
    t["iex%"], t["fh%"] = (100 * t["iex"] / t["sip"]).round(1), (100 * t["fh"] / t["sip"]).round(1)
    yaz("\nHisse bazında (en hacimli 25):")
    yaz(t.sort_values("sip", ascending=False).head(25).to_string())
    yaz(f"\nHisse başına Finnhub hacim kapsamı medyan %{t['fh%'].median():.1f} · IEX medyan %{t['iex%'].median():.1f}")
    open("analiz_finnhub.txt", "w").write("\n".join(cikti))
    json.dump({"tablo": t.reset_index().to_dict("records")}, open("analiz_finnhub.json", "w"), default=str)
    print("\n".join(cikti))


ana()
