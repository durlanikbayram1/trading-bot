"""
GEÇMİŞ SEANS SİMÜLASYONU (sadece test; emir göndermez)
Botun gerçek kodunu (tarama + sinyal + takip eden stop) geçmiş günlerin gerçek verisiyle,
bot o günlerde çalışıyormuş gibi adım adım yeniden oynatır.
  - Aday havuzu: önceki günün fiyatı/hacmine göre (geleceği görmeden)
  - Her adımda: o ana kadarki veriyle en çok yükselen + en aktif adaylar, botun sinyal kuralı
  - Alım: sinyal anındaki 1 dk mumun açılışı; çıkış: 1 dk mumlarla takip eden stop (Alpaca'daki emir gibi)
  - Stop her bot çalışmasında (adımda) yükseltilir; kapanışa 20 dk kala hepsi satılır
Sonuç: test_sonuc.json ve test_sonuc.txt
"""
import os, json, math
from datetime import timedelta
import numpy as np
import pandas as pd
import bot
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from alpaca.data.enums import DataFeed

NY = bot.NY
GUN_SAYISI = int(os.environ.get("TEST_GUN", "3"))
HAVUZ = int(os.environ.get("TEST_HAVUZ", "1500"))
BUTCE = float(os.environ.get("TEST_BUTCE", "50"))   # pozisyon başına $ (100 $ hesapta 50, 100.000 $ hesapta 50.000)
LIKIDITE = float(os.environ.get("TEST_LIKIDITE", "0.10"))   # alımda en fazla giriş mumu hacminin bu oranı kadar adet
ADIMLAR = [int(x) for x in os.environ.get("TEST_ADIM", "5,60").split(",")]   # bot kaç dakikada bir çalışıyor
# Denenecek ayar (varsayılan: botun şu anki ayarları)
bot.TAKIP_MESAFE = float(os.environ.get("TEST_MESAFE", bot.TAKIP_MESAFE))
KOVALAMA = float(os.environ.get("TEST_KOVALAMA", "0"))    # % ; giriş fiyatı sinyal fiyatının bu kadar üstündeyse alma (0 = kapalı)
TEYIT = os.environ.get("TEST_TEYIT", "0") == "1"          # 1 dk bekle: fiyat sinyal fiyatının üstünde kaldıysa al
VARYANT = os.environ.get("TEST_VARYANT", "mevcut")
bot.ILK_ISLEM_SAATI = os.environ.get("TEST_ILK") or bot.ILK_ISLEM_SAATI   # ilk alım saati (NY), örn. 09:35

trading, veri = bot.istemciler()
satir = []
def yaz(*a):
    s = " ".join(str(x) for x in a)
    satir.append(s)


def gunler():
    bugun = pd.Timestamp.now(tz=NY).date()
    takvim = trading.get_calendar(bot.GetCalendarRequest(start=bugun - timedelta(days=30), end=bugun))
    takvim = [c for c in takvim if pd.Timestamp(c.date).date() < bugun]
    tam = [pd.Timestamp(c.date).date() for c in takvim if pd.Timestamp(c.close).hour == 16]
    return tam, [pd.Timestamp(c.date).date() for c in takvim]


def bars(semboller, tf, bas, son, feed):
    parcalar = []
    for i in range(0, len(semboller), 400):
        try:
            df = veri.get_stock_bars(StockBarsRequest(symbol_or_symbols=semboller[i:i + 400], timeframe=tf,
                                                      start=bas, end=son, feed=feed)).df
            if df is not None and not df.empty:
                parcalar.append(df)
        except Exception as e:
            yaz("veri hatası:", e)
    return pd.concat(parcalar) if parcalar else pd.DataFrame()


