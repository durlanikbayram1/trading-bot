"""
ABD MOMENTUM - otonom tarama ve al-sat botu (SANAL hesap, öğrenme amaçlı)

GitHub Actions'ta hafta içi her 5 dakikada bir çalışır:
  1) Piyasayı ve risk kurallarını kontrol eder
  2) Hisseleri tarar (radar), sinyal varsa ve otomatik işlem açıksa alım yapar
  3) Kâr-al / zarar-kes satışlarını ve gün sonu özetini Telegram'a bildirir
  4) Mini uygulama için site/panel.json ve site/analiz.json dosyalarını yazar
  5) Günde bir kez, kapanıştan sonra sinyallerin 1 yıllık isabetini test eder
"""
import os
import json
import subprocess
import re
import shutil
from datetime import timedelta
import numpy as np
import pandas as pd
import requests
from alpaca.trading.client import TradingClient
from alpaca.trading.requests import (MarketOrderRequest, StopOrderRequest, StopLimitOrderRequest,
                                     LimitOrderRequest, ReplaceOrderRequest,
                                     GetOrdersRequest, GetCalendarRequest, GetAssetsRequest)
from alpaca.trading.enums import (OrderSide, TimeInForce, QueryOrderStatus,
                                  AssetClass, AssetStatus)
import math
import time
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockSnapshotRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from alpaca.data.enums import DataFeed

# ============================ AYARLAR ============================
# Sabit liste artık sadece günlük doğruluk testi için kullanılır.
# Canlı tarama TÜM ABD hisselerinden (NYSE, NASDAQ, AMEX, ARCA, BATS) her seferinde yeniden seçilir.
HISSELER = ["AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "META", "GOOGL", "AMD",
            "NFLX", "PLTR", "INTC", "COIN", "SOFI", "MARA", "RIVN", "NIO",
            "UBER", "SHOP", "SNAP", "F"]
BORSALAR = {"NYSE", "NASDAQ", "AMEX", "ARCA", "NYSEARCA", "BATS"}   # OTC hariç
MIN_FIYAT = 0.50           # 0,50 $ altı hisseler taranmaz
MAKS_FIYAT = 10.0          # günlük sıçramalar genelde 10 $ altında: üstü taranmaz
MIN_GUNLUK_HACIM = 20000   # bugünkü (IEX) hacim en az bu kadar adet olmalı (sığ hisseleri eler)
ADAY_YUKSELEN = 60         # tüm piyasadan bugün en çok yükselen kaç hisse ayrıntılı taranır
ADAY_AKTIF = 40            # + en çok işlem gören kaç hisse ayrıntılı taranır
PANEL_SATIR = 40           # mini uygulamada gösterilecek en iyi aday sayısı
OTOMATIK_ISLEM = os.environ.get("OTOMATIK", "acik").lower() != "kapali"   # GitHub değişkeni
HACIM_ESIGI = 3.0          # hacim, önceki günlerin aynı saatindeki ortalamanın kaç katı
FIYAT_ESIGI = 0.5          # son 15 dk'da en az % kaç yükseliş
MAKS_POZISYON = 10         # aynı anda en fazla 10 hisse (kullanıcı isteği)
POZISYON_ORANI = 0.10      # her pozisyon için bakiyenin %10u: 10 pozisyon aynı anda sığsın (sadece TAM adet)
MAKS_ISLEM_USD = None      # işlem başına üst sınır ($); None = sınır yok, bakiyeye göre (POZISYON_ORANI)


def pozisyon_butcesi(deger):
    return min(deger * POZISYON_ORANI, MAKS_ISLEM_USD) if MAKS_ISLEM_USD else deger * POZISYON_ORANI
# ---- Çıkış yöntemi: kripto botundaki "takip eden stop" ile birebir aynı ----
# Her şey MALİYETE göre (alış + satış komisyonu + kayma dahil):
#  - Başlangıç stopu: stop'ta satılırsa net zarar = TAKIP_MESAFE (%1).
#  - Hisse ne kadar yükselirse stop da o kadar yükselir (sadece yukarı, asla aşağı inmez).
#  - Yükseliş +%1'e ulaşınca (dahil) net kârın en az %70'i korunur.
#  - Fiyat komisyon dahil maliyeti bir kez geçince stop en az maliyete çekilir: artık zararla kapanmaz.
#    Fiyat maliyetin altına sıçrarsa piyasadan satılmaz, maliyet fiyatında limit satış bekler;
#    ani çöküşte (ilk stop seviyesi) son çare olarak piyasadan satılır.
#  - Sabit hedef yok; hedef sadece gösterim içindir (bu fiyatta satılmaz).
TAKIP_MESAFE = 1.5          # % (kripto botundaki 150 ayarı; 5 günlük simülasyonda en iyi sonuç)
KAR_KILIT_BASLA = 1.0       # coin bu kadar yükselince kâr kilidi devreye girer
KAR_KORU_ORAN = 0.70        # kilit devredeyken net kârın en az %70'i korunur
BASABAS_KILIT_NET_YUZDE = 0.0
GOSTERIM_HEDEF = 2.0        # panelde gösterilen hedef (%), bu fiyatta satılmaz
ALIS_KOMISYON_YUZDE = 0.0   # Alpaca hisse komisyonu yok
SATIS_KOMISYON_YUZDE = 0.0
KAYMA_YUZDE = 0.05          # piyasa emrinde kayma payı (kripto botuyla aynı)
ILK_ISLEM_SAATI = "09:45"
YENI_ISLEM_BITIS_DK = 45
HEPSINI_KAPAT_DK = 20
KONTROL_MUM = 6            # sinyal doğruluğu: 6 mum (30 dk) sonra kontrol
TEST_GUN = 365             # doğruluk testi kaç günlük veriyle yapılır
ALSAT_BILDIRIMI = False     # alış/satış mesajları Telegram'a gönderilmesin (kullanıcı isteği); kayıtlara yine yazılır
# ---- Sürekli çalışma (GitHub Actions içinde seans boyunca döngü) ----
DONGU = os.environ.get("DONGU") == "1"
DONGU_DK = int(os.environ.get("DONGU_DK", "330"))   # bir çalışmanın en uzun süresi (GitHub sınırı 360 dk)
HAFIF_SN = 20              # stop/satış kontrolü kaç saniyede bir
TARAMA_SN = 120            # tüm piyasa taraması kaç saniyede bir
YAYIN_SN = 60              # mini uygulama verisi kaç saniyede bir yayınlansın
# =================================================================

NY = "America/New_York"
DURUM_DOSYASI = "durum.json"
SON_TARAMA = None          # son taramanın tablosu
SON_BARS = None            # son taramanın mum verisi (analiz ekranı için)
KAYIT = []


# ---------------------------------------------------------------- yardımcılar
OLAYLAR = []               # zaman damgalı tüm olaylar (GitHub 'kayit' dalına yazılır)
SINYAL_KAYDI = []          # her AL sinyali ve bot ne yaptı
ISLEM_KAYDI = []           # kapanan her işlem, ayrıntılarıyla


def kaydet(*parcalar):
    satir = " ".join(str(p) for p in parcalar)
    KAYIT.append(satir)
    OLAYLAR.append(f"{pd.Timestamp.now(tz=NY):%Y-%m-%d %H:%M:%S} {satir}")


def panel_adresi():
    depo = os.environ.get("GITHUB_REPOSITORY")
    if not depo:
        return None
    sahip, ad = depo.split("/")
    return f"https://{sahip.lower()}.github.io/{ad}/"


_SON_BILDIRIM = {}


def bildir(mesaj):
    simdi_sn = time.time() if "time" in globals() else 0
    if mesaj.startswith("⚠️") and simdi_sn - _SON_BILDIRIM.get(mesaj[:80], -1e9) < 900:
        return                      # aynı hata mesajını 15 dk içinde tekrar gönderme
    _SON_BILDIRIM[mesaj[:80]] = simdi_sn
    token, sohbet = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not sohbet:
        return
    veri = {"chat_id": sohbet, "text": mesaj}
    panel = panel_adresi()
    if panel:
        veri["reply_markup"] = {"inline_keyboard": [[{"text": "📊 Paneli aç", "web_app": {"url": panel}}]]}
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json=veri, timeout=10)
    except Exception as e:
        (lambda *a,**k:None)(f"Telegram hatası: {e}")


def durum_oku():
    try:
        with open(DURUM_DOSYASI) as f:
            return json.load(f)
    except Exception:
        return {}


def durum_yaz(durum):
    with open(DURUM_DOSYASI, "w") as f:
        json.dump(durum, f)


# ---------------------------------------------------------------- hesap (panelden giriş)
# Mini uygulamadaki Ayarlar → Hesap bölümünden girilen Alpaca anahtarları Telegram üzerinden bota gelir,
# bot anahtarları doğrular, TELEGRAM_TOKEN'dan türetilen anahtarla ŞİFRELEYİP 'hesap' dalına yazar.
# Kayıtlı hesap varsa bot onu kullanır; yoksa GitHub'daki ALPACA_KEY / ALPACA_SECRET kullanılır.
HESAP_DAL = "hesap"
_HESAP = {}


def _sifre():
    from cryptography.fernet import Fernet
    import hashlib, base64
    tok = os.environ.get("TELEGRAM_TOKEN", "")
    if not tok:
        raise RuntimeError("TELEGRAM_TOKEN yok")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("hesap-v1:" + tok).encode()).digest()))


def _git_dal_oku(dal, dosya):
    ws = os.environ.get("GITHUB_WORKSPACE")
    if not ws:
        return None
    r = subprocess.run(["git", "-C", ws, "fetch", "-q", "--depth", "1", "origin", dal], capture_output=True, text=True, timeout=60)
    if r.returncode:
        return None
    r = subprocess.run(["git", "-C", ws, "show", f"FETCH_HEAD:{dosya}"], capture_output=True, text=True, timeout=30)
    return r.stdout if r.returncode == 0 else None


def _git_dal_yaz(dal, dosyalar):
    """dosyalar: {ad: içerik veya None}. Dalı tek commit olarak (geçmişsiz) yeniden yazar."""
    ws, depo = os.environ.get("GITHUB_WORKSPACE"), os.environ.get("GITHUB_REPOSITORY")
    if not ws or not depo:
        raise RuntimeError("GitHub ortamı yok")
    d = f"/tmp/dal_{dal}"
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    for ad, icerik in dosyalar.items():
        with open(os.path.join(d, ad), "w") as f:
            f.write(icerik)
    git = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.name=bot", "-c", "user.email=bot@users.noreply.github.com",
                                     *_git_kimlik(), *a], capture_output=True, text=True, timeout=60)
    git("init", "-q", "-b", dal)
    git("add", "-A")
    git("commit", "-q", "-m", "hesap")
    r = git("push", "-q", "-f", f"https://github.com/{depo}.git", dal)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[:200])


def hesap_oku():
    if "yuklendi" in _HESAP:
        return _HESAP.get("bilgi")
    _HESAP["yuklendi"] = True
    try:
        ham = _git_dal_oku(HESAP_DAL, "hesap.enc")
        if ham and ham.strip():
            _HESAP["bilgi"] = json.loads(_sifre().decrypt(ham.strip().encode()).decode())
    except Exception as e:
        kaydet(f"⚠️ Kayıtlı hesap okunamadı, GitHub anahtarları kullanılıyor: {type(e).__name__}")
    return _HESAP.get("bilgi")


