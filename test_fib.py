"""
FİBONACCİ SİMÜLASYONU (sadece test; emir göndermez)
Günlük %20 ve üzeri yükselen 0,50–10 $ hisselerde Fibonacci geri çekilme girişini geçmiş verilerle dener
ve sonucu erken / teyitli girişle karşılaştırır.

Fibonacci kurulumu (geleceği görmeden, 1 dakikalık mumlarla):
  - Dürtü: günün en düşük fiyatından (L) o ana kadarki zirveye (H). Zirve önceki kapanışın en az %20 üstünde
    ve dürtü en az %10 olmalı.
  - Fiyat zirveden geri çekilip %38,2–%61,8 bölgesine girer; %78,6 altına inmeden yeşil bir mum önceki mumun
    tepesinin üstünde kapanırsa bir sonraki mumun açılışında alınır. Yeni zirve kurulumu sıfırlar.
Çıkış seçenekleri:
  fib_zirve : stop %78,6 seviyesinin %0,5 altı, hedef önceki zirve (H)
  fib_uzanti: aynı stop, hedef %127,2 uzantı
  fib_iz    : botun takip eden stopu; ilk stop %78,6 seviyesi (mesafe = girişten o seviyeye uzaklık)
  fib_bot   : botun şu anki çıkışı (takip eden stop, %1,5)
Karşılaştırma (aynı çıkış: botun takip eden stopu %1,5):
  erken     : günlük yükseliş ilk kez %7,5'i geçtiğinde al
  teyitli   : günlük yükseliş ilk kez %20'yi geçtiğinde al
Ortak: pozisyon başına 50 $, tam adet, en fazla 2 pozisyon, alış/satışta %0,1 kayma, 09:40–15:15 arası giriş,
15:40'ta hepsi satılır. Veri: Alpaca SIP (tüm piyasa) 1 dk mumlar.
"""
import os, json, math
from datetime import timedelta
import numpy as np
import pandas as pd
import bot
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.data.enums import DataFeed

NY = bot.NY
GUN = int(os.environ.get("TEST_GUN", "10"))
BUTCE, KAYMA, MAKS_POZ = 50.0, 0.10, 2
ILK, SON_GIRIS, KAPAT = "09:40", "15:15", "15:40"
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


def iz_cikis(m, i0, giris, mesafe, ilk_stop=None, hedef=None):
    """i0. mumdan itibaren pozisyonu yönetir. Botun takip eden stop kuralı (bot.takip_stop_fiyati)."""
    z = giris * (1 + KAYMA / 100) / (1 - KAYMA / 100)          # maliyet (alış+satış kayması dahil)
    stop = ilk_stop if ilk_stop is not None else bot.takip_stop_fiyati(giris, giris, z, mesafe)
    tepe, dip = giris, giris
    for i in range(i0, len(m)):
        r = m.iloc[i]
        t = m.index[i]
        if t.strftime("%H:%M") >= KAPAT:
            return t, float(r["open"]), "KAPANIŞ", tepe, dip
        dip = min(dip, r["low"])
        if r["low"] <= stop:
            return t, min(stop, float(r["open"])), "STOP", tepe, dip
        if hedef is not None and r["high"] >= hedef:
            return t, max(hedef, float(r["open"])) if r["open"] > hedef else hedef, "HEDEF", max(tepe, r["high"]), dip
        tepe = max(tepe, r["high"])
        if hedef is None:
            stop = max(stop, bot.takip_stop_fiyati(tepe, giris, z, mesafe))
    return m.index[-1], float(m["close"].iloc[-1]), "KAPANIŞ", tepe, dip


def fib_kurulumlari(m, onceki):
    """Fibonacci geri çekilme giriş sinyalleri: [(giriş mum indeksi, L, H)]"""
    sinyaller = []
    L = H = None
    bolge = gecersiz = False
    for i in range(1, len(m) - 1):
        r, o = m.iloc[i], m.iloc[i - 1]
        if L is None:
            L, H = m["low"].iloc[:i + 1].min(), m["high"].iloc[:i + 1].max()
        if r["high"] > H:                    # yeni zirve: kurulum sıfırlanır
            H = r["high"]
            L = min(L, m["low"].iloc[:i + 1].min())
            bolge = gecersiz = False
            continue
        L = min(L, r["low"]) if not bolge else L
        dur = H - L
        if dur <= 0 or H / onceki - 1 < 0.20 or H / L - 1 < 0.10:
            continue
        r_low = (H - r["low"]) / dur
        if r_low > 0.786:
            gecersiz = True
        if gecersiz:
            continue
        if r_low >= 0.382:
            bolge = True
        t = m.index[i]
        if bolge and r["close"] > r["open"] and r["close"] > o["high"] and ILK <= t.strftime("%H:%M") <= SON_GIRIS:
            sinyaller.append((i + 1, L, H))
            gecersiz = True                  # aynı geri çekilmede tek giriş
    return sinyaller


