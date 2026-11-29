"""
SIÇRAMA ZAMANLAMASI ANALİZİ (sadece okuma; emir göndermez)
0,50–10 $ arası, günlük %20+ yükselen hisselerde yükseliş ne zaman oluyor?
  - Seans öncesi (04:00–09:30) mi, açılışta (gap) mı, gün içinde mi?
  - +%20'yi ilk ne zaman geçti, günün zirvesi ne zaman, %20'den sonra ne kadar daha yükseldi / kapanışta ne kaldı?
Veri: Alpaca SIP 1 dk mumlar (seans öncesi dahil). Saatler New York saati (TR = NY + 8 saat).
"""
import os, json
from datetime import timedelta
import numpy as np
import pandas as pd
import bot
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.data.enums import DataFeed

NY = bot.NY
GUN = int(os.environ.get("TEST_GUN", "10"))
trading, veri = bot.istemciler()
cikti = []
yaz = lambda *a: cikti.append(" ".join(str(x) for x in a))


def bars(semboller, tf, bas, son):
    parca = []
    for i in range(0, len(semboller), 200):
        try:
            df = veri.get_stock_bars(StockBarsRequest(symbol_or_symbols=semboller[i:i + 200], timeframe=tf,
                                                      start=bas, end=son, feed=DataFeed.SIP)).df
            if df is not None and not df.empty:
                parca.append(df)
        except Exception as e:
            yaz("veri hatası:", str(e)[:150])
    return pd.concat(parca) if parca else pd.DataFrame()


def dilim(t):
    hm = t.strftime("%H:%M")
    for son, ad in (("09:31", "1) açılış dakikası (gap)"), ("10:00", "2) 09:31–10:00"), ("10:30", "3) 10:00–10:30"),
                    ("11:30", "4) 10:30–11:30"), ("13:30", "5) 11:30–13:30"), ("16:01", "6) 13:30–16:00")):
        if hm < son:
            return ad
    return "?"


