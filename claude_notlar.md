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

## 2026-12-01 — Stop mesafesi %1,5 → %3 (kullanıcı isteği, "kademeli")
- test.yml 5 gün (19–25 Kasım, 5 dk mum, 50 $ işlem): %1,5 → 933 işlem, %69 kazanan, ort. -%0,12, toplam -49,8 $;
  %3 → 716 işlem, %82 kazanan, ort. -%0,08, toplam -25,7 $, en kötü -%5,19.
- 30 Kasım gerçek işlem analizinde %5 stop ~3.900 $ daha kötüydü; %3 orta yol.
- Kural 4: sonraki 20 kapanmış işlemde (islem_id'ye göre) önce/sonra karşılaştır; kötüleşirse %1,5'e dön.
  Not: aynı gün "aynı mumla tekrar alım" düzeltmesi de devrede, karşılaştırmada ayrıştır.

## 2026-12-01 13:55 NY — Ara karşılaştırma (stop %3 + aynı-mum düzeltmesi, gün ortası)
- 30 Kas aynı saate kadar: 161 işlem, %29 kazanan, -13.692 $, en kötü -1.838 $.
- 1 Ara: 199 işlem, %43 kazanan, -3.365 $, en kötü -321 $. ZARAR DURDUR 31→15 adet (-8.517 → -4.067 $).
  Aynı-mum engeli 91 tekrar alımı durdurdu. (Farklı gün/piyasa; kural 4 için 20+ işlem tamam, gün sonu tekrar bak.)
- Finnhub ücretsiz (analiz_finnhub.py): SIP hacminin %0,5'i (IEX %5,1); %2+ yükseliş dakikalarının %27'sini görüyor (IEX %77).
  SONUÇ: Finnhub ücretsiz plan IEX'ten kötü, sinyal kaynağı olamaz. Tek gerçek çözüm SIP (ücretli).