def simule(gun, onceki_gun, adim_dk, gunluk, b5, sembol_onceki):
    acilis = pd.Timestamp(gun).tz_localize(NY) + pd.Timedelta(hours=9, minutes=30)
    kapanis = acilis + pd.Timedelta(hours=6, minutes=30)
    adimlar = pd.date_range(acilis + pd.Timedelta(minutes=adim_dk if adim_dk < 30 else 15),
                            kapanis - pd.Timedelta(minutes=bot.HEPSINI_KAPAT_DK), freq=f"{adim_dk}min")
    b5_ny = b5.copy()
    zaman = b5_ny.index.get_level_values(1).tz_convert(NY)
    acik, islemler, sinyal_say, dk_cache, halt = {}, [], [], {}, []

    def dk(h):
        if h not in dk_cache:
            d = bars([h], TimeFrame.Minute, acilis.to_pydatetime(), kapanis.to_pydatetime(), DataFeed.SIP)
            dk_cache[h] = d.xs(h, level=0).tz_convert(NY) if not d.empty else pd.DataFrame()
        return dk_cache[h]

    def ilerlet(p, h, bas, son):
        """1 dk mumlarla [bas, son) aralığında Alpaca'daki stop emrini oynatır. Kapandıysa sonucu döndürür."""
        m = dk(h)
        m = m[(m.index >= bas) & (m.index < son)]
        for t, r in m.iterrows():
            p["dip"] = min(p["dip"], r["low"])
            if p.get("bekle"):             # maliyet fiyatına limit satış bekliyor
                if r["high"] >= p["limit"]:
                    return t, p["limit"], "BASABAS"
                continue
            if r["low"] <= p["emir_stop"]:
                cikis = min(p["emir_stop"], r["open"])          # boşlukla açılırsa açılış fiyatından
                if p["emir_kilit"]:
                    if cikis >= p["limit"]:
                        return t, cikis, "IZ STOP"
                    p["bekle"] = True                            # stop-limit tetiklendi ama limitin altında
                    if r["high"] >= p["limit"]:
                        return t, p["limit"], "BASABAS"
                    continue
                return t, cikis * (1 - bot.KAYMA_YUZDE / 100), "ZARAR DURDUR"
            p["tepe_gercek"] = max(p["tepe_gercek"], r["high"])
        return None

    for t in adimlar:
        # 1) açık pozisyonları t anına kadar oynat
        for h in list(acik):
            p = acik[h]
            s = ilerlet(p, h, p["son"], t)
            p["son"] = t
            if s:
                islemler.append({**p["bilgi"], "cikis_zaman": s[0].strftime("%H:%M"), "cikis": bot.yuvarla(s[1]),
                                 "sebep": s[2], "sonuc": round((s[1] / p["giris"] - 1) * 100, 2),
                                 "max": round((p["tepe_gercek"] / p["giris"] - 1) * 100, 2),
                                 "min": round((p["dip"] / p["giris"] - 1) * 100, 2)})
                acik.pop(h)
                continue
            # bot çalıştı: son çare kontrolü ve stop yükseltme (botun kendi fonksiyonuyla)
            m = dk(h); m = m[(m.index >= p["giris_t"]) & (m.index < t)]
            anlik = float(m["close"].iloc[-1]) if len(m) else p["giris"]
            if p.get("bekle") and anlik <= p["stop0"]:
                islemler.append({**p["bilgi"], "cikis_zaman": t.strftime("%H:%M"), "cikis": bot.yuvarla(anlik),
                                 "sebep": "SON CARE", "sonuc": round((anlik / p["giris"] - 1) * 100, 2),
                                 "max": round((p["tepe_gercek"] / p["giris"] - 1) * 100, 2),
                                 "min": round((p["dip"] / p["giris"] - 1) * 100, 2)})
                acik.pop(h)
                continue
            if p.get("bekle"):
                continue
            p["stop"] = max(p["stop"], bot.takip_stop_fiyati(p["tepe_gercek"], p["giris"], p["zararsiz"], bot.TAKIP_MESAFE))
            p["emir_kilit"] = p["stop"] >= p["zararsiz"] * (1 - 1e-9)
            p["emir_stop"] = max(bot.yuvarla(p["stop"]), p["limit"]) if p["emir_kilit"] else bot.yuvarla(p["stop"])
            if anlik <= p["emir_stop"]:      # fiyat zaten stopun altında: bot piyasadan satar / limit bırakır
                if p["emir_kilit"] and anlik < p["zararsiz"]:
                    p["bekle"] = True
                else:
                    islemler.append({**p["bilgi"], "cikis_zaman": t.strftime("%H:%M"), "cikis": bot.yuvarla(anlik),
                                     "sebep": "IZ STOP" if p["emir_kilit"] else "ZARAR DURDUR",
                                     "sonuc": round((anlik / p["giris"] - 1) * 100, 2),
                                     "max": round((p["tepe_gercek"] / p["giris"] - 1) * 100, 2),
                                     "min": round((p["dip"] / p["giris"] - 1) * 100, 2)})
                    acik.pop(h)

        # 2) tarama: o ana kadar bilinen veriyle aday seçimi (botun kuralları)
        gecmis = b5_ny[zaman + pd.Timedelta(minutes=5) <= t]
        if gecmis.empty:
            continue
        bugun = gecmis[gecmis.index.get_level_values(1).tz_convert(NY) >= acilis]
        if bugun.empty:
            continue
        son_fiyat = bugun.groupby(level=0)["close"].last()
        hacim = bugun.groupby(level=0)["volume"].sum()
        gun_yuzde = (son_fiyat / sembol_onceki.reindex(son_fiyat.index) - 1) * 100
        df = pd.DataFrame({"f": son_fiyat, "g": gun_yuzde, "v": hacim}).dropna()
        df = df[(df["f"] >= bot.MIN_FIYAT) & (df["f"] <= min(BUTCE, bot.MAKS_FIYAT)) & (df["v"] >= bot.MIN_GUNLUK_HACIM * (t - acilis).total_seconds() / 23400)]
        adaylar = list(dict.fromkeys(df[df["g"] > 0].nlargest(bot.ADAY_YUKSELEN, "g").index.tolist()
                                     + df.nlargest(bot.ADAY_AKTIF, "v").index.tolist()))
        if not adaylar:
            continue
        alt = gecmis[gecmis.index.get_level_values(0).isin(adaylar)]
        tablo, _ = bot.gostergeler(alt, t.to_pydatetime())
        if tablo.empty:
            continue
        tablo = tablo[tablo["Fiyat"] <= min(BUTCE, bot.MAKS_FIYAT)]
        sinyaller = bot.sinyal_bul(tablo)
        sinyal_say.append(len(sinyaller))
        if t.strftime("%H:%M") < bot.ILK_ISLEM_SAATI or (kapanis - t).total_seconds() / 60 <= bot.YENI_ISLEM_BITIS_DK:
            continue
        for _, s in sinyaller.iterrows():
            if len(acik) >= bot.MAKS_POZISYON:
                break
            h = s["Hisse"]
            if h in acik or any(x["hisse"] == h and x["cikis_zaman"] >= t.strftime("%H:%M") for x in islemler):
                continue
            m = dk(h); m = m[m.index >= t]
            if m.empty or m.index[0] - t > pd.Timedelta(minutes=1):   # işlem durdurulmuş (halt) / veri yok
                halt.append(h)
                continue
            sinyal_fiyat = float(s["Fiyat"])
            if TEYIT:
                if len(m) < 2 or float(m["close"].iloc[0]) <= sinyal_fiyat or m.index[1] - m.index[0] > pd.Timedelta(minutes=1):
                    continue
                m = m.iloc[1:]
            giris = float(m["open"].iloc[0]) * (1 + bot.KAYMA_YUZDE / 100)
            if KOVALAMA and giris > sinyal_fiyat * (1 + KOVALAMA / 100):
                continue
            adet = int(BUTCE / giris)
            if LIKIDITE:                               # büyük hesapta: mum hacminin %10'undan fazlası alınamaz
                adet = min(adet, int(float(m["volume"].iloc[0]) * LIKIDITE))
            if adet < 1:
                continue
            z = bot.zararsiz_fiyat(giris)
            st = bot.takip_stop_fiyati(giris, giris, z, bot.TAKIP_MESAFE)
            acik[h] = {"giris": giris, "zararsiz": z, "stop": st, "stop0": st, "limit": bot.tavan(z),
                       "emir_stop": bot.yuvarla(st), "emir_kilit": False, "tepe_gercek": giris, "dip": giris,
                       "son": m.index[0], "giris_t": m.index[0], "bilgi": {"gun": str(gun), "hisse": h, "giris_zaman": m.index[0].strftime("%H:%M"),
                                                    "giris": bot.yuvarla(giris), "adet": adet, "puan": int(s["Puan"]),
                                                    "hacimx": s["HacimX"], "15dk": s["15dk%"], "gun%": s["Gun%"]}}
    # kapanışa 20 dk kala hepsini sat
    son_an = kapanis - pd.Timedelta(minutes=bot.HEPSINI_KAPAT_DK)
    for h, p in list(acik.items()):
        s = ilerlet(p, h, p["son"], son_an)
        if not s:
            m = dk(h); m = m[m.index < son_an]
            s = (son_an, float(m["close"].iloc[-1]) if len(m) else p["giris"], "KAPANIS")
        islemler.append({**p["bilgi"], "cikis_zaman": s[0].strftime("%H:%M"), "cikis": bot.yuvarla(s[1]), "sebep": s[2],
                         "sonuc": round((s[1] / p["giris"] - 1) * 100, 2),
                         "max": round((p["tepe_gercek"] / p["giris"] - 1) * 100, 2),
                         "min": round((p["dip"] / p["giris"] - 1) * 100, 2)})
    return islemler, sinyal_say, halt


