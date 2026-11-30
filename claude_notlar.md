# Bakım notları ve değişiklik günlüğü

## 2026-12-01 (commit 64b1256)
- HATA DÜZELTME: Aynı 5 dk mumunun sinyaliyle tekrar alım engellendi (`durum.alinan_mum`).
  Tarama 2 dk'da bir, mum 5 dk'da bir tamamlandığı için stop sonrası aynı eski sinyalle tekrar giriliyordu.
  30 Kasım: 208 işlemden 42'si aynı-mum tekrarı, toplam -2.718 $ (ilk girişler -14.186 $).
- KAYIT: Parçalı satışlar (stop kısmen + kalan) aynı `islem_id` ile yazılır; işlem sayılırken islem_id'ye göre grupla.
  Parçalı satışın ikinci satırında sinyal bilgisi artık boş kalmaz.
- VERİ TESTİ: Finnhub ücretsiz websocket (50 hisse) — SADECE KAYIT, alım-satıma karışmaz.
  Anahtar panel HESAP → "Anlık veri · Finnhub" (start=f_KEY) veya `/finnhub KEY`; 'finnhub' dalında şifreli.
  Çıktı: `YYYY-MM-DD/finnhub_mumlar.csv` (1 dk mumlar). Karşılaştırma: aynı dakikalar için IEX ve SIP (geçmiş, ücretsiz) mumları.
  Not: bot sadece normal seansta çalıştığı için piyasa öncesi/sonrası henüz kaydedilmiyor.
- Bekleyen (veri yeterli, kullanıcı komutu bekleniyor): sinyal kaynağı IEX → SIP/Finnhub; maliyet kilidinin
  1-3 $ hisselerde cent adımıyla anında çıkışı; stop sonrası aynı hisseye bekleme süresi; ilk 15 dk yasağı.