def istemciler():
    b = hesap_oku()
    if b:
        key, secret = b["key"], b["secret"]
    else:
        key, secret = os.environ["ALPACA_KEY"], os.environ["ALPACA_SECRET"]
    return TradingClient(key, secret, paper=True), StockHistoricalDataClient(key, secret)


def hesap_kaynak():
    b = hesap_oku()
    if b:
        return {"kaynak": "Panel", "baglanma": b.get("zaman"), "key": b["key"][:4] + "…" + b["key"][-4:]}
    k = os.environ.get("ALPACA_KEY", "")
    return {"kaynak": "GitHub", "baglanma": None, "key": (k[:4] + "…" + k[-4:]) if len(k) > 8 else ""}


def _maske(no):
    no = str(no or "")
    return (no[:2] + "•" * max(0, len(no) - 6) + no[-4:]) if len(no) > 6 else no


def hesap_baglan(key, secret):
    """Anahtarları doğrular; eski hesaptaki açık pozisyonları kapatır; yeni hesabı şifreli kaydeder."""
    key, secret = key.strip(), secret.strip()
    if not (12 <= len(key) <= 40 and 20 <= len(secret) <= 80) or not key.isalnum():
        return False, "Anahtar biçimi hatalı. API Key ID ve Secret Key'i Alpaca'daki gibi, boşluksuz girin."
    try:
        yeni = TradingClient(key, secret, paper=True)
        h = yeni.get_account()
    except Exception as e:
        return False, f"Alpaca bu anahtarları kabul etmedi ({str(e)[:120]}). Paper (demo) hesabın anahtarı olduğundan emin olun."
    eski_not = ""
    try:
        eski = istemciler()[0]
        if str(eski.get_account().account_number) != str(h.account_number):
            pozlar = eski.get_all_positions()
            if pozlar:
                eski.close_all_positions(cancel_orders=True)
                eski_not = f"\nEski hesaptaki {len(pozlar)} açık pozisyon kapatıldı (sahipsiz kalmasın diye)."
    except Exception:
        pass
    bilgi = {"key": key, "secret": secret, "zaman": pd.Timestamp.now(tz=NY).isoformat(), "hesap_no": str(h.account_number)}
    _git_dal_yaz(HESAP_DAL, {"hesap.enc": _sifre().encrypt(json.dumps(bilgi).encode()).decode(),
                             "README.md": "Panelden bağlanan Alpaca hesabı (şifreli). Silmek için panelde Çıkış yap.\n"})
    _HESAP.clear()
    _HESAP.update(yuklendi=True, bilgi=bilgi)
    return True, (f"✅ Hesaba giriş yapıldı: {_maske(h.account_number)}\n"
                  f"Bakiye {float(h.equity):,.2f} $ · nakit {float(h.cash):,.2f} $\n"
                  f"Bot bundan sonra bu hesapla çalışır.{eski_not}")


def hesap_cikis():
    _git_dal_yaz(HESAP_DAL, {"README.md": "Panelden bağlı hesap yok; bot GitHub'daki anahtarları kullanır.\n"})
    _HESAP.clear()
    _HESAP.update(yuklendi=True, bilgi=None)
    return "🚪 Panel hesabından çıkış yapıldı. Bot GitHub'daki varsayılan anahtarlarla çalışacak."


# ---------------------------------------------------------------- Finnhub (sadece kayıt amaçlı anlık veri)
# Anahtar panelden/Telegram'dan gelir, 'finnhub' dalına ŞİFRELİ yazılır. Akış alım/satıma karışmaz.
FINNHUB_DAL = "finnhub"
_FH = {}                    # "anahtar": str|None, "akis": FinnhubAkis
FINNHUB_KAYIT = []          # tamamlanan 1 dk mumlar (kayit dalına yazılır)


def finnhub_anahtar():
    if "yuklendi" not in _FH:
        _FH["yuklendi"] = True
        _FH["anahtar"] = os.environ.get("FINNHUB_KEY") or None
        try:
            ham = _git_dal_oku(FINNHUB_DAL, "finnhub.enc")
            if ham and ham.strip():
                _FH["anahtar"] = _sifre().decrypt(ham.strip().encode()).decode()
        except Exception as e:
            kaydet(f"⚠️ Finnhub anahtarı okunamadı: {type(e).__name__}")
    return _FH.get("anahtar")


def finnhub_kaydet(anahtar):
    from finnhub_akis import anahtar_dogrula
    anahtar = (anahtar or "").strip()
    if not (10 <= len(anahtar) <= 64) or not anahtar.replace("_", "").replace("-", "").isalnum():
        return False, "Finnhub anahtarının biçimi hatalı. finnhub.io panelindeki API Key'i boşluksuz girin."
    tamam, neden = anahtar_dogrula(anahtar, requests)
    if not tamam:
        return False, neden + ". Anahtarı kontrol edip tekrar deneyin."
    _git_dal_yaz(FINNHUB_DAL, {"finnhub.enc": _sifre().encrypt(anahtar.encode()).decode(),
                               "README.md": "Panelden girilen Finnhub anahtarı (şifreli). Sadece veri kaydı için.\n"})
    _FH.update(yuklendi=True, anahtar=anahtar)
    return True, ("✅ Finnhub anahtarı kaydedildi.\nBot seansta en hareketli 50 hisseyi Finnhub'dan anlık izleyip "
                  "kayda alacak. Alım-satıma karışmaz; veri IEX'ten iyi mi, gün sonunda karşılaştırılacak.")


def finnhub_sil():
    _git_dal_yaz(FINNHUB_DAL, {"README.md": "Finnhub anahtarı yok.\n"})
    _FH.update(yuklendi=True, anahtar=None)
    return "🗑 Finnhub anahtarı silindi. Anlık veri kaydı durdu."


def finnhub_akis_esitle(semboller=None):
    """Akışı anahtara göre başlatır/durdurur; istenirse izlenen hisseleri günceller."""
    anahtar, akis = finnhub_anahtar(), _FH.get("akis")
    if akis and akis.anahtar != anahtar:
        akis.durdur()
        _FH.pop("akis", None)
        akis = None
    if anahtar and not akis:
        try:
            from finnhub_akis import FinnhubAkis
            akis = _FH["akis"] = FinnhubAkis(anahtar)
            kaydet("📡 Finnhub anlık veri akışı başlatıldı (sadece kayıt).")
        except Exception as e:
            kaydet(f"⚠️ Finnhub akışı başlatılamadı: {type(e).__name__}: {e}")
            return None
    if akis and semboller is not None:
        akis.abone_ol(semboller)
    return akis


def finnhub_topla():
    akis = _FH.get("akis")
    if akis:
        FINNHUB_KAYIT.extend(akis.biten_mumlar())


# ---------------------------------------------------------------- Telegram komutları
def _tg(metod, **veri):
    token = os.environ.get("TELEGRAM_TOKEN")
    if not token:
        return None
    r = requests.post(f"https://api.telegram.org/bot{token}/{metod}", json=veri, timeout=15)
    return r.json()


def panel_url():
    depo = os.environ.get("GITHUB_REPOSITORY", "durlanikbayram1/trading-bot")
    sahip, ad = depo.split("/")
    return f"https://{sahip.lower()}.github.io/{ad}/"


