"""
GİRİŞ ANALİZİ (sadece okuma; emir göndermez)
Günün büyük yükselişlerini (0,50–10 $, gün içinde dipten en az %10 koşu) bot gördü mü, ne zaman gördü, neden alamadı?
  - Koşunun başlangıcı: günün zirvesinden önceki en düşük nokta; koşu = zirve / o dip
  - Botun o hisse için ilk AL sinyali koşunun neresinde geldi (erken / orta / geç / hiç)
  - Sinyal geldiyse kararı ne oldu (pozisyon dolu, zaten elde, bütçe, alındı...)
  - Sinyal hiç gelmediyse: koşu başında botun ölçtüğü hacim katı ve 15 dk değişim neydi (eşik: 3x ve %0,5)
Veri: kayit dalı (sinyaller.csv, islemler.csv) + Alpaca SIP 1 dk ve IEX 5 dk mumlar. Saatler New York.
"""
import os, json
from datetime import timedelta
import numpy as np
import pandas as pd
import bot
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from alpaca.data.enums import DataFeed

NY = bot.NY
TARIH = os.environ.get("TARIH") or pd.Timestamp.now(tz=NY).strftime("%Y-%m-%d")
trading, veri = bot.istemciler()
cikti = []
yaz = lambda *a: cikti.append(" ".join(str(x) for x in a))


def bars(sem, tf, bas, son, feed):
    parca = []
    for i in range(0, len(sem), 200):
        try:
            b = veri.get_stock_bars(StockBarsRequest(symbol_or_symbols=sem[i:i + 200], timeframe=tf,
                                                     start=bas.to_pydatetime(), end=son.to_pydatetime(), feed=feed)).df
            if b is not None and not b.empty:
                parca.append(b)
        except Exception as e:
            yaz("veri hatası:", str(e)[:120])
    return pd.concat(parca) if parca else pd.DataFrame()