def ana():
    tam_gunler, tum = gunler()
    test_gunleri = tam_gunler[-GUN_SAYISI:]
    yaz(f"VARYANT {VARYANT}: ilk alım {bot.ILK_ISLEM_SAATI} NY · bütçe {BUTCE:g} $ · mesafe %{bot.TAKIP_MESAFE:g} · kovalama %{KOVALAMA:g} · teyit {'açık' if TEYIT else 'kapalı'}")
    yaz(f"Test günleri: {', '.join(map(str, test_gunleri))}")
    semboller = bot.tum_hisseler(trading)
    yaz(f"Tüm piyasa: {len(semboller)} hisse")
    bas = pd.Timestamp(tum[max(0, tum.index(test_gunleri[0]) - 8)]).tz_localize(NY)
    son = pd.Timestamp(test_gunleri[-1]).tz_localize(NY) + pd.Timedelta(days=1)
    gunluk = bars(semboller, TimeFrame.Day, bas.to_pydatetime(), son.to_pydatetime(), DataFeed.SIP)
    gunluk_kapanis = gunluk["close"].unstack(0)
    gunluk_kapanis.index = pd.to_datetime(gunluk_kapanis.index).tz_convert(NY).date
    gunluk_hacim = gunluk["volume"].unstack(0)
    gunluk_hacim.index = gunluk_kapanis.index
    sonuc = {"gunler": {}, "adimlar": ADIMLAR}
    for gun in test_gunleri:
        onceki = tum[tum.index(gun) - 1]
        f, v = gunluk_kapanis.loc[onceki], gunluk_hacim.loc[onceki]
        havuz = v[(f >= bot.MIN_FIYAT) & (f <= 15)].nlargest(HAVUZ).index.tolist()
        b5 = bars(havuz, TimeFrame(5, TimeFrameUnit.Minute),
                  (pd.Timestamp(gun).tz_localize(NY) - timedelta(days=12)).to_pydatetime(),
                  (pd.Timestamp(gun).tz_localize(NY) + pd.Timedelta(hours=16)).to_pydatetime(), DataFeed.IEX)
        yaz(f"\n=== {gun} · havuz {len(havuz)} hisse (önceki gün 0,5–15 $, en hacimli) ===")
        sonuc["gunler"][str(gun)] = {}
        for adim in ADIMLAR:
            islemler, ss, halt = simule(gun, onceki, adim, gunluk, b5, f)
            sonuc["gunler"][str(gun)][adim] = {"islemler": islemler, "sinyal_adim": ss, "halt": halt}
            yaz(f"-- bot {adim} dk'da bir çalışırsa: {len(ss)} tarama, ort. {np.mean(ss) if ss else 0:.1f} AL sinyali/tarama, "
                f"{len(islemler)} işlem, işlemi durdurulmuş (halt) sinyal: {len(set(halt))}")
            for x in islemler:
                yaz(f"   {x['hisse']:6} {x['giris_zaman']}→{x['cikis_zaman']} {x['giris']}→{x['cikis']} "
                    f"%{x['sonuc']:+.2f} (en yüksek %{x['max']:+.2f}, en düşük %{x['min']:+.2f}) {x['sebep']} · puan {x['puan']} hacim {x['hacimx']}x 15dk %{x['15dk']}")
    for adim in ADIMLAR:
        tum_is = [x for g in sonuc["gunler"].values() for x in g[adim]["islemler"]]
        if not tum_is:
            yaz(f"\nÖZET {adim} dk: işlem yok"); continue
        s = pd.Series([x["sonuc"] for x in tum_is])
        tutar = sum(x["adet"] * x["giris"] * x["sonuc"] / 100 for x in tum_is)
        sebep = pd.Series([x["sebep"] for x in tum_is]).value_counts().to_dict()
        yaz(f"\nÖZET {adim} dk: {len(s)} işlem · kazanan %{100 * (s > 0).mean():.0f} · ort. %{s.mean():+.2f} · "
            f"toplam {tutar:+.2f} $ · en iyi %{s.max():+.2f} · en kötü %{s.min():+.2f} · çıkışlar {sebep}")
        sonuc[f"ozet_{adim}"] = {"adet": len(s), "kazanan": round(100 * (s > 0).mean(), 1), "ort": round(s.mean(), 3),
                                 "toplam_usd": round(tutar, 2), "sebep": sebep}
    with open("test_sonuc.json", "w") as f:
        json.dump(sonuc, f, ensure_ascii=False, indent=1, default=str)
    with open("test_sonuc.txt", "w") as f:
        f.write("\n".join(satir))


if __name__ == "__main__":
    ana()