def telegram_dinle(durum):
    global ALSAT_BILDIRIMI, OTOMATIK_ISLEM
    if "otomatik" in durum:                     # panelden açılıp kapatılan otomatik al-sat
        OTOMATIK_ISLEM = bool(durum["otomatik"])
    if "alsat_bildirim" in durum:               # panelden açılıp kapatılan ayar
        ALSAT_BILDIRIMI = bool(durum["alsat_bildirim"])
    """Bota gelen mesajları okur: panelden hesap girişi/çıkışı, /hesap, /cikis, /panel komutları.
    Sadece TELEGRAM_CHAT_ID sohbetinden gelenler işlenir; anahtar içeren mesajlar okunur okunmaz silinir."""
    sohbet = str(os.environ.get("TELEGRAM_CHAT_ID", ""))
    degisti = False
    if not os.environ.get("TELEGRAM_TOKEN") or not sohbet:
        return degisti
    if not durum.get("menu_v2"):
        # alttaki klavye düğmesini kaldır; panel menü düğmesinden açılır, Alpaca girişi HESAP sekmesinde
        try:
            onceki = (_tg("getChatMenuButton", chat_id=int(sohbet)) or {}).get("result")
            kaydet(f"   önceki menü düğmesi: {json.dumps(onceki, ensure_ascii=False)[:200]}")
            _tg("setChatMenuButton", chat_id=int(sohbet), menu_button={
                "type": "web_app", "text": "Panel", "web_app": {"url": panel_url() + "?v=3"}})
            if durum.get("klavye_v1"):
                _tg("sendMessage", chat_id=sohbet, reply_markup={"remove_keyboard": True},
                    text="Alttaki Panel düğmesi kaldırıldı. Paneli sol alttaki menü düğmesinden açın; "
                         "Alpaca hesabına giriş HESAP sekmesinde.")
            durum["menu_v2"] = True
        except Exception as e:
            kaydet(f"   menü düğmesi ayarlanamadı: {e}")
    if not durum.get("bot_kullanici"):
        try:
            durum["bot_kullanici"] = ((_tg("getMe") or {}).get("result") or {}).get("username")
        except Exception:
            pass
    try:
        cevap = _tg("getUpdates", offset=durum.get("tg_offset", 0), timeout=0,
                    allowed_updates=["message"]) or {}
    except Exception as e:
        kaydet(f"   Telegram okunamadı: {e}")
        return degisti
    if not cevap.get("ok"):
        kaydet(f"⚠️ Telegram mesajları okunamadı: {str(cevap.get('description'))[:120]}")
        return degisti
    for u in cevap.get("result", []):
        durum["tg_offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != sohbet:
            continue
        istek = None
        if m.get("web_app_data"):
            try:
                istek = json.loads(m["web_app_data"].get("data") or "{}")
            except Exception:
                istek = {}
        else:
            parca = (m.get("text") or "").split()
            if parca and parca[0].split("@")[0] in ("/hesap", "/giris"):
                istek = {"t": "hesap", "k": parca[1] if len(parca) > 1 else "", "s": parca[2] if len(parca) > 2 else ""}
            elif parca and parca[0].split("@")[0] in ("/cikis", "/hesap_sil"):
                istek = {"t": "cikis"}
            elif parca and parca[0].split("@")[0] == "/finnhub":
                istek = {"t": "finnhub", "k": parca[1] if len(parca) > 1 else ""}
            elif parca and parca[0].split("@")[0] == "/start" and len(parca) > 1:
                # panelin HESAP sekmesinden gelen bağlantı: /start h_<KEY>_<SECRET> veya /start cikis
                p1 = parca[1]
                if p1.startswith("h_") and p1.count("_") >= 2:
                    _, k_, s_ = p1.split("_", 2)
                    istek = {"t": "hesap", "k": k_, "s": s_}
                elif p1.startswith("k_"):           # iki adımlı giriş, 1. adım: API Key ID
                    durum["bekleyen_key"] = {"k": _sifre().encrypt(p1[2:].encode()).decode(),
                                             "zaman": pd.Timestamp.now(tz=NY).isoformat()}
                    _tg("deleteMessage", chat_id=sohbet, message_id=m["message_id"])
                    _tg("sendMessage", chat_id=sohbet, text="🔑 API Key alındı. Şimdi panelde 2. adımla Secret Key'i gönderin.")
                    continue
                elif p1.startswith("s_"):           # 2. adım: Secret Key
                    b = durum.pop("bekleyen_key", None)
                    if b and pd.Timestamp.now(tz=NY) - pd.Timestamp(b["zaman"]) < pd.Timedelta(hours=2):
                        istek = {"t": "hesap", "k": _sifre().decrypt(b["k"].encode()).decode(), "s": p1[2:]}
                    else:
                        _tg("deleteMessage", chat_id=sohbet, message_id=m["message_id"])
                        _tg("sendMessage", chat_id=sohbet, text="❌ Önce 1. adımla API Key'i gönderin.")
                        continue
                elif p1 == "cikis":
                    istek = {"t": "cikis"}
                elif p1.startswith("f_"):           # panelden Finnhub anahtarı
                    istek = {"t": "finnhub", "k": p1[2:]}
                elif p1 == "fh_sil":
                    istek = {"t": "finnhub_sil"}
                elif p1 in ("oto_ac", "oto_kapat"):
                    OTOMATIK_ISLEM = durum["otomatik"] = p1 == "oto_ac"
                    _tg("deleteMessage", chat_id=sohbet, message_id=m["message_id"])
                    _tg("sendMessage", chat_id=sohbet, text="🤖 Otomatik al-sat AÇILDI: bot sinyallerde kendisi alım yapacak." if OTOMATIK_ISLEM
                        else "⏸ Otomatik al-sat KAPATILDI: yeni alım yapılmaz. Açık pozisyonların stopları yönetilmeye devam eder.")
                    kaydet(f"Otomatik al-sat: {'açık' if OTOMATIK_ISLEM else 'kapalı'}")
                    degisti = True
                    continue
                elif p1 in ("bildirim_ac", "bildirim_kapat"):
                    ALSAT_BILDIRIMI = durum["alsat_bildirim"] = p1 == "bildirim_ac"
                    _tg("deleteMessage", chat_id=sohbet, message_id=m["message_id"])
                    _tg("sendMessage", chat_id=sohbet, text="🔔 Alış/satış mesajları AÇILDI." if ALSAT_BILDIRIMI
                        else "🔕 Alış/satış mesajları KAPATILDI. İşlemleri panelden takip edebilirsiniz.")
                    kaydet(f"Alış/satış bildirimleri: {'açık' if ALSAT_BILDIRIMI else 'kapalı'}")
                    degisti = True
                    continue
        if not istek:
            continue
        if istek.get("t") == "hesap":
            try:
                _tg("deleteMessage", chat_id=sohbet, message_id=m["message_id"])   # anahtarlar sohbette kalmasın
            except Exception:
                pass
            try:
                tamam, mesaj = hesap_baglan(istek.get("k", ""), istek.get("s", ""))
            except Exception as e:
                tamam, mesaj = False, f"Hesap kaydedilemedi: {str(e)[:150]}"
            if tamam:
                degisti = True
                for a in ("pozlar", "giris_bilgi"):
                    durum.pop(a, None)
            kaydet(("🔑 " if tamam else "❌ Hesap girişi: ") + mesaj.split(chr(10))[0])
            _tg("sendMessage", chat_id=sohbet, text=mesaj if tamam else "❌ " + mesaj)
        elif istek.get("t") == "finnhub":
            try:
                _tg("deleteMessage", chat_id=sohbet, message_id=m["message_id"])   # anahtar sohbette kalmasın
            except Exception:
                pass
            try:
                tamam, mesaj = finnhub_kaydet(istek.get("k", ""))
            except Exception as e:
                tamam, mesaj = False, f"Finnhub anahtarı kaydedilemedi: {str(e)[:150]}"
            degisti = degisti or tamam
            kaydet(("📡 " if tamam else "❌ Finnhub: ") + mesaj.split(chr(10))[0])
            _tg("sendMessage", chat_id=sohbet, text=mesaj if tamam else "❌ " + mesaj)
        elif istek.get("t") == "finnhub_sil":
            try:
                mesaj = finnhub_sil()
                degisti = True
            except Exception as e:
                mesaj = f"❌ Silinemedi: {str(e)[:150]}"
            kaydet(mesaj)
            _tg("sendMessage", chat_id=sohbet, text=mesaj)
        elif istek.get("t") == "cikis":
            try:
                mesaj = hesap_cikis()
                degisti = True
                durum.pop("pozlar", None)
            except Exception as e:
                mesaj = f"❌ Çıkış yapılamadı: {str(e)[:150]}"
            kaydet(mesaj)
            _tg("sendMessage", chat_id=sohbet, text=mesaj)
    return degisti


def yuvarla(fiyat):
    """Alpaca kuralı: 1 $ altı fiyatlarda en fazla 4, üstünde 2 ondalık."""
    return round(float(fiyat), 4 if fiyat < 1 else 2)


def zararsiz_fiyat(giris):
    """Bu fiyatın altında satılırsa (alış + satış komisyonu + kayma sonrası) zarar edilir."""
    return giris / ((1 - ALIS_KOMISYON_YUZDE / 100) * (1 - KAYMA_YUZDE / 100) * (1 - SATIS_KOMISYON_YUZDE / 100))


def takip_stop_fiyati(tepe, giris, zararsiz, mesafe):
    """Kripto botundaki fonksiyonun birebir aynısı."""
    yukselis = (tepe / giris - 1) * 100
    net = yukselis - mesafe                                  # stop'ta satılırsa net sonuç (%)
    net_kar = (tepe / zararsiz - 1) * 100                    # tepede satılsaydı net kâr
    if yukselis >= KAR_KILIT_BASLA - 1e-9:                   # %1 dahil
        net = max(net, KAR_KORU_ORAN * net_kar)
    if net_kar >= BASABAS_KILIT_NET_YUZDE - 1e-9:            # maliyet kilidi
        net = max(net, 0.0)
    return zararsiz * (1 + net / 100)


def ema(seri, n):
    return seri.ewm(span=n, adjust=False).mean()


def normal_seans(d):
    """Alpaca mumlarını New York saatine çevirip sadece 09:30-16:00 arasını bırakır."""
    d = d.copy()
    d.index = pd.to_datetime(d.index).tz_convert(NY)
    d["saat"] = d.index.strftime("%H:%M")
    d = d[(d["saat"] >= "09:30") & (d["saat"] < "16:00")]
    d["tarih"] = d.index.date
    return d


# ---------------------------------------------------------------- tarama (radar)
def gostergeler(bars, simdi):
    """Her hissenin son TAMAMLANMIŞ mumunu değerlendirir; radar tablosunu döndürür."""
    satirlar, analiz = [], {}
    for h in bars.index.get_level_values(0).unique():
        d = bars.xs(h, level=0)
        d = d[pd.to_datetime(d.index).tz_convert(NY) + pd.Timedelta(minutes=5) <= simdi]
        d = normal_seans(d)
        if len(d) < 30:
            continue
        d["ort_hacim"] = d.groupby("saat")["volume"].transform(
            lambda s: s.shift(1).rolling(5, min_periods=3).mean())
        d["HacimX"] = d["volume"] / d["ort_hacim"]
        d["degisim"] = (d["close"] / d.groupby("tarih")["close"].shift(3) - 1) * 100
        d["e9"], d["e21"], d["e50"] = ema(d["close"], 9), ema(d["close"], 21), ema(d["close"], 50)
        bugun = d[d["tarih"] == d["tarih"].iloc[-1]]
        tp = (bugun["high"] + bugun["low"] + bugun["close"]) / 3
        vwap = (tp * bugun["volume"]).cumsum().iloc[-1] / bugun["volume"].cumsum().iloc[-1]
        dunku_kapanis = d[d["tarih"] < d["tarih"].iloc[-1]]["close"]
        son = d.iloc[-1]

        hx = float(son["HacimX"]) if pd.notna(son["HacimX"]) else 0.0
        dg = float(son["degisim"]) if pd.notna(son["degisim"]) else 0.0
        kosul = {
            "hacim": hx >= HACIM_ESIGI,
            "yukselis": dg >= FIYAT_ESIGI,
            "ema": son["e9"] > son["e21"],
            "vwap": son["close"] > vwap,
            "kirilim": len(bugun) > 1 and son["close"] > bugun["high"].iloc[:-1].max(),
        }
        puan = int(min(hx / HACIM_ESIGI, 1.5) / 1.5 * 35 + min(max(dg, 0) / FIYAT_ESIGI, 2) / 2 * 25
                   + 15 * kosul["ema"] + 15 * kosul["vwap"] + 10 * kosul["kirilim"])
        gerekce = [f"Hacim {hx:.1f}x".replace(".", ",")]
        if kosul["vwap"]: gerekce.append("VWAP üstü")
        if kosul["ema"]: gerekce.append("EMA 9 > 21")
        if kosul["kirilim"]: gerekce.append("Gün içi zirve kırılımı")
        etiket = "AL" if kosul["hacim"] and kosul["yukselis"] else ("İZLE" if puan >= 50 else "")

        satirlar.append({
            "Hisse": h, "Zaman": d.index[-1].strftime("%m-%d %H:%M"),
            "Fiyat": yuvarla(son["close"]),
            "HacimX": round(hx, 1), "15dk%": round(dg, 2),
            "Gun%": round((son["close"] / dunku_kapanis.iloc[-1] - 1) * 100, 2) if len(dunku_kapanis) else 0.0,
            "Puan": puan, "Etiket": etiket, "Gerekce": " · ".join(gerekce),
        })
        son3 = d[d["tarih"].isin(sorted(d["tarih"].unique())[-3:])]
        analiz[h] = {
            "t": son3.index.strftime("%m-%d %H:%M").tolist(),
            "o": son3["open"].round(2).tolist(), "h": son3["high"].round(2).tolist(),
            "l": son3["low"].round(2).tolist(), "c": son3["close"].round(2).tolist(),
            "v": son3["volume"].astype(int).tolist(),
        }
    return pd.DataFrame(satirlar), analiz


_HISSE_ONBELLEK = {}


def tum_hisseler(trading):
    """Alpaca'da işlem görebilen tüm ABD hisseleri (OTC hariç). Liste günde bir kez çekilir."""
    gun = pd.Timestamp.now(tz=NY).strftime("%Y-%m-%d")
    if _HISSE_ONBELLEK.get("gun") == gun:
        return _HISSE_ONBELLEK["liste"]
    varliklar = trading.get_all_assets(GetAssetsRequest(asset_class=AssetClass.US_EQUITY,
                                                        status=AssetStatus.ACTIVE))
    liste = [a.symbol for a in varliklar
            if a.tradable and str(getattr(a.exchange, "value", a.exchange)) in BORSALAR
            and "." not in a.symbol and "/" not in a.symbol]
    _HISSE_ONBELLEK.update(gun=gun, liste=liste)
    return liste


def aday_sec(trading, veri, maks_fiyat):
    """Tüm piyasanın anlık görüntüsünü alır; alınabilir fiyattaki en çok yükselen ve
    en aktif hisseleri ayrıntılı tarama için seçer."""
    semboller = tum_hisseler(trading)
    satirlar = []
    for i in range(0, len(semboller), 500):
        try:
            snap = veri.get_stock_snapshot(StockSnapshotRequest(symbol_or_symbols=semboller[i:i + 500],
                                                                feed=DataFeed.IEX))
        except Exception as e:
            kaydet(f"   anlık veri hatası ({i}): {e}")
            continue
        for s, v in snap.items():
            if not v or not v.daily_bar or not v.previous_daily_bar or not v.latest_trade:
                continue
            fiyat, onceki = float(v.latest_trade.price), float(v.previous_daily_bar.close)
            if onceki <= 0 or not (MIN_FIYAT <= fiyat <= maks_fiyat):
                continue
            hacim = float(v.daily_bar.volume or 0)
            if hacim < MIN_GUNLUK_HACIM:
                continue
            satirlar.append((s, (fiyat / onceki - 1) * 100, hacim))
    df = pd.DataFrame(satirlar, columns=["s", "gun", "hacim"])
    if df.empty:
        return [], len(semboller)
    yukselen = df[df["gun"] > 0].nlargest(ADAY_YUKSELEN, "gun")["s"].tolist()
    aktif = df.nlargest(ADAY_AKTIF, "hacim")["s"].tolist()
    return list(dict.fromkeys(yukselen + aktif)), len(semboller)


def tara(veri, simdi, trading=None, maks_fiyat=None):
    global SON_TARAMA, SON_BARS
    adaylar, toplam = [], 0
    if trading is not None:
        try:
            adaylar, toplam = aday_sec(trading, veri, maks_fiyat or 1e9)
        except Exception as e:
            kaydet(f"   tüm piyasa taraması hatası: {e}")
    if not adaylar:
        adaylar = HISSELER                     # yedek: piyasa görüntüsü alınamazsa eski liste
    else:
        kaydet(f"🌎 Tüm piyasa: {toplam} hisse tarandı, {len(adaylar)} aday ayrıntılı inceleniyor "
               f"(fiyat {MIN_FIYAT:g}-{maks_fiyat:g} $)")
    istek = StockBarsRequest(symbol_or_symbols=adaylar, timeframe=TimeFrame(5, TimeFrameUnit.Minute),
                             start=simdi - timedelta(days=12), end=simdi, feed=DataFeed.IEX)
    tablo, bars = gostergeler(veri.get_stock_bars(istek).df, simdi)
    if maks_fiyat and not tablo.empty:          # bakiye üstündeki hisseler listeye hiç girmez (yedek liste dahil)
        tablo = tablo[tablo["Fiyat"] <= maks_fiyat]
        bars = {h: v for h, v in bars.items() if h in set(tablo["Hisse"])}
    if not tablo.empty:
        tablo = tablo.sort_values("Puan", ascending=False)
        en_iyi = set(tablo.head(PANEL_SATIR)["Hisse"])
        bars = {h: v for h, v in bars.items() if h in en_iyi}
    SON_TARAMA, SON_BARS = tablo, bars
    return SON_TARAMA


def sinyal_bul(tablo):
    return tablo[tablo["Etiket"] == "AL"].sort_values("Puan", ascending=False)


# ---------------------------------------------------------------- doğruluk testi
def ema_sinyalleri(c, e9, e21, e50):
    """Analiz ekranındaki kural (JS ile birebir aynı): EMA9 EMA21'i yukarı keserse ve
    fiyat EMA50 üstündeyse AL; aşağı keserse SAT."""
    yukari = (e9.shift(1) <= e21.shift(1)) & (e9 > e21) & (c > e50)
    asagi = (e9.shift(1) >= e21.shift(1)) & (e9 < e21)
    return yukari, asagi


def dogruluk_testi(veri, simdi):
    """Son TEST_GUN günün tam piyasa (SIP) verisiyle iki kuralın 30 dk isabetini ölçer."""
    istek = StockBarsRequest(symbol_or_symbols=HISSELER, timeframe=TimeFrame(5, TimeFrameUnit.Minute),
                             start=simdi - timedelta(days=TEST_GUN), end=simdi - timedelta(minutes=20),
                             feed=DataFeed.SIP)
    bars = veri.get_stock_bars(istek).df
    ema_top, radar_top, hisse_sonuc = [], [], {}
    for h in bars.index.get_level_values(0).unique():
        d = normal_seans(bars.xs(h, level=0))
        if len(d) < 500:
            continue
        c = d["close"]
        ileri = d.groupby("tarih")["close"].shift(-KONTROL_MUM)
        getiri = (ileri / c - 1) * 100
        al, sat = ema_sinyalleri(c, ema(c, 9), ema(c, 21), ema(c, 50))
        # kz: sinyal yönünde kazanç (AL'da yükseliş, SAT'ta düşüş pozitif sayılır)
        sonuc = pd.concat([getiri[al], -getiri[sat]]).dropna().rename("kz").to_frame()
        sonuc["dogru"] = sonuc["kz"] > 0
        ema_top.append(sonuc)
        hisse_sonuc[h] = {"adet": int(len(sonuc)), "isabet": round(100 * sonuc["dogru"].mean(), 1) if len(sonuc) else None}
        # radar kuralı
        d["ort_hacim"] = d.groupby("saat")["volume"].transform(lambda s: s.shift(1).rolling(5, min_periods=3).mean())
        dg = (c / d.groupby("tarih")["close"].shift(3) - 1) * 100
        rs = (d["volume"] / d["ort_hacim"] >= HACIM_ESIGI) & (dg >= FIYAT_ESIGI) & (d["saat"] >= "09:45")
        radar_top.append(getiri[rs].dropna())

    e = pd.concat(ema_top) if ema_top else pd.DataFrame(columns=["kz", "dogru"])
    r = pd.concat(radar_top) if radar_top else pd.Series(dtype=float)
    return {
        "tarih": simdi.strftime("%Y-%m-%d"), "gun": TEST_GUN,
        "ema": {"adet": int(len(e)), "isabet": round(100 * e["dogru"].mean(), 1) if len(e) else None,
                "ort": round(float(e["kz"].mean()), 3) if len(e) else None},
        "radar": {"adet": int(len(r)), "isabet": round(100 * (r > 0).mean(), 1) if len(r) else None,
                  "ort": round(float(r.mean()), 3) if len(r) else None},
        "hisse": hisse_sonuc,
    }


# ---------------------------------------------------------------- emir takibi
def dolan_emirler(trading, baslangic):
    emirler = trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.CLOSED, after=baslangic, limit=500))
    dolan = [o for o in emirler if o.filled_at is not None and float(o.filled_qty or 0) > 0]
    return sorted(dolan, key=lambda o: o.filled_at)


