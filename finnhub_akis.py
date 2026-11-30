"""Finnhub ücretsiz anlık veri akışı (websocket, en fazla 50 hisse).

SADECE KAYIT İÇİNDİR: alım/satım kararlarına karışmaz. Gelen her işlemden 1 dakikalık mum üretir;
bot bu mumları 'kayit' dalına finnhub_mumlar.csv olarak yazar. Amaç, ücretsiz IEX verisinin kaçırdığı
hacmi/yükselişi Finnhub'ın görüp görmediğini ölçmektir.
"""
import json
import threading
import time

import pandas as pd

URL = "wss://ws.finnhub.io?token={}"
SINIR = 50                       # ücretsiz planda aynı anda en fazla 50 hisse


class FinnhubAkis:
    def __init__(self, anahtar):
        self.anahtar = anahtar
        self.kilit = threading.Lock()
        self.mumlar = {}         # (hisse, dakika_ms) -> [açılış, yüksek, düşük, kapanış, hacim, işlem sayısı]
        self.istenen, self.abone = set(), set()
        self.ws = None
        self.bagli = False
        self.durdu = False
        self.hata = None
        self.islem_say = 0
        self.son_islem = None
        threading.Thread(target=self._calis, daemon=True).start()

    # ------------------------------------------------ bağlantı
    def _calis(self):
        import websocket
        while not self.durdu:
            try:
                self.ws = websocket.WebSocketApp(URL.format(self.anahtar), on_open=self._acildi,
                                                 on_message=self._mesaj, on_error=self._hata,
                                                 on_close=self._kapandi)
                self.ws.run_forever(ping_interval=30, ping_timeout=10)
            except Exception as e:
                self.hata = f"{type(e).__name__}: {str(e)[:120]}"
            self.bagli = False
            if not self.durdu:
                time.sleep(15)

    def _acildi(self, ws):
        self.bagli, self.hata = True, None
        self.abone = set()
        self._esitle()

    def _hata(self, ws, e):
        self.hata = f"{type(e).__name__}: {str(e)[:120]}"

    def _kapandi(self, ws, *a):
        self.bagli = False

    def durdur(self):
        self.durdu = True
        try:
            self.ws and self.ws.close()
        except Exception:
            pass

    # ------------------------------------------------ veri
    def _mesaj(self, ws, ham):
        try:
            m = json.loads(ham)
        except Exception:
            return
        if m.get("type") == "error":
            self.hata = str(m.get("msg"))[:150]
            return
        if m.get("type") != "trade":
            return
        with self.kilit:
            for x in m.get("data") or []:
                s, p, t, v = x.get("s"), x.get("p"), x.get("t"), x.get("v") or 0
                if not s or p is None or t is None:
                    continue
                self.islem_say += 1
                self.son_islem = t
                dk = int(t) // 60000 * 60000
                k = self.mumlar.get((s, dk))
                if k is None:
                    self.mumlar[(s, dk)] = [p, p, p, p, v, 1]
                else:
                    k[1] = max(k[1], p)
                    k[2] = min(k[2], p)
                    k[3] = p
                    k[4] += v
                    k[5] += 1

    def abone_ol(self, hisseler):
        self.istenen = set(list(dict.fromkeys(hisseler))[:SINIR])
        self._esitle()

    def _esitle(self):
        ws = self.ws
        if not self.bagli or ws is None:
            return
        try:
            for s in self.abone - self.istenen:
                ws.send(json.dumps({"type": "unsubscribe", "symbol": s}))
            for s in self.istenen - self.abone:
                ws.send(json.dumps({"type": "subscribe", "symbol": s}))
            self.abone = set(self.istenen)
        except Exception as e:
            self.hata = f"{type(e).__name__}: {str(e)[:120]}"

    def biten_mumlar(self):
        """Tamamlanmış (en az 1 dk önce kapanmış) mumları verir ve bellekten siler."""
        sinir = int(time.time() * 1000) // 60000 * 60000 - 60000
        with self.kilit:
            hazir = sorted(((k, v) for k, v in self.mumlar.items() if k[1] < sinir), key=lambda z: (z[0][1], z[0][0]))
            for k, _ in hazir:
                del self.mumlar[k]
        return [{"zaman": pd.Timestamp(dk, unit="ms", tz="UTC").tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M"),
                 "hisse": s, "acilis": o, "yuksek": y, "dusuk": d, "kapanis": c, "hacim": v, "islem": n}
                for (s, dk), (o, y, d, c, v, n) in hazir]

    def durum(self):
        return {"bagli": self.bagli, "abone": len(self.abone), "islem": self.islem_say, "hata": self.hata}


def anahtar_dogrula(anahtar, requests):
    """Anahtarı Finnhub'ın fiyat servisiyle dener. (tamam, açıklama)"""
    try:
        r = requests.get("https://finnhub.io/api/v1/quote", params={"symbol": "AAPL", "token": anahtar}, timeout=15)
    except Exception as e:
        return False, f"Finnhub'a ulaşılamadı ({type(e).__name__})"
    if r.status_code == 401 or r.status_code == 403:
        return False, "Finnhub bu anahtarı kabul etmedi"
    if r.status_code != 200:
        return False, f"Finnhub yanıtı {r.status_code}"
    try:
        ok = "c" in r.json()
    except Exception:
        ok = False
    return (True, "") if ok else (False, "Finnhub beklenmeyen yanıt verdi")
