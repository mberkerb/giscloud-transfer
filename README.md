# GIS Cloud Transfer

GIS Cloud katmanlarını fotoğraf ve videolarıyla indiren, kontrol edilmiş Excel ve numune klasörlerinden ana numune ve izotop katmanlarını yeniden dolduran Python araçları.

Python 3.11 veya üstü gerekir. Windows, macOS ve Linux için göreli dosya yolları kullanılabilir.

## Kurulum

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
Copy-Item config.example.json config.json
```

macOS / Linux üzerinde ortamı `source .venv/bin/activate` ile açın, örnek dosyaları `cp` ile kopyalayın.

`.env` dosyasında kendi anahtarınızı `API_KEY=...` satırına yazın. Alternatif olarak `API_KEY` ortam değişkenini kullanabilirsiniz. Anahtar yalnızca GIS Cloud'a gönderilen `API-Key` HTTP başlığında kullanılır. `.env` ve `config.json` yerel dosyalardır ve Git tarafından dışlanır.

`config.json` içindeki örnek kimlikleri kendi değerlerinizle değiştirin.

| Ayar | Kullanımı |
| --- | --- |
| `source_map_id`, `source_layer_id` | İndirilecek kaynak harita ve katman |
| `main_map_id`, `main_layer_id` | Ana numunelerin hedefi |
| `isotope_map_id`, `isotope_layer_id` | İzotopların hedefi |
| `export_dir` | Kaynak JSON, medya manifesti ve indirilen dosyalar |
| `input_dir` | Düzenlenmiş Excel ve `Numuneler` klasörü |
| `work_dir` | Yükleme planı, hedef yedekleri ve devam durumu |
| `workbook_pattern` | Tek bir Excel'i seçen dosya kalıbı |
| `coordinate_epsg` | Excel koordinatlarının EPSG kodu, varsayılan ED50 UTM 35N / 23035 |
| `isotope_source_overrides` | Gerektiğinde izotop kodundan düzeltilmiş birinci dönem koduna eşleştirme |

Yollar program klasörüne göre çözülür. `GISCLOUD_CONFIG` ile başka bir yerel ayar dosyası, `GISCLOUD_ENV_FILE` ile başka bir `.env` yolu seçilebilir. PROJ veritabanı standart kurulumda otomatik bulunur. Gerekirse yerel ayarlara `proj_data_dir` eklenebilir.

## İndirme

```powershell
python export_giscloud_readonly.py --inventory
python export_giscloud_readonly.py --download
```

İndirme aracı yalnızca GET istekleri gönderir. Kaynak katmanın seçilen haritaya ait olduğunu kontrol eder. Tüm sayfaları okuyarak aşağıdaki çıktıları üretir.

```text
data/export/
  features.json
  record_folders.json
  manifest.json
  media/<owner>/<numune_kodu>/<dosyalar>
```

Aynı owner altında yinelenen kodlar `_2`, `_3` ekleriyle ayrı klasörlere alınır. Dosya boyutu ve SHA-256 bilgisi manifestte tutulur. Yeniden çalıştırıldığında doğrulanmış dosyalar kullanılır. Boş kaynak katmanlar da desteklenir. Kaynak kayıtlarda `numune_kodu`, `foto`, `video` alanları beklenir.

## Excel ve numune klasörlerini hazırlama

İndirilen medyaları kontrol ederek `input_dir/Numuneler` altında grup ve numune klasörlerine yerleştirin. Medya dosya adlarını koruyun. Her dosya kaynak manifestinde bulunmalı ve içeriği manifestteki SHA-256 ile eşleşmelidir.

```text
data/input/
  Kontrol_v3.xlsx
  Numuneler/
    Kaynak/KA_ORNEK (İZ_ORNEK)/...
    Kuyu/KU_ORNEK/...
    YAS/YASS_ORNEK/...
    YÜS/YUS_ORNEK/...