def zirve(veri, sembol, bas, son, feed=DataFeed.IEX):
    """bas-son arasında hissenin gördüğü en yüksek fiyat (1 dakikalık mumlar)."""
    bas, son = pd.Timestamp(bas), pd.Timestamp(son)
    if son <= bas:
        return None
    df = veri.get_stock_bars(StockBarsRequest(symbol_or_symbols=sembol, timeframe=TimeFrame.Minute,
                                              start=bas.to_pydatetime(), end=son.to_pydatetime(), feed=feed)).df
    if df is None or df.empty:
        return None
    return float(df["high"].max())


def islem_ciftleri(emirler):
    """Günün emirlerinden hisse başına giriş/çıkış özeti."""
    c = {}
    for o in emirler:
        d = c.setdefault(o.symbol, {"al_adet": 0.0, "al_tutar": 0.0, "sat_adet": 0.0, "sat_tutar": 0.0, "al_zaman": None})
        q, p = float(o.filled_qty), float(o.filled_avg_price)
        if o.side == OrderSide.BUY:
            d["al_adet"] += q; d["al_tutar"] += q * p
            d["al_zaman"] = d["al_zaman"] or o.filled_at
        else:
            d["sat_adet"] += q; d["sat_tutar"] += q * p
    for d in c.values():
        d["giris"] = d["al_tutar"] / d["al_adet"] if d["al_adet"] else None
        d["cikis"] = d["sat_tutar"] / d["sat_adet"] if d["sat_adet"] else None
    return c


def yuzde(a, b):
    return f"%{(a / b - 1) * 100:+.2f}".replace(".", ",")


def satislari_bildir(trading, veri, durum, simdi):
    son = durum.get("son_kontrol")
    baslangic = pd.Timestamp(son).to_pydatetime() if son else simdi - timedelta(minutes=15)
    alislar = {}
    for o in dolan_emirler(trading, pd.Timestamp(simdi).normalize().to_pydatetime()):
        if o.side == OrderSide.BUY:
            alislar[o.symbol] = (float(o.filled_avg_price), o.filled_at)
            continue
        if o.filled_at <= baslangic:
            continue
        fiyat = float(o.filled_avg_price)
        giris, al_zaman = alislar.get(o.symbol, (None, None))
        kz = f" ({yuzde(fiyat, giris)})" if giris else ""
        tepe = None
        mesaj = f"{'💰' if giris and fiyat > giris else '🔻'} SATILDI: {o.symbol} {o.filled_qty} adet @ {fiyat:.2f} ${kz}"
        if giris:
            mesaj += f"\nGiriş: {giris:.2f} $"
            try:
                tepe = zirve(veri, o.symbol, al_zaman, simdi)
                if tepe:
                    mesaj += f"\n📈 Alımdan bu yana en yüksek: {tepe:.2f} $ ({yuzde(tepe, giris)})"
            except Exception as e:
                kaydet(f"   zirve okunamadı: {e}")
        kaydet(mesaj)
        if ALSAT_BILDIRIMI:
            bildir(mesaj)
        try:
            k = durum.get("pozlar", {}).get(o.symbol, {})
            b = durum.get("giris_bilgi", {}).get(o.symbol, {})
            g = giris or k.get("giris")
            tepe_k = max(k.get("tepe", 0) or 0, tepe or 0)
            ISLEM_KAYDI.append({
                "tarih": pd.Timestamp(o.filled_at).tz_convert(NY).strftime("%Y-%m-%d"),
                "hisse": o.symbol, "adet": float(o.filled_qty),
                "islem_id": o.symbol + "-" + (pd.Timestamp(al_zaman).tz_convert(NY).strftime("%Y%m%d%H%M%S") if al_zaman else "?"),
                "giris_zaman": pd.Timestamp(al_zaman).tz_convert(NY).strftime("%H:%M:%S") if al_zaman else "",
                "giris": g, "cikis_zaman": pd.Timestamp(o.filled_at).tz_convert(NY).strftime("%H:%M:%S"), "cikis": fiyat,
                "sonuc_yuzde": round((fiyat / g - 1) * 100, 3) if g else None,
                "sonuc_usd": round((fiyat - g) * float(o.filled_qty), 2) if g else None,
                "en_yuksek_yuzde": round((tepe_k / g - 1) * 100, 3) if g and tepe_k else None,
                "en_dusuk_yuzde": round((k["dip"] / g - 1) * 100, 3) if g and k.get("dip") else None,
                "son_stop": k.get("stop"), "ilk_stop": k.get("stop0"), "maliyet_kilidi": bool(k.get("kilit")),
                "emir_turu": emir_tur(o), "cikis_sebebi": cikis_sebebi(o, k, fiyat),
                "sinyal_fiyat": b.get("fiyat"), "puan": b.get("puan"), "hacimx": b.get("hacimx"),
                "degisim_15dk": b.get("15dk"), "gun_yuzde": b.get("gun"), "gerekce": b.get("gerekce"),
                "kayma_yuzde": round((g / b["fiyat"] - 1) * 100, 3) if g and b.get("fiyat") else None,
            })
            if g:                               # panel: kapanan işlemlerin $ sonuçları (kâr eğrisi, risk konisi, KPI)
                kl = durum.setdefault("kl", [])
                kl.append(round((fiyat - g) * float(o.filled_qty), 2))
                durum["kl"] = kl[-300:]
        except Exception as e:
            kaydet(f"   işlem kaydı hatası: {e}")
    durum["son_kontrol"] = pd.Timestamp(simdi).isoformat()