def ana():
    bugun = pd.Timestamp.now(tz=NY).date()
    takvim = [c for c in trading.get_calendar(bot.GetCalendarRequest(start=bugun - timedelta(days=40), end=bugun))
              if pd.Timestamp(c.date).date() < bugun]
    tum = [pd.Timestamp(c.date).date() for c in takvim]
    gunler = [pd.Timestamp(c.date).date() for c in takvim if pd.Timestamp(c.close).hour == 16][-GUN:]
    semboller = bot.tum_hisseler(trading)
    bas = pd.Timestamp(tum[tum.index(gunler[0]) - 1]).tz_localize(NY)
    gunluk = bars(semboller, TimeFrame.Day, bas.to_pydatetime(),
                  (pd.Timestamp(gunler[-1]).tz_localize(NY) + pd.Timedelta(days=1)).to_pydatetime())
    kap = gunluk["close"].unstack(0); kap.index = pd.to_datetime(kap.index).tz_convert(NY).date
    yuk = gunluk["high"].unstack(0); yuk.index = kap.index
    satir = []
    for gun in gunler:
        pk = kap.loc[tum[tum.index(gun) - 1]]
        aday = [h for h in yuk.columns if 0.5 <= pk.get(h, np.nan) <= 10 and yuk.loc[gun].get(h, 0) >= pk[h] * 1.20]
        g0 = pd.Timestamp(gun).tz_localize(NY)
        b1 = bars(aday, TimeFrame.Minute, (g0 + pd.Timedelta(hours=4)).to_pydatetime(), (g0 + pd.Timedelta(hours=16)).to_pydatetime())
        if b1.empty:
            continue
        for h in aday:
            if h not in b1.index.get_level_values(0):
                continue
            m = b1.xs(h, level=0).tz_convert(NY)
            on = m[m.index < g0 + pd.Timedelta(hours=9, minutes=30)]
            s = m[(m.index >= g0 + pd.Timedelta(hours=9, minutes=30)) & (m.index < g0 + pd.Timedelta(hours=16))]
            if len(s) < 30:
                continue
            p = float(pk[h])
            hdolar = float((s["close"] * s["volume"]).sum())
            ust = s[s["high"] >= p * 1.20]
            if ust.empty:                      # yükseliş sadece seans öncesinde olmuş
                continue
            t20 = ust.index[0]
            hod_i = s["high"].idxmax()
            satir.append({
                "gun": str(gun), "hisse": h, "onceki": p, "dolar_hacim": round(hdolar),
                "on_seans_zirve": round((on["high"].max() / p - 1) * 100, 1) if len(on) else None,
                "acilis_gap": round((s["open"].iloc[0] / p - 1) * 100, 1),
                "ilk20_zaman": t20.strftime("%H:%M"), "ilk20_dilim": dilim(t20),
                "zirve_zaman": hod_i.strftime("%H:%M"), "zirve_dilim": dilim(hod_i),
                "zirve": round((s["high"].max() / p - 1) * 100, 1),
                "kapanis": round((s["close"].iloc[-1] / p - 1) * 100, 1),
                "20den_sonra_ek": round((s.loc[t20:, "high"].max() / (p * 1.2) - 1) * 100, 1),
                "20den_kapanisa": round((s["close"].iloc[-1] / (p * 1.2) - 1) * 100, 1),
            })
    df = pd.DataFrame(satir)
    df.to_csv("sicrama.csv", index=False)
    if df.empty:
        yaz("veri yok"); return
    gun_say = df.groupby("gun").size()
    yaz(f"Günler: {gun_say.to_dict()}")
    supheli = gun_say[gun_say > 3 * gun_say.median()].index.tolist()
    if supheli:
        yaz(f"Şüpheli gün(ler) (olağandışı çok hisse, veri hatası olabilir) hariç tutuldu: {supheli}")
        df = df[~df["gun"].isin(supheli)]
    likit = df[df["dolar_hacim"] >= 1e6]
    for ad, d in (("TÜMÜ", df), ("LİKİT (seansta en az 1 milyon $ işlem)", likit)):
        yaz(f"\n===== {ad}: {len(d)} hisse-gün =====")
        yaz("Seans öncesi zaten %20+ görmüş:", f"%{round(100 * (d['on_seans_zirve'] >= 20).mean())}",
            "| Açılışta gap ≥ %20:", f"%{round(100 * (d['acilis_gap'] >= 20).mean())}",
            "| Açılış gap ortanca:", f"%{d['acilis_gap'].median():.1f}")
        yaz("+%20'yi ilk geçtiği zaman (seans içi):")
        for k, v in d["ilk20_dilim"].value_counts().sort_index().items():
            yaz(f"   {k:28} {v:4}  (%{round(100 * v / len(d))})")
        yaz("Günün zirvesi ne zaman:")
        for k, v in d["zirve_dilim"].value_counts().sort_index().items():
            yaz(f"   {k:28} {v:4}  (%{round(100 * v / len(d))})")
        yaz(f"Zirve ortanca %{d['zirve'].median():.0f} · kapanış ortanca %{d['kapanis'].median():.0f} · "
            f"%20'yi geçtikten sonra ek yükseliş ortanca %{d['20den_sonra_ek'].median():.1f} · "
            f"%20 seviyesinden kapanışa ortanca %{d['20den_kapanisa'].median():+.1f}")
        yaz(f"%20'yi geçtikten sonra en az %10 daha yükselen: %{round(100 * (d['20den_sonra_ek'] >= 10).mean())} · "
            f"kapanışı %20 seviyesinin altında olan: %{round(100 * (d['20den_kapanisa'] < 0).mean())}")
    with open("sicrama_ozet.json", "w") as f:
        json.dump({"ilk20": df["ilk20_dilim"].value_counts().to_dict(), "zirve": df["zirve_dilim"].value_counts().to_dict()},
                  f, ensure_ascii=False)


if __name__ == "__main__":
    try:
        ana()
    finally:
        with open("sicrama_sonuc.txt", "w") as f:
            f.write("\n".join(cikti))
