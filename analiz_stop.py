"""
STOP SONRASI ANALİZ (sadece okuma; emir göndermez)
Bir günün stop/satışla kapanan tüm işlemlerinde, satıştan SONRA fiyat ne yaptı?
  - Satıştan sonra ne kadar daha düştü (girişe göre en düşük)
  - Girişe göre -%5'in altına inenler / inmeyenler
  - Geri dönen oldu mu: satıştan sonra giriş fiyatının üstüne çıkan, ve en fazla nereye kadar çıktı
  - %5 stop olsaydı: o işlem kapanış satışına (15:40) kadar dayanır mıydı, sonuç ne olurdu
Veri: kayit dalındaki YYYY-MM-DD/islemler.csv + Alpaca SIP 1 dk mumlar. Saatler New York.
"""
import os, json
import pandas as pd
import bot
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.data.enums import DataFeed

NY = bot.NY
TARIH = os.environ.get("TARIH") or pd.Timestamp.now(tz=NY).strftime("%Y-%m-%d")
KAPAT = "15:40"
trading, veri = bot.istemciler()
cikti = []
yaz = lambda *a: cikti.append(" ".join(str(x) for x in a))


def ana():
    df = pd.read_csv(f"kayit_veri/{TARIH}/islemler.csv")
    df = df[df["cikis_zaman"] < KAPAT + ":00"].copy()           # kapanış toplu satışı hariç: stop/satış çıkışları
    g0 = pd.Timestamp(TARIH).tz_localize(NY)
    acilis, son = g0 + pd.Timedelta(hours=9, minutes=30), g0 + pd.Timedelta(hours=16)
    son = min(son, pd.Timestamp.now(tz=NY) - pd.Timedelta(minutes=16))   # ücretsiz SIP: son 15 dk verilmez
    sem = sorted(df["hisse"].unique())
    parca = []
    for i in range(0, len(sem), 100):
        b = veri.get_stock_bars(StockBarsRequest(symbol_or_symbols=sem[i:i + 100], timeframe=TimeFrame.Minute,
                                                 start=acilis.to_pydatetime(), end=son.to_pydatetime(), feed=DataFeed.SIP)).df
        if b is not None and not b.empty:
            parca.append(b)
    bars = pd.concat(parca)
    son_veri = bars.index.get_level_values(1).max().tz_convert(NY)
    satir = []
    for _, r in df.iterrows():
        if r["hisse"] not in bars.index.get_level_values(0):
            continue
        m = bars.xs(r["hisse"], level=0).tz_convert(NY)
        tg = pd.Timestamp(f"{TARIH} {r['giris_zaman']}").tz_localize(NY)
        tc = pd.Timestamp(f"{TARIH} {r['cikis_zaman']}").tz_localize(NY)
        kap = pd.Timestamp(f"{TARIH} {KAPAT}").tz_localize(NY)
        sonra = m[(m.index > tc.floor("min")) & (m.index < kap)]
        islem = m[(m.index >= tg.floor("min")) & (m.index < kap)]
        if sonra.empty or islem.empty:
            continue
        g, c = float(r["giris"]), float(r["cikis"])
        dip_sonra = float(sonra["low"].min())
        tepe_sonra = float(sonra["high"].max())
        t_tepe = sonra["high"].idxmax()
        dip_giristen = float(islem["low"].min())
        # %5 stop olsaydı: girişten kapanışa kadar fiyat -%5'e değdi mi?
        esik = g * 0.95
        degdi = islem[islem["low"] <= esik]
        if len(degdi):
            s5, s5_neden = -5.0, f"-%5 stop {degdi.index[0]:%H:%M}"
        else:
            s5 = (float(islem["close"].iloc[-1]) / g - 1) * 100
            s5_neden = "15:40 kapanış"
        satir.append({
            "hisse": r["hisse"], "giris_t": r["giris_zaman"][:5], "cikis_t": r["cikis_zaman"][:5], "giris": g, "cikis": c,
            "sonuc": round((c / g - 1) * 100, 2), "usd": r["sonuc_usd"], "sebep": r["cikis_sebebi"],
            "sonra_dip_giris": round((dip_sonra / g - 1) * 100, 2), "sonra_dip_cikis": round((dip_sonra / c - 1) * 100, 2),
            "sonra_tepe_giris": round((tepe_sonra / g - 1) * 100, 2), "sonra_tepe_zaman": f"{t_tepe:%H:%M}",
            "geri_dondu": tepe_sonra > g * 1.001, "en_dusuk_islemden": round((dip_giristen / g - 1) * 100, 2),
            "s5_sonuc": round(s5, 2), "s5_neden": s5_neden, "adet": r["adet"],
        })
    d = pd.DataFrame(satir)
    d.to_csv("analiz_stop.csv", index=False)
    yaz(f"{TARIH} · stop/satışla kapanan {len(d)} işlem (kapanış toplu satışı hariç) · veri {son_veri:%H:%M} NY'ye kadar")
    z = d[d["sonuc"] < 0]
    yaz(f"Zararla kapanan: {len(z)} · ortalama %{z['sonuc'].mean():.2f} · toplam {z['usd'].sum():,.0f} $")
    yaz("\nSATIŞTAN SONRA (zararla kapananlar):")
    alt5 = z[z["sonra_dip_giris"] <= -5]
    yaz(f"  Satıştan sonra girişe göre -%5'in altına inen: {len(alt5)} / {len(z)}")
    yaz(f"  -%5'in altına inmeyen: {len(z) - len(alt5)} / {len(z)}")
    gd = z[z["geri_dondu"]]
    yaz(f"  Satıştan sonra giriş fiyatının ÜSTÜNE geri dönen: {len(gd)} / {len(z)}")
    if len(gd):
        yaz(f"    geri dönenlerin satıştan sonraki tepesi (girişe göre): ortanca %{gd['sonra_tepe_giris'].median():.2f} · "
            f"en yüksek %{gd['sonra_tepe_giris'].max():.2f}")
        for k, x in (("-%5'e inmeden geri dönen", gd[gd["en_dusuk_islemden"] > -5]), ("-%5'e indikten sonra geri dönen", gd[gd["en_dusuk_islemden"] <= -5])):
            yaz(f"    {k}: {len(x)}")
    yaz(f"  Satıştan sonra ortalama ek düşüş (satış fiyatına göre): %{z['sonra_dip_cikis'].mean():.2f}")
    yaz("\n%5 STOP OLSAYDI (zararla kapananlar, aynı giriş, 15:40'ta satış):")
    tasarruf = ((z["s5_sonuc"] - z["sonuc"]) / 100 * z["giris"] * z["adet"])
    yaz(f"  -%5'e değip yine stop olacak: {(z['s5_neden'].str.startswith('-%5')).sum()} · 15:40'a kadar dayanacak: {(~z['s5_neden'].str.startswith('-%5')).sum()}")
    yaz(f"  Ortalama sonuç: %{z['s5_sonuc'].mean():.2f} (gerçekte %{z['sonuc'].mean():.2f}) · $ farkı: {tasarruf.sum():+,.0f}")
    yaz("  (Not: %5 stopla da botun kilit/takip kuralları çalışırdı; bu kaba bir karşılaştırmadır.)")
    yaz("\nGERİ DÖNEN ÖRNEKLER (satıştan sonra en çok yükselen 12):")
    for _, x in z.sort_values("sonra_tepe_giris", ascending=False).head(12).iterrows():
        yaz(f"  {x['hisse']:6} giriş {x['giris_t']} {x['giris']} → satış {x['cikis_t']} %{x['sonuc']:+.2f} · sonra dip %{x['sonra_dip_giris']:+.2f}"
            f" · sonra tepe %{x['sonra_tepe_giris']:+.2f} ({x['sonra_tepe_zaman']}) · %5 stopla %{x['s5_sonuc']:+.2f}")
    with open("analiz_ozet.json", "w") as f:
        json.dump({"islem": len(d), "zarar": len(z), "alt5": len(alt5), "geri_donen": len(gd)}, f)


if __name__ == "__main__":
    try:
        ana()
    finally:
        with open("analiz_sonuc.txt", "w") as f:
            f.write("\n".join(cikti))