def cikis_sebebi(o, k, fiyat):
    t = emir_tur(o)
    if t == "market":
        return "KAPANIS/PIYASA"
    if t == "limit":
        return "BASABAS (limit)"
    if t == "stop_limit":
        return "IZ STOP (kilitli)"
    if t == "stop":
        return "ZARAR DURDUR" if k.get("giris") and fiyat < k["giris"] else "IZ STOP"
    return t


def gun_sonu_ozeti(trading, veri, hesap, durum, simdi):
    bugun = simdi.strftime("%Y-%m-%d")
    if durum.get("son_ozet") == bugun or simdi.hour < 16:
        return
    if not trading.get_calendar(GetCalendarRequest(start=simdi.date(), end=simdi.date())):
        return
    deger, dunku = float(hesap.equity), float(hesap.last_equity)
    emirler = dolan_emirler(trading, pd.Timestamp(simdi).normalize().to_pydatetime())
    hisse_kz = {}
    for o in emirler:
        tutar = float(o.filled_qty) * float(o.filled_avg_price)
        hisse_kz[o.symbol] = hisse_kz.get(o.symbol, 0) + (tutar if o.side == OrderSide.SELL else -tutar)
    alim = sum(o.side == OrderSide.BUY for o in emirler)
    satirlar = [f"📊 GÜN SONU ÖZETİ {bugun}",
                f"Hesap: {deger:,.2f} $  ({deger - dunku:+,.2f} $, %{(deger / dunku - 1) * 100:+.2f})",
                f"Alım: {alim}  Satım: {len(emirler) - alim}"]
    satirlar += [f"  {h}: {kz:+,.2f} $" for h, kz in sorted(hisse_kz.items(), key=lambda x: -x[1])]
    if not emirler:
        satirlar.append("Bugün işlem yapılmadı.")
    # alımdan kapanışa kadar görülen en yüksek fiyat
    kapanis = pd.Timestamp(simdi).normalize() + pd.Timedelta(hours=16)
    bugunku = []
    for h, d in islem_ciftleri(emirler).items():
        if not d["giris"] or not d["cikis"]:
            continue
        try:
            tepe = zirve(veri, h, d["al_zaman"], min(kapanis, pd.Timestamp(simdi) - pd.Timedelta(minutes=16)),
                         feed=DataFeed.SIP)
        except Exception as e:
            kaydet(f"   {h} zirve okunamadı: {e}")
            tepe = None
        kayit = {"tarih": bugun, "hisse": h, "giris": round(d["giris"], 2), "cikis": round(d["cikis"], 2),
                 "sonuc": round((d["cikis"] / d["giris"] - 1) * 100, 2),
                 "max": round((tepe / d["giris"] - 1) * 100, 2) if tepe else None}
        bugunku.append(kayit)
        satirlar.append(f"  📈 {h}: giriş {d['giris']:.2f} → çıkış {d['cikis']:.2f} ({yuzde(d['cikis'], d['giris'])})"
                        + (f", kapanışa kadar en yüksek {tepe:.2f} ({yuzde(tepe, d['giris'])})" if tepe else ""))
    if bugunku:
        durum["mfe"] = (durum.get("mfe", []) + bugunku)[-300:]
        tum = durum["mfe"]
        ort = lambda xs: sum(xs) / len(xs) if xs else 0
        maxlar = [x["max"] for x in tum if x["max"] is not None]
        y = lambda v: f"%{v:+.2f}".replace(".", ",")
        satirlar.append(f"📐 Bugün: ort. sonuç {y(ort([x['sonuc'] for x in bugunku]))}, "
                        f"ort. en yüksek {y(ort([x['max'] for x in bugunku if x['max'] is not None]))}")
        satirlar.append(f"📐 Tüm zamanlar ({len(tum)} işlem): ort. sonuç {y(ort([x['sonuc'] for x in tum]))}, "
                        f"ort. en yüksek {y(ort(maxlar))}")
    mesaj = "\n".join(satirlar)
    kaydet(mesaj)
    bildir(mesaj)
    GUN_OZETI[bugun] = {"tarih": bugun, "hesap": deger, "dunku": dunku, "gunluk_kz": round(deger - dunku, 2),
                        "gunluk_yuzde": round((deger / dunku - 1) * 100, 3) if dunku else None,
                        "alim": alim, "satim": len(emirler) - alim, "hisse_kz": hisse_kz, "islemler": bugunku,
                        "ayarlar": {"takip_mesafe": TAKIP_MESAFE, "kar_koru": KAR_KORU_ORAN, "hacim_esigi": HACIM_ESIGI,
                                    "fiyat_esigi": FIYAT_ESIGI, "fiyat_araligi": [MIN_FIYAT, MAKS_FIYAT],
                                    "maks_pozisyon": MAKS_POZISYON, "pozisyon_orani": POZISYON_ORANI, "maks_islem_usd": MAKS_ISLEM_USD}}
    durum["son_ozet"] = bugun


# ---------------------------------------------------------------- takip eden stop
def tavan(x):
    return math.ceil(x * (1e4 if x < 1 else 100) - 1e-9) / (1e4 if x < 1 else 100)


def taban(x):
    """Satış stopu için aşağı yuvarla: yukarı yuvarlanan stop fiyatın üstüne çıkıp hemen tetiklenmesin."""
    return math.floor(x * (1e4 if x < 1 else 100) + 1e-9) / (1e4 if x < 1 else 100)


def satis_emirleri(trading, sembol):
    return [o for o in trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, symbols=[sembol]))
            if o.side == OrderSide.SELL]


def emir_tur(o):
    return str(getattr(o.type, "value", o.type))


_PIYASA_SATIS = {}
_STOP_HATA = {}                # hisse -> ilk stop hatası zamanı             # hisse -> son piyasa satış emri zamanı (dolum bitene kadar tekrar satma)


def emir_gonder(trading, istek):
    for _ in range(5):                      # iptal edilen emrin adetleri serbest kalana kadar bekle
        try:
            return trading.submit_order(istek)
        except Exception as e:
            hata = e
            if "cannot be sold short" in str(e):
                return None                 # pozisyon zaten satılmış (satış emri dolmuş): açığa satış yapılmaz
            if "42210000" in str(e) or "less than current price" in str(e):
                break                       # fiyat kuralı reddi: tekrar denemek boşuna
            m = re.search(r'"available"\s*:\s*"?([0-9.]+)', str(e))
            if "insufficient qty" in str(e) and m and getattr(istek, "qty", None):
                mevcut = int(float(m.group(1)))   # kısmi dolum: pozisyon adedi değişmiş, kalan adetle tekrar dene
                tutulan = re.search(r'"held_for_orders"\s*:\s*"?([0-9.]+)', str(e))
                if mevcut <= 0:
                    if tutulan and float(tutulan.group(1)) > 0:
                        time.sleep(1.5)           # iptal edilen emrin adetleri henüz serbest kalmadı
                        continue
                    return None                   # pozisyon zaten kapanmış
                istek.qty = mevcut
                continue
            time.sleep(1.5)
    raise hata


def stop_yonet(trading, veri, durum, simdi):
    """Açık her pozisyon için takip eden stopu hesaplar ve Alpaca'daki satış emrini günceller.
    Emir Alpaca sunucusunda durduğu için stop, bot çalışmadığı anlarda da canlı olarak korur."""
    kayitlar = durum.setdefault("pozlar", {})
    pozisyonlar = {p.symbol: p for p in trading.get_all_positions()}
    for h in list(kayitlar):
        if h not in pozisyonlar:
            kayitlar.pop(h)
    for h, p in pozisyonlar.items():
        try:
            _stop_tek(trading, veri, kayitlar, h, p, simdi)
        except Exception as e:
            kaydet(f"⚠️ {h} stop hatası: {e}")
            ilk = _STOP_HATA.setdefault(h, time.time())
            if time.time() - ilk > 120:            # geçici hatalar için mesaj yok; 2 dk sürerse haber ver
                bildir(f"⚠️ {h} stop emri 2 dakikadır güncellenemiyor: {str(e)[:200]}")
        else:
            _STOP_HATA.pop(h, None)


def _stop_tek(trading, veri, kayitlar, h, p, simdi):
    if time.time() - _PIYASA_SATIS.get(h, 0) < 30:
        return                              # az önce piyasadan satış emri verildi: dolumu bekle
    if True:
        adet, giris, anlik = int(float(p.qty)), float(p.avg_entry_price), float(p.current_price)
        if adet <= 0:
            return
        k = kayitlar.get(h)
        if not k or abs(k["giris"] - giris) > 1e-9:
            z = zararsiz_fiyat(giris)
            st = takip_stop_fiyati(giris, giris, z, TAKIP_MESAFE)
            k = kayitlar[h] = {"giris": giris, "zararsiz": z, "tepe": giris, "stop": st, "stop0": st,
                               "zaman": pd.Timestamp(simdi).isoformat(), "kilit": False}
        # tepe: girişten bu yana görülen en yüksek fiyat (1 dk mumlar) ve anlık fiyat
        try:
            tepe = zirve(veri, h, k["zaman"], simdi)
        except Exception:
            tepe = None
        k["tepe"] = max(k["tepe"], anlik, tepe or 0)
        k["dip"] = min(k.get("dip", giris), anlik)
        k["stop"] = max(k["stop"], takip_stop_fiyati(k["tepe"], giris, k["zararsiz"], TAKIP_MESAFE))  # asla aşağı inmez
        kilitli = k["stop"] >= k["zararsiz"] * (1 - 1e-9)
        if kilitli and not k["kilit"]:
            k["kilit"] = True
            kz = (k["stop"] / giris - 1) * 100
            kaydet(f"🔒 {h}: stop kâra geçti ({yuvarla(k['stop'])}, girişe göre %{kz:+.2f})")
            if ALSAT_BILDIRIMI:
                bildir(f"🔒 {h} +%{(k['tepe'] / giris - 1) * 100:.2f}: stop kâra geçti ({yuvarla(k['stop'])}, girişe göre %{kz:+.2f}).\n"
                   f"Artık zararla kapanmaz · fiyat yükseldikçe stop %{TAKIP_MESAFE:g} geriden takip ediyor.")

        emirler = satis_emirleri(trading, h)
        for o in emirler:               # Alpaca'daki stop asla aşağı çekilmez (eski durum kaydına karşı koruma)
            if emir_tur(o) in ("stop", "stop_limit") and o.stop_price:
                k["stop"] = max(k["stop"], float(o.stop_price) if emir_tur(o) == "stop" or float(o.stop_price) > k["zararsiz"] * 1.0001
                                else k["stop"])
        kilitli = k["stop"] >= k["zararsiz"] * (1 - 1e-9)
        def hepsini_iptal():
            for o in emirler:
                try:
                    trading.cancel_order_by_id(o.id)
                except Exception:
                    pass

        def stop_alti(anlik):
            """Fiyat zaten stopun altında: kilitliyse maliyete limit (son çare piyasa), değilse piyasadan sat."""
            if kilitli and anlik < k["zararsiz"]:
                if anlik <= k["stop0"]:            # ani çöküş: son çare piyasadan sat
                    hepsini_iptal()
                    emir_gonder(trading, MarketOrderRequest(symbol=h, qty=adet, side=OrderSide.SELL, time_in_force=TimeInForce.DAY))
                    _PIYASA_SATIS[h] = time.time()
                    kaydet(f"🛑 {h}: son çare stop ({yuvarla(k['stop0'])}) — piyasadan satıldı.")
                    return
                limit = tavan(k["zararsiz"])
                if not any(emir_tur(o) == "limit" and abs(float(o.limit_price) - limit) < 1e-6 for o in emirler):
                    hepsini_iptal()
                    emir_gonder(trading, LimitOrderRequest(symbol=h, qty=adet, side=OrderSide.SELL,
                                                           time_in_force=TimeInForce.DAY, limit_price=limit))
                    kaydet(f"⏳ {h}: maliyetin altına düştü ({yuvarla(anlik)}), maliyet fiyatına ({limit}) limit satış bekliyor")
                    if ALSAT_BILDIRIMI:
                      bildir(f"⏳ {h} maliyetin altına hızlı düştü ({yuvarla(anlik)}). Zararla satılmadı: maliyet fiyatına "
                           f"({limit}) limit satış bekliyor. Ani çöküşe karşı son çare stop: {yuvarla(k['stop0'])}.")
                return
            hepsini_iptal()
            emir_gonder(trading, MarketOrderRequest(symbol=h, qty=adet, side=OrderSide.SELL, time_in_force=TimeInForce.DAY))
            _PIYASA_SATIS[h] = time.time()
            kaydet(f"🔻 {h}: fiyat stopun altında ({yuvarla(anlik)} ≤ {yuvarla(k['stop'])}) — piyasadan satıldı.")

        if anlik <= k["stop"]:
            return stop_alti(anlik)
        try:
            _stop_emri(trading, h, adet, giris, k, kilitli, emirler, hepsini_iptal)
        except Exception as e:
            # Alpaca'nın gördüğü güncel fiyat (tüm piyasa) botun gördüğünden düşük olabilir:
            # "stop price must be less than current price" → fiyat zaten stopun altında, hemen işlem yap
            mp = _piyasa_fiyati_hatadan(e)
            sp = re.search(r'"stop_price"\s*:\s*"?([0-9.]+)', str(e))
            esik = max(k["stop"], float(sp.group(1))) if (sp and kilitli) else k["stop"]
            if mp is not None and mp <= esik * 1.0001:
                kaydet(f"   {h}: Alpaca fiyatı {mp} stopun ({yuvarla(k['stop'])}) altında — stop yerine hemen işlem yapılıyor.")
                k["dip"] = min(k.get("dip", giris), mp)
                return stop_alti(mp)
            raise


