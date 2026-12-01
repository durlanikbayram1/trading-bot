# ABD hisse botu — bakım kuralları

Bu depo kullanıcının DEMO (Alpaca paper) ABD hisse botudur. Kullanıcı Türkçe konuşur, sadece telefon kullanır,
kod bilmez. Tüm mesajlar ve commit'ler Türkçe, kısa ve sade.

## Yapı
- `bot.py`: bot. GitHub Actions (`.github/workflows/bot.yml`) hafta içi seans boyunca döngüde çalıştırır
  (DONGU=1: 20 sn'de bir stop/satış kontrolü, 2 dk'da bir tüm piyasa taraması). main'e push = canlıya çıkış.
- `site/index.html`: Telegram Mini App. Canlı veriyi `veri` dalından (panel.json, analiz.json, durum.json) okur.
- `kayit` dalı (geçmişli): her gün için `YYYY-MM-DD/islemler.csv`, `sinyaller.csv`, `olaylar.log`, `ozet.json`;
  kökte `tum_islemler.csv`, `hatalar.log`. Saatler New York saatidir.
- `test_bot.py` + `.github/workflows/test.yml`: geçmiş seans simülasyonu (emir göndermez).
  `gh workflow run test.yml -f gun=5 -f karsilastir=evet` ayar karşılaştırması yapar.
- `claude_notlar.md` (`kayit` dalında): bakım notları ve değişiklik günlüğü.

## Kullanıcının kuralları (değiştirme, gerekirse sadece öner)
- Tüm ABD borsaları (OTC hariç), fiyat 0,50–10 $, sadece işlem bütçesiyle 1 tam adet alınabilen hisseler taranır.
- İşlem büyüklüğü hesabın o anki bakiyesine göre: bakiyenin %10'u (aynı anda en fazla 10 pozisyon). 50 $ sınırı kullanıcı isteğiyle kaldırıldı.
- Günlük zarar limiti yok. Gün içi işlem sınırı yok (PDT kuralı Haziran 2026'da kalktı).
- Çıkış: kripto botundaki takip eden stop. Maliyete göre (kayma dahil); hisse yükseldikçe stop yükselir, asla inmez;
  +%1'den itibaren net kârın en az %70'i korunur; maliyet geçilince stop maliyete kilitlenir (zararla kapanmaz);
  maliyetin altına sıçrarsa maliyet fiyatına limit satış, ani çöküşte ilk stop seviyesinde son çare satış.
  Sabit hedef yok (hedef sadece gösterim). Mesafe şu an %3 (1 Ara 2026: 1,5 → 3, kullanıcı isteği).
- Kapanışa 20 dk kala tüm pozisyonlar satılır. Tamamen demo: gerçek para, yeni API anahtarı, canlı hesap ekleme.
- Gizli bilgileri (token, anahtar) dosyaya yazma.

## Değişiklik kuralları
1. Kod hatası / emir reddi / çökme → hemen düzelt.
2. Strateji/kârlılık değişikliği → SADECE yeterli veri varsa: son değişiklikten bu yana en az 20 kapanmış işlem ve
   en az 10 zararlı işlem, ve zarar nedeni bunların ~%40+'ında tekrar etmeli. Tek veya birkaç işleme göre ASLA.
3. Bir seferde tek anlamlı değişiklik; önce `test.yml` simülasyonuyla eski/yeni karşılaştır, sonucu notlara yaz.
4. Değişiklikten sonra 20 kapanmış işlemde önce/sonra karşılaştır; kötüleştiyse geri al.

## Push öncesi test
- `python3 -m py_compile bot.py test_bot.py`
- `python3 -m pyflakes bot.py` (kullanılmayan değişken dışında uyarı kalmasın)
- Değişen mantık için sahte (mock) nesnelerle çevrimdışı test.
- index.html değiştiyse JS sözdizimini `node` ile kontrol et.
- Push'tan sonra `gh workflow run "Trading Bot"` ile bir çalıştırma yap ve başarılı bittiğini doğrula
  (seans açıkken çalışan döngü varsa yeni çalıştırma sıraya girer; o zaman `gh run list` ile mevcut çalışmanın
  hatasız sürdüğünü kontrol et).