def ana():
    g0 = pd.Timestamp(TARIH).tz_localize(NY)
    acilis = g0 + pd.Timedelta(hours=9, minutes=30)
    son = min(g0 + pd.Timedelta(hours=16), pd.Timestamp.now(tz=NY) - pd.Timedelta(minutes=16))
    sin = pd.read_csv(f"kayit_veri/{TARIH}/sinyaller.csv")
    sin["t"] = pd.to_datetime(sin["zaman"]).dt.tz_localize(NY)
    isl = pd.read_csv(f"kayit_veri/{TARIH}/islemler.csv")
    # adaylar: tüm piyasadan 0,50–10 $ arası, gün içi dipten zirveye >= %10 koşan hisseler
    sem = bot.tum_hisseler(trading)
    gun = bars(sem, TimeFrame.Day, g0 - pd.Timedelta(days=6), g0 + pd.Timedelta(days=1), DataFeed.SIP)
    gun = gun.reset_index()
    gun["d"] = pd.to_datetime(gun["timestamp"]).dt.tz_convert(NY).dt.strftime("%Y-%m-%d")
    bug = gun[gun["d"] == TARIH].set_index("symbol")
    onc = gun[gun["d"] < TARIH].sort_values("timestamp").groupby("symbol").last()
    aday = [h for h in bug.index if h in onc.index and 0.5 <= onc.loc[h, "close"] <= 10
            and bug.loc[h, "high"] >= bug.loc[h, "low"] * 1.10 and bug.loc[h, "volume"] >= 300000]
    yaz(f"{TARIH}: 0,50–10 $ arası, gün içinde dipten en az %10 koşan (hacim ≥300 bin) {len(aday)} hisse")
    b1 = bars(aday, TimeFrame.Minute, acilis, son, DataFeed.SIP)
    b5 = bars(aday, TimeFrame(5, TimeFrameUnit.Minute), g0 - pd.Timedelta(days=12), son, DataFeed.IEX)
    satir = []
    for h in aday:
        if h not in b1.index.get_level_values(0):
            continue
        m = b1.xs(h, level=0).tz_convert(NY)
        m = m[m.index >= acilis]
        if len(m) < 20:
            continue
        t_tepe = m["high"].idxmax()
        once = m[m.index <= t_tepe]
        t_dip = once["low"].idxmin()
        dip, tepe = float(once.loc[t_dip, "low"]), float(m.loc[t_tepe, "high"])
        kosu = (tepe / dip - 1) * 100
        if kosu < 10 or t_tepe - t_dip < pd.Timedelta(minutes=5):
            continue
        # koşunun %25'ine ulaşılan an (erken giriş için son makul nokta)
        seviye = lambda q: dip * (1 + kosu / 100 * q)
        aralik = m[(m.index >= t_dip) & (m.index <= t_tepe)]
        t25 = aralik[aralik["high"] >= seviye(.25)].index.min()
        s = sin[sin["hisse"] == h].sort_values("t")
        s_kosu = s[(s["t"] >= t_dip) & (s["t"] <= t_tepe + pd.Timedelta(minutes=5))]
        if len(s_kosu):
            t1 = s_kosu["t"].iloc[0]
            # sinyal anındaki fiyatın koşunun neresinde olduğu
            px = float(m[m.index <= t1]["close"].iloc[-1])
            yer = (px - dip) / (tepe - dip) * 100
            zaman = "erken (koşunun ilk %33'ü)" if yer < 33 else ("orta" if yer < 66 else "geç (zirveye yakın)")
            karar = s_kosu["karar"].str.replace(r"ALINDI.*", "ALINDI", regex=True).value_counts().idxmax()
        else:
            t1, yer, zaman, karar = None, None, "HİÇ SİNYAL YOK", "—"
        # sinyal yoksa: koşunun %25'ine gelindiği anda botun göstergeleri
        hx = d15 = None
        if t25 is not None and h in b5.index.get_level_values(0):
            try:
                tb, _ = bot.gostergeler(b5[b5.index.get_level_values(0) == h], (t25 + pd.Timedelta(minutes=5)).to_pydatetime())
                if len(tb):
                    hx, d15 = float(tb["HacimX"].iloc[0]), float(tb["15dk%"].iloc[0])
            except Exception:
                pass
        alindi = isl[isl["hisse"] == h]
        kazanc = alindi["sonuc_usd"].sum() if len(alindi) else 0
        satir.append({"hisse": h, "dip_t": f"{t_dip:%H:%M}", "tepe_t": f"{t_tepe:%H:%M}", "dip": dip, "tepe": tepe,
                      "kosu": round(kosu, 1), "gun_acilis_kosu": round((tepe / onc.loc[h, 'close'] - 1) * 100, 1),
                      "ilk_sinyal": f"{t1:%H:%M}" if t1 is not None else "", "yer": None if yer is None else round(yer),
                      "zaman": zaman, "karar": karar, "sinyal_sayisi": len(s_kosu),
                      "hacimx_25": hx, "d15_25": d15, "bot_islem": len(alindi), "bot_usd": round(kazanc)})
    d = pd.DataFrame(satir).sort_values("kosu", ascending=False)
    d.to_csv("analiz_giris.csv", index=False)
    yaz(f"Koşusu ≥%10 olan (tek seferlik zirve, en az 5 dk süren): {len(d)} hisse · ortanca koşu %{d['kosu'].median():.0f}")
    yaz("\nBOT BU KOŞULARI NE ZAMAN GÖRDÜ (ilk AL sinyali koşunun neresinde):")
    for k, v in d["zaman"].value_counts().items():
        yaz(f"  {k:28} {v:3}  (%{round(100 * v / len(d))})")
    g = d[d["zaman"] != "HİÇ SİNYAL YOK"]
    yaz("\nSİNYAL VARDI, BOT NE YAPTI (koşu içindeki sinyallerin en sık kararı):")
    for k, v in g["karar"].value_counts().items():
        yaz(f"  {k:28} {v:3}")
    h0 = d[d["zaman"] == "HİÇ SİNYAL YOK"]
    if len(h0):
        hx = h0["hacimx_25"].dropna(); dd = h0["d15_25"].dropna()
        yaz(f"\nSİNYAL HİÇ YOKTU ({len(h0)} hisse) · koşunun %25'inde botun ölçtüğü değerler:")
        yaz(f"  hacim katı (IEX) ortanca {hx.median():.1f}x · eşik 3x altında kalan: {(hx < bot.HACIM_ESIGI).sum()}/{len(hx)}")
        yaz(f"  15 dk değişim ortanca %{dd.median():.2f} · eşik %{bot.FIYAT_ESIGI} altında kalan: {(dd < bot.FIYAT_ESIGI).sum()}/{len(dd)}")
        yaz(f"  hiç ölçülemeyen (IEX'te veri yok / aday listesinde değil): {h0['hacimx_25'].isna().sum()}")
    yaz("\nEN BÜYÜK 15 KOŞU:")
    for _, x in d.head(15).iterrows():
        yaz(f"  {x['hisse']:6} {x['dip_t']}→{x['tepe_t']} %{x['kosu']:.0f} · ilk sinyal {x['ilk_sinyal'] or '—'} "
            f"({x['zaman']}{'' if x['yer'] is None else ', koşunun %'+str(x['yer'])+'si'}) · karar: {x['karar']} · "
            f"bot {x['bot_islem']} işlem {x['bot_usd']:+} $ · koşu başında hacim {x['hacimx_25']}x 15dk %{x['d15_25']}")
    # tekrar eden sinyal: aynı mum verisiyle kaç kez
    tekrar = sin.groupby(["hisse", "fiyat", "hacimx", "degisim_15dk"]).size()
    yaz(f"\nAynı 5 dk mum verisiyle tekrar tekrar üretilen sinyal: {int((tekrar > 1).sum())} grup, ortalama {tekrar[tekrar > 1].mean():.1f} kez")
    with open("analiz_ozet.json", "w") as f:
        json.dump(d["zaman"].value_counts().to_dict(), f, ensure_ascii=False)


if __name__ == "__main__":
    try:
        ana()
    finally:
        with open("analiz_sonuc.txt", "w") as f:
            f.write("\n".join(cikti))