def _piyasa_fiyati_hatadan(e):
    m = re.search(r'"market_price"\s*:\s*"?([0-9.]+)', str(e))
    return float(m.group(1)) if m else None


def _stop_emri(trading, h, adet, giris, k, kilitli, emirler, hepsini_iptal):
    if True:
        # Normal durum: Alpaca'da stop emri dursun
        stop = taban(k["stop"])
        if kilitli:     # tetiklenince en az maliyet fiyatından satar (zararla kapanmaz)
            limit = tavan(k["zararsiz"])
            stop = max(stop, limit)
            uygun = [o for o in emirler if emir_tur(o) == "stop_limit"]
            if len(emirler) == 1 and uygun and abs(float(uygun[0].stop_price) - stop) < 1e-6 \
                    and abs(float(uygun[0].limit_price) - limit) < 1e-6 and abs(float(uygun[0].qty) - adet) < 1e-9:
                return
            if len(emirler) == 1 and uygun and abs(float(uygun[0].qty) - adet) < 1e-9:
                trading.replace_order_by_id(uygun[0].id, ReplaceOrderRequest(stop_price=stop, limit_price=limit))
            else:
                hepsini_iptal()
                emir_gonder(trading, StopLimitOrderRequest(symbol=h, qty=adet, side=OrderSide.SELL,
                                                           time_in_force=TimeInForce.DAY, stop_price=stop, limit_price=limit))
        else:
            uygun = [o for o in emirler if emir_tur(o) == "stop"]
            if len(emirler) == 1 and uygun and abs(float(uygun[0].stop_price) - stop) < 1e-6 and abs(float(uygun[0].qty) - adet) < 1e-9:
                return
            if len(emirler) == 1 and uygun and abs(float(uygun[0].qty) - adet) < 1e-9:
                trading.replace_order_by_id(uygun[0].id, ReplaceOrderRequest(stop_price=stop))
            else:
                hepsini_iptal()
                emir_gonder(trading, StopOrderRequest(symbol=h, qty=adet, side=OrderSide.SELL,
                                                      time_in_force=TimeInForce.DAY, stop_price=stop))
        kaydet(f"🎯 {h}: tepe {yuvarla(k['tepe'])} · stop {stop} (girişe göre %{(stop / giris - 1) * 100:+.2f})")


# ---------------------------------------------------------------- panel
def mfe_ozet(durum):
    tum = durum.get("mfe", [])
    if not tum:
        return {"Ort. sonuç": "henüz yok", "Ort. en yüksek": "henüz yok"}
    maxlar = [x["max"] for x in tum if x["max"] is not None]
    f = lambda v: f"%{v:+.2f}".replace(".", ",")
    return {"Ort. sonuç": f"{f(sum(x['sonuc'] for x in tum) / len(tum))} ({len(tum)} işlem)",
            "Ort. en yüksek": f(sum(maxlar) / len(maxlar)) if maxlar else "-"}


def finnhub_panel():
    a = finnhub_anahtar()
    if not a:
        return {"var": False}
    akis = _FH.get("akis")
    return {"var": True, "key": a[:3] + "…" + a[-3:], **(akis.durum() if akis else {"bagli": False, "abone": 0, "islem": 0, "hata": None})}


def panel_yaz(trading, durum):
    simdi = pd.Timestamp.now(tz=NY)
    hesap, saat = trading.get_account(), trading.get_clock()
    deger, dunku = float(hesap.equity), float(hesap.last_equity)
    hesap_no = str(getattr(hesap, "account_number", "") or "")
    if hesap_no and durum.get("hesap_no") != hesap_no:      # yeni hesaba geçildi: istatistikleri sıfırla
        for k in ("baslangic", "gecmis", "mfe", "kl"):
            durum.pop(k, None)
        durum["hesap_no"] = hesap_no
    durum.setdefault("baslangic", round(deger, 2))
    gecmis = durum.get("gecmis", {})
    gecmis[simdi.strftime("%Y-%m-%d")] = round(deger, 2)
    durum["gecmis"] = dict(sorted(gecmis.items())[-90:])

    pozisyonlar = []
    for p in trading.get_all_positions():
        g = float(p.avg_entry_price)
        k = durum.get("pozlar", {}).get(p.symbol, {})
        st = k.get("stop")
        pozisyonlar.append({"hisse": p.symbol, "adet": float(p.qty), "giris": yuvarla(g),
                            "simdi": yuvarla(float(p.current_price)), "kz": round(float(p.unrealized_pl), 2),
                            "kz_yuzde": round(100 * float(p.unrealized_plpc), 2),
                            "hedef": yuvarla(g * (1 + GOSTERIM_HEDEF / 100)), "hedef_yuzde": GOSTERIM_HEDEF,
                            "stop": yuvarla(st) if st else None,
                            "stop_yuzde": round((st / g - 1) * 100, 2) if st else None,
                            "kilit": bool(k.get("kilit")), "zaman": k.get("zaman"),
                            "tepe": yuvarla(k["tepe"]) if k.get("tepe") else None})
    acik_emirler = [{"hisse": o.symbol, "yon": "AL" if o.side == OrderSide.BUY else "SAT",
                     "tur": str(o.type.value if hasattr(o.type, "value") else o.type),
                     "adet": float(o.qty or 0),
                     "fiyat": float(o.limit_price or o.stop_price or 0)}
                    for o in trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, limit=50))]
    islemler = [{"zaman": pd.Timestamp(o.filled_at).tz_convert(NY).strftime("%H:%M"), "hisse": o.symbol,
                 "yon": "AL" if o.side == OrderSide.BUY else "SAT", "adet": float(o.filled_qty),
                 "fiyat": round(float(o.filled_avg_price), 2)}
                for o in dolan_emirler(trading, simdi.normalize().to_pydatetime())]
    tarama = []
    if SON_TARAMA is not None and not SON_TARAMA.empty:
        tarama = SON_TARAMA.sort_values("Puan", ascending=False).head(PANEL_SATIR).replace({np.nan: None}).to_dict("records")
    elif os.path.exists("site/panel.json"):         # bu çalışmada tarama yapılmadıysa son taramayı koru
        try:
            with open("site/panel.json") as f:
                tarama = json.load(f).get("tarama") or []
        except Exception:
            pass

    panel = {
        "guncelleme": simdi.isoformat(), "piyasa_acik": bool(saat.is_open),
        "sonraki_acilis": saat.next_open.isoformat(), "sonraki_kapanis": saat.next_close.isoformat(),
        "hesap": round(deger, 2), "dunku": round(dunku, 2), "baslangic": durum["baslangic"],
        "nakit": round(float(hesap.cash), 2), "alim_gucu": round(float(hesap.buying_power), 2),
        "gunluk_kz": round(deger - dunku, 2),
        "gunluk_yuzde": round((deger / dunku - 1) * 100, 2) if dunku else 0,
        "otomatik": OTOMATIK_ISLEM,
        "bot_kullanici": durum.get("bot_kullanici"),
        "kl": durum.get("kl", [])[-300:],
        "alsat_bildirim": bool(durum.get("alsat_bildirim", ALSAT_BILDIRIMI)),
        "finnhub": finnhub_panel(),
        "hesap_bilgi": {"no": _maske(hesap_no), "durum": str(getattr(hesap.status, "value", hesap.status)),
                        "para": "USD", **hesap_kaynak()},
        "pozisyonlar": pozisyonlar, "acik_emirler": acik_emirler, "islemler": islemler,
        "tarama": tarama, "gecmis": durum["gecmis"], "kayit": KAYIT[-15:],
        "dogruluk": durum.get("dogruluk"),
        "kurallar": {"hacim": HACIM_ESIGI, "yukselis": FIYAT_ESIGI, "kontrol_mum": KONTROL_MUM},
        "risk": {"İşlem başına": f"en fazla {pozisyon_butcesi(deger):,.0f} $", "En fazla hisse": MAKS_POZISYON,
                 "Çıkış": "Takip eden stop (sabit hedef yok)",
                 "Başlangıç stopu": f"Maliyetin %{TAKIP_MESAFE:g} altı".replace(".", ","),
                 "Kâr koruma": f"+%{KAR_KILIT_BASLA:g}'den itibaren kârın %{int(KAR_KORU_ORAN * 100)}'i".replace(".", ","),
                 "Maliyet kilidi": "Maliyeti geçince zararla kapanmaz",
                 "Günlük zarar limiti": "Yok", "Kapanışta": "Hepsini sat",
                 **mfe_ozet(durum)},
    }
    os.makedirs("site", exist_ok=True)
    with open("site/panel.json", "w") as f:
        json.dump(panel, f, ensure_ascii=False)
    if SON_BARS:
        with open("site/analiz.json", "w") as f:
            json.dump({"guncelleme": simdi.isoformat(), "hisseler": SON_BARS}, f, separators=(",", ":"))