```

Grup adları serbesttir. Program iki klasör düzeyini okur. Numune klasörünün adı birinci dönem koduyla başlamalıdır. İzotop varsa adın sonunda ` (İzotop Kodu)` bulunmalıdır. Aynı birinci dönem kodunun birden fazla klasörü varsa dosyalar aynı noktaya bağlanır.

Excel'de `Havza` ve `İzotop` sayfaları beklenir. `Havza` sayfasında aşağıdaki sütunlar kullanılır.

- `Lab Kodu`, `1. Dönem Kodu`, `2. Dönem Kodu`, `Açıklama`, `İl`
- `1. Dönem X` ve `1. Dönem Y` sütunları, ardından satır sonu ve `(ED50 UTM 35N)`
- `2. Dönem X` ve `2. Dönem Y` sütunları, ardından satır sonu ve `(ED50 UTM 35N)`
- `Tarih Saat (TR, UTC+3)`
- `GISCloud · pH`, `GISCloud · Sıcaklık (°C)`, `GISCloud · EC (µS/cm)`, `GISCloud · DO (mg/L)`
- İsteğe bağlı `GISCloud · YASS (m)`, `GISCloud · Kaynak debisi (L/sn)`

`İzotop` sayfasında `İzotop Kodu` ve `1. Dönem Kodu` sütunları zorunludur. Satırdaki diğer bilgiler de açıklamaya eklenir. İzotopun konumu ve ölçümleri eşleşen Havza kaydından alınır. Farklı numuneye aktarılan izotoplar için `isotope_source_overrides` kullanılır. Yapı `{"IZOTOP_KODU": "DUZELTILMIS_NUMUNE_KODU"}` şeklindedir.

Ana katmanda `numune_kodu` birinci dönem kodudur. İzotop katmanında `numune_kodu` izotop kodu, `numune_adi` ise kaynak numunenin birinci dönem kodudur.

Klasörü ve ikinci dönem koordinatı bulunmayan Excel satırları dışlananlar raporuna yazılır. İkinci dönem koordinatı olup klasörü bulunmayan satırlar hata üretir. Excel'de bulunmayan mevcut klasörler kaynak manifesti ve kaynak kaydın konumuyla eşleştirilir.

## Kontrol ve yükleme

```powershell
# Yerelde plan üretir, GIS Cloud'a istek göndermez.
python replace_giscloud_v3.py prepare

# Her iki hedefin mevcut noktalarını, katman ayarlarını ve sütunlarını okur.
python replace_giscloud_v3.py backup
```

`work_dir/upload_plan.json` ve `excluded_no_folder.json` dosyalarını inceleyin. Her işlem için ayrı bir `work_dir` kullanın. Hazırlanan plan iki hedef için de dolu olmalıdır. Hedeflerde şu sütunlar bulunmalıdır.

```text
numune_kodu, numune_adi, aciklama, foto, video, time,
ph, t_degc, ec_us_cm, do_mg_l, yass_m, kaynak_debi_l_sn
```

Program yükleme öncesinde eksik sütunları kontrol eder. Laboratuvar kodu, dönem kodları, dönem koordinatları ve Excel açıklamaları `aciklama` alanında da saklanır. Yeni noktaların sistem oluşturulma zamanı yükleme zamanıdır. Arazi gözlem zamanı `time` alanına aktarılır.

**Aşağıdaki komut hedef katmanlardaki mevcut noktaları siler ve planı yazar.** Önce iki katmanın da yerel yedeği alınmış olmalıdır.

```powershell
python replace_giscloud_v3.py execute --confirm-replace
python verify_giscloud_v3.py --check-media
```

İsteğe bağlı `preflight --confirm-replace` komutu, yedeklenmiş hedeflerde birer geçici nokta oluşturup değer ve koordinatlarını kontrol eder, ardından bu geçici noktaları siler.

Yazma işlemleri yalnızca ayarlarda belirtilen iki hedefin feature adresleriyle sınırlıdır. Kaynak katman hedef olarak seçilemez. Program istek hızını sınırlar ve 429 yanıtlarında bekler. Sonucu belirsiz POST istekleri otomatik tekrarlanmaz. Aynı komut yeniden çalıştırıldığında benzersiz numune kodlarıyla mevcut kayıtlar uzlaştırılır. Plan değişmişse eski devam durumu kullanılmaz.

Medya aktarımı mevcut GIS Cloud dosyalarını yeni noktalara bağlar. Bu sürüm kaynak manifestinden gelmeyen yeni yerel medya dosyalarını yüklemez. Hedeflere erişen API anahtarının kaynak medyaları okuma yetkisi de olmalıdır.

Doğrulama tüm nokta kodlarını, alan değerlerini, koordinatları ve medya bağlarını karşılaştırır. `--check-media` her katmandan bir fotoğraf ve bir video indirip SHA-256 denetimi yapar. Sonuçlar `work_dir/verification_report.json` içine kaydedilir.

## Yerel testler

```powershell
python -m unittest discover -s tests -v
```

Testler sahte HTTP yanıtları kullanır. Gerçek bir API anahtarı gerekmez.

API referansı: [GIS Cloud REST API](https://developers.giscloud.com/rest/).