def islem(h, gun, m, i, giris_ham, tur, mesafe=bot.TAKIP_MESAFE, ilk_stop=None, hedef=None, ek=None):
    giris = giris_ham * (1 + KAYMA / 100)
    adet = int(BUTCE / giris)
    if adet < 1:
        return None
    t2, cikis_ham, sebep, tepe, dip = iz_cikis(m, i, giris, mesafe, ilk_stop, hedef)
    cikis = cikis_ham * (1 - KAYMA / 100)
    return {"gun": str(gun), "hisse": h, "tur": tur, "giris_t": m.index[i], "cikis_t": t2,
            "giris": round(giris, 4), "cikis": round(cikis, 4), "adet": adet, "sebep": sebep,
            "sonuc": round((cikis / giris - 1) * 100, 2), "usd": round((cikis - giris) * adet, 2),
            "max": round((tepe / giris - 1) * 100, 2), "min": round((dip / giris - 1) * 100, 2), **(ek or {})}


def ana():
    bugun = pd.Timestamp.now(tz=NY).date()
    takvim = [c for c in trading.get_calendar(bot.GetCalendarRequest(start=bugun - timedelta(days=40), end=bugun))
              if pd.Timestamp(c.date).date() < bugun]
    tum = [pd.Timestamp(c.date).date() for c in takvim]
    gunler = [pd.Timestamp(c.date).date() for c in takvim if pd.Timestamp(c.close).hour == 16][-GUN:]
    yaz(f"Test günleri ({len(gunler)}): {gunler[0]} … {gunler[-1]}")
    semboller = bot.tum_hisseler(trading)
    bas = pd.Timestamp(tum[tum.index(gunler[0]) - 1]).tz_localize(NY)
    gunluk = bars(semboller, TimeFrame.Day, bas.to_pydatetime(), (pd.Timestamp(gunler[-1]).tz_localize(NY) + pd.Timedelta(days=1)).to_pydatetime())
    kap = gunluk["close"].unstack(0); kap.index = pd.to_datetime(kap.index).tz_convert(NY).date
    yuk = gunluk["high"].unstack(0); yuk.index = kap.index
    hac = gunluk["volume"].unstack(0); hac.index = kap.index
    tumu = []
    for gun in gunler:
        onceki_gun = tum[tum.index(gun) - 1]
        pk = kap.loc[onceki_gun]
        aday = [h for h in yuk.columns if 0.5 <= pk.get(h, np.nan) <= 10 and yuk.loc[gun].get(h, 0) >= pk[h] * 1.20]
        yaz(f"\n=== {gun}: %20+ yükselen 0,50–10 $ hisse sayısı: {len(aday)}")
        if not aday:
            continue
        acilis = pd.Timestamp(gun).tz_localize(NY) + pd.Timedelta(hours=9, minutes=30)
        b1 = bars(aday, TimeFrame.Minute, acilis.to_pydatetime(), (acilis + pd.Timedelta(hours=6, minutes=30)).to_pydatetime())
        if b1.empty:
            continue
        for h in aday:
            if h not in b1.index.get_level_values(0):
                continue
            m = b1.xs(h, level=0).tz_convert(NY)
            m = m[(m.index >= acilis) & (m.index < acilis + pd.Timedelta(hours=6, minutes=30))]
            if len(m) < 30:
                continue
            onceki = float(pk[h])
            # likidite: girişe kadar en az 1 milyon $ işlem hacmi
            dolar = (m["close"] * m["volume"]).cumsum()
            likit = lambda i: dolar.iloc[i - 1] >= 1e6 if i > 0 else False
            for (i, L, H) in fib_kurulumlari(m, onceki):
                if i >= len(m) or not likit(i):
                    continue
                g = float(m["open"].iloc[i])
                s786 = H - 0.786 * (H - L)
                ilk_stop = s786 * 0.995
                if ilk_stop >= g:
                    continue
                ek = {"L": round(L, 4), "H": round(H, 4), "gun_yuzde_H": round((H / onceki - 1) * 100, 1),
                      "geri_cekilme": round((H - g) / (H - L) * 100, 1)}
                for tur, kw in (("fib_zirve", dict(ilk_stop=ilk_stop, hedef=H)),
                                ("fib_uzanti", dict(ilk_stop=ilk_stop, hedef=H + 0.272 * (H - L))),
                                ("fib_iz", dict(ilk_stop=ilk_stop, mesafe=(1 - ilk_stop / g) * 100)),
                                ("fib_bot", dict())):
                    x = islem(h, gun, m, i, g, tur, ek=ek, **kw)
                    if x:
                        tumu.append(x)
            # karşılaştırma: günlük yükseliş eşiği ilk kez geçildiğinde al
            for tur, esik in (("erken", 0.075), ("teyitli", 0.20)):
                gecti = np.where((m["high"].values >= onceki * (1 + esik)))[0]
                if not len(gecti):
                    continue
                i = int(gecti[0]) + 1
                while i < len(m) and m.index[i].strftime("%H:%M") < ILK:
                    i += 1
                if i >= len(m) or m.index[i].strftime("%H:%M") > SON_GIRIS or not likit(i):
                    continue
                if m["open"].iloc[i] / onceki - 1 < esik * 0.8:      # eşiğin çok altına düşmüşse alma
                    continue
                x = islem(h, gun, m, i, float(m["open"].iloc[i]), tur,
                          ek={"gun_yuzde_giris": round((m["open"].iloc[i] / onceki - 1) * 100, 1)})
                if x:
                    tumu.append(x)
    df = pd.DataFrame(tumu)
    if df.empty:
        yaz("Hiç işlem yok"); return
    # portföy kısıtı: her yöntemde aynı anda en fazla 2 pozisyon, zaman sırasıyla
    secilen = []
    for tur, g in df.sort_values("giris_t").groupby("tur"):
        acik = []
        for _, r in g.iterrows():
            acik = [c for c in acik if c > r["giris_t"]]
            if len(acik) < MAKS_POZ:
                secilen.append(r)
                acik.append(r["cikis_t"])
    s = pd.DataFrame(secilen)
    yaz("\n================ ÖZET (pozisyon başına 50 $, en fazla 2 pozisyon) ================")
    ozet = {}
    for tur in ["fib_zirve", "fib_uzanti", "fib_iz", "fib_bot", "erken", "teyitli"]:
        g = s[s["tur"] == tur]
        if g.empty:
            yaz(f"{tur:11} işlem yok"); continue
        gunluk_usd = g.groupby("gun")["usd"].sum()
        ozet[tur] = {"islem": len(g), "kazanan": round(100 * (g["sonuc"] > 0).mean()), "ort": round(g["sonuc"].mean(), 2),
                     "toplam_usd": round(g["usd"].sum(), 2), "karli_gun": int((gunluk_usd > 0).sum()), "gun": int(gunluk_usd.size),
                     "en_iyi": g["sonuc"].max(), "en_kotu": g["sonuc"].min(), "sebep": g["sebep"].value_counts().to_dict(),
                     "gunluk_usd": gunluk_usd.round(2).to_dict()}
        o = ozet[tur]
        yaz(f"{tur:11} {o['islem']:3} işlem · kazanan %{o['kazanan']} · ort %{o['ort']:+.2f} · toplam {o['toplam_usd']:+.2f} $ · "
            f"kârlı gün {o['karli_gun']}/{o['gun']} · en iyi %{o['en_iyi']:+.1f} · en kötü %{o['en_kotu']:+.1f} · {o['sebep']}")
    yaz("\n---- Fibonacci işlemleri (fib_iz) ----")
    for _, r in s[s["tur"] == "fib_iz"].iterrows():
        yaz(f"{r['gun'][5:]} {r['hisse']:6} {r['giris_t']:%H:%M}→{r['cikis_t']:%H:%M} {r['giris']}→{r['cikis']} %{r['sonuc']:+.2f} "
            f"(max %{r['max']:+.1f}) {r['sebep']} · gün zirvesi %{r['gun_yuzde_H']} · geri çekilme %{r['geri_cekilme']}")
    s.to_csv("fib_islemler.csv", index=False)
    with open("fib_ozet.json", "w") as f:
        json.dump(ozet, f, ensure_ascii=False, indent=1, default=str)


if __name__ == "__main__":
    try:
        ana()
    finally:
        with open("fib_sonuc.txt", "w") as f:
            f.write("\n".join(cikti))