# ---------------------------------------------------------------- ana akış
def _calistir(test_modu, durum, tam=True):
    trading, veri = istemciler()
    saat, hesap = trading.get_clock(), trading.get_account()
    deger, dunku = float(hesap.equity), float(hesap.last_equity)
    gun_ici_islem = int(hesap.daytrade_count or 0)
    gunluk = (deger / dunku - 1) * 100 if dunku else 0.0
    simdi = pd.Timestamp.now(tz=NY).to_pydatetime()
    # 1 tam adet alınabilecek en yüksek fiyat (100 $ hesapta ~50 $)
    # Tarama bakiyeye göre yapılır: 1 tam adet alınabilecek en yüksek fiyatın üstündeki hisseler taranmaz.
    # Bir pozisyona en fazla bakiyenin POZISYON_ORANI kadarı ayrılır, eldeki nakit de aşılamaz.
    maks_fiyat = min(pozisyon_butcesi(deger), float(hesap.cash) * 0.98)
    if maks_fiyat < MIN_FIYAT:                  # nakit pozisyonlardaysa panel yine pozisyon bütçesine göre dolsun
        maks_fiyat = max(pozisyon_butcesi(deger), MIN_FIYAT)
    maks_fiyat = min(maks_fiyat, MAKS_FIYAT)
    tara_ = lambda: tara(veri, simdi, trading, maks_fiyat)

    if tam:
        kaydet(f"🤖 BOT ÇALIŞTI  {simdi:%Y-%m-%d %H:%M} (New York)  ·  otomatik işlem: {'AÇIK' if OTOMATIK_ISLEM else 'KAPALI'}")
        kaydet(f"💼 Hesap: {deger:,.0f} $   Bugün: %{gunluk:+.2f}   Gün içi işlem: sınırsız")

    if not test_modu:
        try:
            satislari_bildir(trading, veri, durum, simdi)
        except Exception as e:
            kaydet(f"Satış kontrolü hatası: {e}")

    if not saat.is_open:
        if not tam:
            return saat
        kaydet(f"🔒 Piyasa kapalı. Sonraki açılış: {saat.next_open.astimezone(simdi.tzinfo):%Y-%m-%d %H:%M} (NY)")
        if test_modu:
            tablo = tara_()
            kaydet(tablo.sort_values("Puan", ascending=False).to_string(index=False))
            return
        try:
            gun_sonu_ozeti(trading, veri, hesap, durum, simdi)
        except Exception as e:
            kaydet(f"Özet hatası: {e}")
        try:
            tara_()                       # panel kapalıyken de son veriyi göstersin
        except Exception as e:
            kaydet(f"Tarama hatası: {e}")
        if durum.get("dogruluk", {}).get("tarih") != simdi.strftime("%Y-%m-%d") and simdi.hour >= 16:
            try:
                kaydet("🧪 Günlük doğruluk testi başlıyor...")
                durum["dogruluk"] = dogruluk_testi(veri, simdi)
                d = durum["dogruluk"]
                kaydet(f"🧪 EMA sinyali isabeti %{d['ema']['isabet']} ({d['ema']['adet']} sinyal), "
                       f"radar sinyali isabeti %{d['radar']['isabet']} ({d['radar']['adet']} sinyal)")
            except Exception as e:
                kaydet(f"Doğruluk testi hatası: {e}")
        return saat

    kalan_dk = (saat.next_close - saat.timestamp).total_seconds() / 60
    if kalan_dk > HEPSINI_KAPAT_DK:
        try:
            stop_yonet(trading, veri, durum, simdi)
        except Exception as e:
            kaydet(f"Stop yönetimi hatası: {e}")
            bildir(f"⚠️ Stop yönetimi hatası: {str(e)[:200]}")
    pozisyonlar = trading.get_all_positions()
    for p in pozisyonlar:
        kaydet(f"📂 {p.symbol}: {p.qty} adet, giriş {float(p.avg_entry_price):.2f}, "
               f"şimdi {float(p.current_price):.2f}, %{100 * float(p.unrealized_plpc):+.2f}")

    if kalan_dk <= HEPSINI_KAPAT_DK:
        if pozisyonlar:
            trading.close_all_positions(cancel_orders=True)
            kaydet("🔔 Kapanışa az kaldı: tüm pozisyonlar kapatıldı.")
            if ALSAT_BILDIRIMI:
                bildir("🔔 Kapanışa az kaldı: tüm pozisyonlar kapatıldı.")
        if tam:
            tara_()
        return saat
    if not tam:                                 # hafif tur: sadece stop / satış kontrolü
        return saat
    tablo = tara_()
    sinyaller = sinyal_bul(tablo)
    karar = {}                                  # sinyal -> bot ne yaptı (kayıt için)
    try:
        return _sinyal_isle(trading, veri, durum, simdi, hesap, deger, kalan_dk, pozisyonlar, tablo, sinyaller, karar)
    finally:
        an = pd.Timestamp(simdi).strftime("%Y-%m-%d %H:%M:%S")
        for _, x in sinyaller.iterrows():
            SINYAL_KAYDI.append({"zaman": an, "hisse": x["Hisse"], "fiyat": x["Fiyat"], "hacimx": x["HacimX"],
                                 "degisim_15dk": x["15dk%"], "gun_yuzde": x["Gun%"], "puan": x["Puan"],
                                 "gerekce": x["Gerekce"], "karar": karar.get(x["Hisse"], karar.get("*", "değerlendirilmedi"))})


def _sinyal_isle(trading, veri, durum, simdi, hesap, deger, kalan_dk, pozisyonlar, tablo, sinyaller, karar):
    kaydet(f"🔍 Tarama: {len(tablo)} hisse, {len(sinyaller)} AL sinyali, "
           f"{int((tablo['Etiket'] == 'İZLE').sum())} izlemede.")

    if not OTOMATIK_ISLEM:
        for _, s in sinyaller.iterrows():
            anahtar = f"{simdi:%Y-%m-%d}-{s['Hisse']}"
            if anahtar not in durum.get("bildirilen_sinyaller", []):
                bildir(f"📡 SİNYAL (otomatik işlem kapalı): {s['Hisse']} {s['Fiyat']} $\n{s['Gerekce']}")
                durum.setdefault("bildirilen_sinyaller", []).append(anahtar)
        durum["bildirilen_sinyaller"] = durum.get("bildirilen_sinyaller", [])[-50:]
        karar["*"] = "otomatik işlem kapalı"
        return
    if kalan_dk <= YENI_ISLEM_BITIS_DK:
        kaydet(f"⏳ Kapanışa {YENI_ISLEM_BITIS_DK} dk'dan az kaldı, yeni işlem açılmıyor.")
        karar["*"] = "kapanışa yakın"
        return
    if simdi.strftime("%H:%M") < ILK_ISLEM_SAATI:
        kaydet("⏳ Açılışın ilk 15 dakikası, bekleniyor.")
        karar["*"] = "açılışın ilk 15 dk"
        return
    # PDT (5 günde 3 gün içi işlem) kuralı 4 Haziran 2026'da kaldırıldı: gün içi işlem sınırı yok.
    bos = MAKS_POZISYON - len(pozisyonlar)
    karar["*"] = "pozisyon yeri dolu"
    if bos <= 0 or sinyaller.empty:
        return

    nakit = float(hesap.cash)
    eldekiler = {p.symbol for p in pozisyonlar}
    bekleyen = {o.symbol for o in trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN))}
    for _, s in sinyaller.iterrows():
        if bos <= 0:
            break
        if s["Hisse"] in eldekiler or s["Hisse"] in bekleyen:
            karar[s["Hisse"]] = "zaten elde / emri var"
            continue
        if durum.get("alinan_mum", {}).get(s["Hisse"]) == s["Zaman"]:
            # Hata düzeltmesi: 5 dk'lık mum tamamlanmadan tarama 2 dk'da bir yapılıyor; aynı (eski) mumun
            # sinyaliyle stop sonrası tekrar tekrar alım yapılıyordu (30 Kasım: 42 tekrar, -2.718 $).
            karar[s["Hisse"]] = "bu mumun sinyaliyle zaten alındı"
            continue
        fiyat = s["Fiyat"]
        butce = min(pozisyon_butcesi(deger), nakit * 0.98)
        adet = int(butce / fiyat)
        if adet < 1:
            kaydet(f"   {s['Hisse']}: {fiyat} $, bütçe {butce:.2f} $ — 1 tam adet alınamıyor, atlandı.")
            karar[s["Hisse"]] = "bütçe yetmedi"
            continue
        emir = MarketOrderRequest(symbol=s["Hisse"], qty=adet, side=OrderSide.BUY, time_in_force=TimeInForce.DAY)
        try:
            gonderilen = trading.submit_order(emir)
            g = fiyat
            for _ in range(10):             # dolmasını bekle, sonra stop hemen konsun
                o = trading.get_order_by_id(gonderilen.id)
                if o.filled_avg_price and float(o.filled_qty or 0) >= adet:
                    g = float(o.filled_avg_price)
                    break
                time.sleep(2)
            z = zararsiz_fiyat(g)
            st = takip_stop_fiyati(g, g, z, TAKIP_MESAFE)
            msg = (f"✅ ALINDI: {s['Hisse']} {adet} adet ~{yuvarla(g)} $ (≈{adet * g:.2f} $)\n{s['Gerekce']} · 15 dk %{s['15dk%']}\n"
                   f"Hedef (gösterim) {yuvarla(g * (1 + GOSTERIM_HEDEF / 100))} (%+{GOSTERIM_HEDEF:g}) · "
                   f"Stop {yuvarla(st)} (%{(st / g - 1) * 100:+.2f}) · takip eden stop")
            kaydet(msg)
            if ALSAT_BILDIRIMI:
                bildir(msg)
            karar[s["Hisse"]] = f"ALINDI {adet} adet @ {yuvarla(g)}"
            am = durum.setdefault("alinan_mum", {})
            am[s["Hisse"]] = s["Zaman"]
            durum["alinan_mum"] = dict(list(am.items())[-200:])
            gb = durum.setdefault("giris_bilgi", {})
            gb.pop(s["Hisse"], None)
            durum["giris_bilgi"] = gb = dict(list(gb.items())[-100:])
            gb[s["Hisse"]] = {
                "fiyat": fiyat, "puan": int(s["Puan"]), "hacimx": s["HacimX"], "15dk": s["15dk%"],
                "gun": s["Gun%"], "gerekce": s["Gerekce"], "zaman": pd.Timestamp(simdi).isoformat()}
            bos -= 1
            nakit -= adet * g
        except Exception as e:
            kaydet(f"❌ {s['Hisse']} emri reddedildi: {e}")
            karar[s["Hisse"]] = f"emir reddedildi: {str(e)[:120]}"
            bildir(f"❌ {s['Hisse']} emri reddedildi: {str(e)[:200]}")
    if bos < MAKS_POZISYON - len(pozisyonlar):    # yeni alım yapıldı: stop emrini hemen koy
        try:
            stop_yonet(trading, veri, durum, simdi)
        except Exception as e:
            kaydet(f"Stop yönetimi hatası: {e}")
            bildir(f"⚠️ Yeni pozisyona stop konamadı: {str(e)[:200]}")


def yayinla(durum=None):
    """Mini uygulama verisini (ve durumu) 'veri' dalına yazar: uygulama seans boyunca canlı veri görür."""
    ws, depo = os.environ.get("GITHUB_WORKSPACE"), os.environ.get("GITHUB_REPOSITORY")
    if not ws or not depo:
        return
    try:
        baslik = subprocess.run(["git", "-C", ws, "config", "--get", "http.https://github.com/.extraheader"],
                                capture_output=True, text=True).stdout.strip()
        d = "/tmp/veri_dali"
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        for kaynak, hedef in (("site/panel.json", "panel.json"), ("site/analiz.json", "analiz.json"), (DURUM_DOSYASI, "durum.json")):
            if os.path.exists(kaynak):
                shutil.copy(kaynak, os.path.join(d, hedef))
        git = lambda *a: subprocess.run(["git", "-C", d, "-c", "user.name=bot", "-c", "user.email=bot@users.noreply.github.com",
                                         *a], capture_output=True, text=True, timeout=60)
        git("init", "-q", "-b", "veri")
        git("add", "-A")
        git("commit", "-q", "-m", "canlı veri")
        r = subprocess.run(["git", "-C", d, "-c", f"http.https://github.com/.extraheader={baslik}", "push", "-q", "-f",
                            f"https://github.com/{depo}.git", "veri"], capture_output=True, text=True, timeout=60)
        if r.returncode:
            kaydet(f"   veri yayın hatası: {r.stderr.strip()[:150]}")
    except Exception as e:
        kaydet(f"   veri yayın hatası: {e}")


KAYIT_DIZIN = "/tmp/kayit_dali"
KAYIT_SN = 300             # kayıtlar kaç saniyede bir GitHub'a yazılsın
GUN_OZETI = {}


def _git_kimlik():
    ws = os.environ.get("GITHUB_WORKSPACE")
    baslik = subprocess.run(["git", "-C", ws, "config", "--get", "http.https://github.com/.extraheader"],
                            capture_output=True, text=True).stdout.strip()
    return ["-c", f"http.https://github.com/.extraheader={baslik}"]


def _csv_ekle(yol, satirlar):
    if not satirlar:
        return
    df = pd.DataFrame(satirlar)
    yeni = not os.path.exists(yol)
    if not yeni:
        eski = pd.read_csv(yol, nrows=0).columns.tolist()
        ek = [c for c in df.columns if c not in eski]
        if ek:                                  # yeni sütun eklendi: dosyayı genişletilmiş başlıkla yeniden yaz
            pd.concat([pd.read_csv(yol), df], ignore_index=True).reindex(columns=eski + ek).to_csv(yol, index=False)
            return
        df = df.reindex(columns=eski)
    df.to_csv(yol, mode="a", header=yeni, index=False)


def kayit_yayinla():
    """Tüm verileri (işlemler, sinyaller, olaylar, gün özeti) GitHub'daki 'kayit' dalına GEÇMİŞİYLE yazar.
    Claude buradan inceleme yapar."""
    global OLAYLAR, SINYAL_KAYDI, ISLEM_KAYDI, FINNHUB_KAYIT
    ws, depo = os.environ.get("GITHUB_WORKSPACE"), os.environ.get("GITHUB_REPOSITORY")
    if not ws or not depo:
        return
    try:
        url, kim = f"https://github.com/{depo}.git", _git_kimlik()
        git = lambda *a: subprocess.run(["git", "-C", KAYIT_DIZIN, "-c", "user.name=bot",
                                         "-c", "user.email=bot@users.noreply.github.com", *kim, *a],
                                        capture_output=True, text=True, timeout=120)
        if not os.path.isdir(os.path.join(KAYIT_DIZIN, ".git")):
            shutil.rmtree(KAYIT_DIZIN, ignore_errors=True)
            r = subprocess.run(["git", *kim, "clone", "-q", "--depth", "20", "-b", "kayit", url, KAYIT_DIZIN],
                               capture_output=True, text=True, timeout=120)
            if r.returncode:                    # dal yok: ilk kez oluştur
                os.makedirs(KAYIT_DIZIN, exist_ok=True)
                git("init", "-q", "-b", "kayit")
                with open(os.path.join(KAYIT_DIZIN, "README.md"), "w") as f:
                    f.write("# Bot kayıtları\n\nHer seans günü için klasör: islemler.csv (kapanan işlemler), "
                            "sinyaller.csv (her AL sinyali ve botun kararı), olaylar.log (tüm olaylar), ozet.json.\n"
                            "Kök dizinde: tum_islemler.csv (tüm işlemler), hatalar.log (tüm hata/red mesajları).\n")
        olaylar, sinyaller, islemler, fmum = OLAYLAR, SINYAL_KAYDI, ISLEM_KAYDI, FINNHUB_KAYIT
        OLAYLAR, SINYAL_KAYDI, ISLEM_KAYDI, FINNHUB_KAYIT = [], [], [], []
        for gun in {x["zaman"][:10] for x in fmum}:
            os.makedirs(os.path.join(KAYIT_DIZIN, gun), exist_ok=True)
            _csv_ekle(os.path.join(KAYIT_DIZIN, gun, "finnhub_mumlar.csv"), [x for x in fmum if x["zaman"][:10] == gun])
        gun_olay = {}
        for o in olaylar:
            gun_olay.setdefault(o[:10], []).append(o)
        for gun, satirlar in gun_olay.items():
            os.makedirs(os.path.join(KAYIT_DIZIN, gun), exist_ok=True)
            with open(os.path.join(KAYIT_DIZIN, gun, "olaylar.log"), "a") as f:
                f.write("\n".join(satirlar) + "\n")
        hatalar = [o for o in olaylar if any(x in o for x in ("⚠️", "❌", "hata", "Hata", "HATA", "reddedildi"))]
        if hatalar:
            with open(os.path.join(KAYIT_DIZIN, "hatalar.log"), "a") as f:
                f.write("\n".join(hatalar) + "\n")
        for gun in {x["zaman"][:10] for x in sinyaller}:
            os.makedirs(os.path.join(KAYIT_DIZIN, gun), exist_ok=True)
            _csv_ekle(os.path.join(KAYIT_DIZIN, gun, "sinyaller.csv"), [x for x in sinyaller if x["zaman"][:10] == gun])
        for gun in {x["tarih"] for x in islemler}:
            os.makedirs(os.path.join(KAYIT_DIZIN, gun), exist_ok=True)
            _csv_ekle(os.path.join(KAYIT_DIZIN, gun, "islemler.csv"), [x for x in islemler if x["tarih"] == gun])
        _csv_ekle(os.path.join(KAYIT_DIZIN, "tum_islemler.csv"), islemler)
        for gun, oz in list(GUN_OZETI.items()):
            os.makedirs(os.path.join(KAYIT_DIZIN, gun), exist_ok=True)
            with open(os.path.join(KAYIT_DIZIN, gun, "ozet.json"), "w") as f:
                json.dump(oz, f, ensure_ascii=False, indent=1)
        git("add", "-A")
        if git("diff", "--cached", "--quiet").returncode == 0:
            return
        git("commit", "-q", "-m", f"kayıt {pd.Timestamp.now(tz=NY):%Y-%m-%d %H:%M}")
        r = git("push", "-q", url, "HEAD:kayit")
        if r.returncode:
            kaydet(f"   kayıt yayın hatası: {r.stderr.strip()[:150]}")
    except Exception as e:
        kaydet(f"   kayıt yayın hatası: {e}")


def dongu():
    """Seans boyunca sürekli çalışır: her HAFIF_SN saniyede stop/satış kontrolü,
    her TARAMA_SN saniyede tüm piyasa taraması ve alım."""
    durum = durum_oku()
    trading = istemciler()[0]
    bas = time.time()
    son_tarama = son_yayin = -1e9
    son_kayit = time.time()
    kapali_tur = False
    finnhub_akis_esitle()
    while time.time() - bas < DONGU_DK * 60:
        tur = time.time()
        tam = tur - son_tarama >= TARAMA_SN
        try:
            saat = trading.get_clock()
            if not saat.is_open and kapali_tur:
                tam = False                 # kapalıyken kapanış işleri (özet, test) sadece bir kez
            try:
                telegram_dinle(durum)
            except Exception as e:
                kaydet(f"⚠️ Telegram komut hatası: {e}")
            _calistir(False, durum, tam)
            if tam:
                son_tarama = tur
                try:                            # Finnhub: elde olanlar + taramanın en iyileri (en fazla 50)
                    izle = [p.symbol for p in trading.get_all_positions()]
                    if SON_TARAMA is not None and not SON_TARAMA.empty:
                        izle += SON_TARAMA.sort_values("Puan", ascending=False)["Hisse"].tolist()
                    akis = finnhub_akis_esitle(izle if saat.is_open else None)
                    if akis and saat.is_open:
                        fd = akis.durum()
                        kaydet(f"📡 Finnhub: {'bağlı' if fd['bagli'] else 'bağlı değil'}, {fd['abone']} hisse, "
                               f"{fd['islem']} işlem alındı" + (f", hata: {fd['hata']}" if fd["hata"] else ""))
                except Exception as e:
                    kaydet(f"⚠️ Finnhub hatası: {type(e).__name__}: {e}")
                kapali_tur = kapali_tur or not saat.is_open
        except Exception as e:
            kaydet(f"⚠️ Döngü hatası: {type(e).__name__}: {e}")
            bildir(f"⚠️ BOT HATASI: {type(e).__name__}: {str(e)[:300]}")
            saat = None
        del KAYIT[:-60]
        if time.time() - son_yayin >= YAYIN_SN or tam:
            try:
                panel_yaz(istemciler()[0], durum)
            except Exception as e:
                kaydet(f"Panel hatası: {e}")
            durum_yaz(durum)
            yayinla()
            son_yayin = time.time()
        if time.time() - son_kayit >= KAYIT_SN:
            finnhub_topla()
            kayit_yayinla()
            son_kayit = time.time()
        if saat is not None and not saat.is_open:
            bekle = (saat.next_open - saat.timestamp).total_seconds()
            if bekle > 40 * 60:
                break                       # bugün seans bitti / henüz uzak: çalışmayı bitir
            time.sleep(max(5, min(bekle, 60)))
            continue
        time.sleep(max(1, HAFIF_SN - (time.time() - tur)))
    try:
        panel_yaz(istemciler()[0], durum)
    except Exception as e:
        kaydet(f"Panel hatası: {e}")
    durum_yaz(durum)
    yayinla()
    finnhub_topla()
    kayit_yayinla()


def calistir(test_modu=False):
    if DONGU and not test_modu:
        return dongu()
    durum = durum_oku()
    degisti = False
    if not test_modu:
        try:
            degisti = telegram_dinle(durum)
        except Exception as e:
            kaydet(f"⚠️ Telegram komut hatası: {e}")
    if os.environ.get("SADECE_TELEGRAM") == "1":     # sadece komut işleme (seans dışı kısa çalışma)
        if degisti:
            try:
                panel_yaz(istemciler()[0], durum)
            except Exception as e:
                kaydet(f"Panel hatası: {e}")
        durum_yaz(durum)
        yayinla()
        return
    try:
        _calistir(test_modu, durum)
    finally:
        if not test_modu:
            try:
                panel_yaz(istemciler()[0], durum)
            except Exception as e:
                (lambda *a,**k:None)(f"Panel hatası: {e}")
            durum_yaz(durum)
            yayinla()
            kayit_yayinla()


if __name__ == "__main__":
    try:
        calistir()
    except Exception as e:
        bildir(f"⚠️ BOT HATASI: {type(e).__name__}: {str(e)[:300]}")
        raise
