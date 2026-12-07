"""okr_veri.py testleri — ağ yok, veritabanı yok; bağlantı `baglan` ile enjekte edilir.

python3 -m unittest discover -s tests
"""
import argparse
import io
import re
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

KOK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KOK / "bin"))
import okr_veri  # noqa: E402

URL = "postgresql://okr_okuyucu.proje:gizli-parola@ornek.pooler.test:5432/postgres"
ORTAM = {"OKR_READONLY_URL": URL}
KR_SUTUNLARI = ["id", "objective_id", "title_tr", "start", "current", "target", "unit",
                "rollup", "weight", "owner_user_id", "ceiling", "evaluation_from"]


class _SahteImlec:
    def __init__(self, sonuclar=None, hata_adi=None, hata=None, sutunlar=None):
        self.sonuclar = sonuclar or {}
        self.hata_adi = hata_adi
        self.hata = hata
        self.sutunlar = sutunlar or {}
        self.sql = []
        self._son = []
        self.description = []

    def execute(self, sql, params=None):
        self.sql.append(sql)
        if self.hata:
            raise self.hata
        if self.hata_adi and self.hata_adi in sql:
            raise PermissionError("izin yok")
        self._son = self.sonuclar.get(sql, [])
        self.description = [(c,) for c in self.sutunlar.get(sql, [])]

    def fetchall(self):
        return list(self._son)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _SahteBaglanti:
    def __init__(self, imlec):
        self.imlec = imlec
        self.read_only = None
        self.kapandi = False
        self.rollback_sayisi = 0

    def cursor(self):
        return self.imlec

    def rollback(self):
        self.rollback_sayisi += 1

    def close(self):
        self.kapandi = True


def _kos(argv, baglanti=None, ortam=ORTAM, baglan=None, bugun="2026-11-13"):
    tampon = io.StringIO()
    with redirect_stdout(tampon):
        kod = okr_veri.main(argv, ortam=ortam, baglan=baglan or (lambda url: baglanti), bugun=bugun)
    return kod, tampon.getvalue()


class SemaTesti(unittest.TestCase):
    def test_url_yoksa_hazirlanamadi_rc1(self):
        tampon = io.StringIO()
        with redirect_stdout(tampon):
            kod = okr_veri.main(["sema"], ortam={})
        self.assertEqual(kod, 1)
        self.assertEqual(tampon.getvalue().strip(), "**Hazırlanamadı:** OKR_READONLY_URL yok")

    def test_kullanim_hatasi_rc2(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as c:
            okr_veri.main(["yok-boyle-komut"], ortam={})
        self.assertEqual(c.exception.code, 2)

    def test_baglanti_salt_okunur_ve_kapanir(self):
        imlec = _SahteImlec()
        b = _SahteBaglanti(imlec)
        kod, _ = _kos(["sema"], b)
        self.assertEqual(kod, 0)
        self.assertIs(b.read_only, True)
        self.assertTrue(b.kapandi)
        self.assertFalse(any(re.search(r"\bSET\b|set_config", s, re.I) for s in imlec.sql))

    def test_baglanti_hatasi_urli_sizdirmaz(self):
        def baglan(url):
            raise RuntimeError("could not connect to " + url)
        kod, cikti = _kos(["sema"], baglan=baglan)
        self.assertEqual(kod, 1)
        self.assertIn("**Hazırlanamadı:**", cikti)
        for parca in ("gizli-parola", "ornek.pooler.test", "okr_okuyucu.proje"):
            self.assertNotIn(parca, cikti)

    def test_sorgu_hatasi_hazirlanamadi_rc1(self):
        # sema her sorguyu yakalar; main'in dış yakalayıcısı sema_bas dışına çıkan hatayı (ör. kopan bağlantı) maskeler
        b = _SahteBaglanti(_SahteImlec())
        with mock.patch.object(okr_veri, "sema_bas", side_effect=RuntimeError("fail " + URL)):
            kod, cikti = _kos(["sema"], b)
        self.assertEqual(kod, 1)
        self.assertIn("**Hazırlanamadı:** sorgu başarısız (", cikti)
        for parca in ("gizli-parola", "ornek.pooler.test", "okr_okuyucu.proje", URL):
            self.assertNotIn(parca, cikti)
        self.assertTrue(b.kapandi)

    def test_sema_hatada_durmaz(self):
        b = _SahteBaglanti(_SahteImlec(hata_adi="column_privileges"))
        kod, cikti = _kos(["sema"], b)
        self.assertEqual(kod, 0)
        self.assertIn("- users_sutun_izinleri: okunamadı (PermissionError)", cikti)
        self.assertIn("- oturum:", cikti)
        self.assertGreaterEqual(b.rollback_sayisi, 1)

    def test_sema_bes_baslik(self):
        kod, cikti = _kos(["sema"], _SahteBaglanti(_SahteImlec()))
        for ad in ("satir_sayilari", "users_sutun_izinleri", "eposta_izni", "app_settings_okunur", "oturum"):
            self.assertIn("- %s:" % ad, cikti)

    def test_sorgular_yalniz_select_ve_yasak_sutun_yok(self):
        sorgular = list(okr_veri.TABLO_SORGULARI.values()) + [s for _, s in okr_veri.sema_sorgulari()]
        sorgular.append("SELECT count(*) FROM public.checkins")
        self.assertEqual(sorted(okr_veri.TABLO_SORGULARI),
                         sorted(["periods", "departments", "users", "objectives", "key_results", "monthly"]))
        for sql in sorgular:
            with self.subTest(sql=sql[:50]):
                self.assertTrue(sql.lstrip().startswith("SELECT"))
                self.assertIsNone(re.search(r"\b(INSERT|UPDATE|DELETE|ALTER|DROP|CREATE|GRANT)\b", sql))
                self.assertNotIn("SELECT *", sql)
                self.assertIsNone(re.search(r"password|login_attempts|help_articles|\bnote\b", sql, re.I))
                kalan = re.sub(r"has_column_privilege\([^)]*\)", "", sql)
                self.assertNotIn("email", kalan)

    def test_siralama_sitedeki_gibi(self):
        q = okr_veri.TABLO_SORGULARI
        self.assertIn("ORDER BY starts_on", q["periods"])
        self.assertIn("ORDER BY sort_order", q["departments"])
        self.assertIn("ORDER BY code", q["objectives"])
        self.assertIn("ORDER BY id", q["key_results"])
        self.assertIn('"start"', q["key_results"])
        self.assertIn('"current"', q["key_results"])
        self.assertIn("rollup::text", q["key_results"])
        self.assertIn("ceiling", q["key_results"])  # üst sınır KR'ı (Nove Performance 04aace8)
        self.assertIn("evaluation_from", q["key_results"])  # ilk değerlendirme ayı (Nove Performance 6de62f9)

    def test_tablolari_oku_sozluk_bicimi(self):
        sonuc, sutun = {}, {}
        for ad, sql in okr_veri.TABLO_SORGULARI.items():
            sonuc[sql], sutun[sql] = [], []
        kr = okr_veri.TABLO_SORGULARI["key_results"]
        sutun[kr] = KR_SUTUNLARI
        sonuc[kr] = [("k1", "o1", "KR bir", 0.0, 5.0, 10.0, "%", "avg", None, "u1", False, "2027-06")]
        b = _SahteBaglanti(_SahteImlec(sonuc, sutunlar=sutun))
        rows = okr_veri.tablolari_oku(b)
        self.assertEqual(sorted(rows), sorted(okr_veri.TABLO_SORGULARI))
        self.assertEqual(list(rows["key_results"][0]), KR_SUTUNLARI)
        self.assertEqual(rows["key_results"][0]["rollup"], "avg")
        self.assertEqual(rows["periods"], [])

    def test_checkin_sayisi(self):
        sql = "SELECT count(*) FROM public.checkins"
        b = _SahteBaglanti(_SahteImlec({sql: [(42,)]}))
        self.assertEqual(okr_veri.checkin_sayisi(b), 42)


PERIOD_SUTUN = ["id", "code", "kind", "state", "starts_on", "ends_on"]
AYAR_SQL = "SELECT value FROM public.app_settings WHERE key = 'default_range_start'"
BUGUN = "2026-11-13"


def _aralik_baglantisi(ayar=None, hata_adi=None):
    q = okr_veri.TABLO_SORGULARI
    sonuc = {q["periods"]: [("a", "p-2025-fy", "fiscal_year", "closed", "2025-09-01", "2026-08-31"),
                            ("b", "p-2026-fy", "fiscal_year", "active", "2026-09-01", "2027-08-31")],
             q["objectives"]: [("o1", "S1", "d1", "b", "x", None, None)],
             "SELECT count(*) FROM public.checkins": [(0,)]}
    sutun = {q["periods"]: PERIOD_SUTUN,
             q["objectives"]: ["id", "code", "department_id", "period_id", "title_tr", "owner_user_id", "weight"]}
    if ayar is not None:
        sonuc[AYAR_SQL] = ayar
    return _SahteBaglanti(_SahteImlec(sonuc, hata_adi=hata_adi, sutunlar=sutun))


def _aralik_kos(argv, baglanti, ek=None):
    """Task 7 komutlarının yaptığı: bayrak → doğrula → agac_hazirla → kapsam. (Kod, çıktı) döner."""
    ap = argparse.ArgumentParser()
    okr_veri.aralik_bayraklari_ekle(ap)
    args = ap.parse_args(argv)
    okr_veri.aralik_bayraklari_dogrula(ap, args)
    tampon = io.StringIO()
    with redirect_stdout(tampon):
        sonuc = okr_veri.agac_hazirla(baglanti, args, BUGUN)
        if sonuc is None:
            return 1, tampon.getvalue()
        aralik = sonuc[0]
        print(okr_veri.kapsam_bolumu("deneme", aralik, ek, 0))
    return 0, tampon.getvalue()


class AralikTesti(unittest.TestCase):
    def test_varsayilan_aralik_iki_donemi_birlestirir(self):
        kod, c = _aralik_kos([], _aralik_baglantisi())
        self.assertEqual(kod, 0)
        self.assertTrue(c.startswith("## kapsam\n"))
        for satir in ("aralik=2025-09-01..2026-11-13", "donemler=p-2025-fy,p-2026-fy",
                      "birlesik=evet — aralık 2 dönemi kapsıyor; site gibi birleştirildi",
                      "kesim=2026-11-13 (aralık sonu ile bugünün küçüğü; Europe/Istanbul)",
                      "son_tamamlanan_ay=2026-10"):
            self.assertIn(satir, c.splitlines())
        self.assertIn("aralik_kaynagi=varsayılan (yerleşik varsayılan — app_settings satırı yok)", c)

    def test_app_settings_degeri_kullanilir(self):
        kod, c = _aralik_kos([], _aralik_baglantisi(ayar=[("2026-09-01",)]))
        self.assertEqual(kod, 0)
        self.assertIn("aralik=2026-09-01..2026-11-13", c)
        self.assertIn("aralik_kaynagi=varsayılan (app_settings.default_range_start)", c)
        self.assertNotIn("birlesik=", c)

    def test_app_settings_okunamazsa_dusus_gorunur(self):
        b = _aralik_baglantisi(hata_adi="app_settings")
        kod, c = _aralik_kos([], b)
        self.assertEqual(kod, 0)
        self.assertIn("aralik_kaynagi=varsayılan (yerleşik varsayılan — app_settings okunamadı (PermissionError))", c)
        self.assertIn("aralik=2025-09-01..2026-11-13", c)
        self.assertGreaterEqual(b.rollback_sayisi, 1)
        self.assertIn("SELECT count(*) FROM public.checkins", b.imlec.sql)      # sonraki sorgu çalıştı

    def test_app_settings_yok_ve_gecersiz_deger(self):
        _, c = _aralik_kos([], _aralik_baglantisi(ayar=[("2026-02-30",)]))
        self.assertIn("(yerleşik varsayılan — app_settings değeri geçersiz)", c)
        self.assertIn("aralik=2025-09-01..", c)
        _, c = _aralik_kos([], _aralik_baglantisi(ayar=[]))
        self.assertIn("(yerleşik varsayılan — app_settings satırı yok)", c)

    def test_donem_bayragi(self):
        _, c = _aralik_kos(["--donem", "p-2026-fy"], _aralik_baglantisi())
        self.assertIn("aralik=2026-09-01..2027-08-31", c)
        self.assertIn("kesim=2026-11-13 ", c)
        self.assertIn("aralik_kaynagi=dönem p-2026-fy", c)

    def test_gecmis_aralik_kesilmez(self):
        _, c = _aralik_kos(["--baslangic", "2025-09-01", "--bitis", "2026-02-28"], _aralik_baglantisi())
        self.assertIn("kesim=2026-02-28 ", c)
        self.assertIn("son_tamamlanan_ay=2026-02", c)
        self.assertIn("aralik_kaynagi=verilen tarih", c)

    def test_bilinmeyen_donem_sebepli_durur(self):
        kod, c = _aralik_kos(["--donem", "p-2030-fy"], _aralik_baglantisi())
        self.assertEqual(kod, 1)
        self.assertEqual(c.strip(), "**Hazırlanamadı:** dönem bulunamadı: p-2030-fy (geçerli: p-2025-fy, p-2026-fy)")

    def test_gecersiz_tarih_sebepli_durur(self):
        kod, c = _aralik_kos(["--baslangic", "2026-01-01", "--bitis", "2026-02-30"], _aralik_baglantisi())
        self.assertEqual(kod, 1)
        self.assertIn("**Hazırlanamadı:** tarih geçersiz", c)
        kod, c = _aralik_kos(["--baslangic", "2026-03-01", "--bitis", "2026-02-01"], _aralik_baglantisi())
        self.assertEqual(kod, 1)
        self.assertIn("**Hazırlanamadı:** aralık ters", c)

    def test_tek_uc_ve_cifte_bayrak_kullanim_hatasi(self):
        for argv in (["--baslangic", "2026-01-01"], ["--bitis", "2026-01-01"],
                     ["--donem", "p-2026-fy", "--baslangic", "2026-01-01", "--bitis", "2026-02-01"]):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as c:
                _aralik_kos(argv, _aralik_baglantisi())
            self.assertEqual(c.exception.code, 2)

    def test_bos_bayrak_sessizce_varsayilana_dusmez(self):
        kod, c = _aralik_kos(["--donem", ""], _aralik_baglantisi())
        self.assertEqual(kod, 1)
        self.assertIn("**Hazırlanamadı:** dönem bulunamadı: ", c)
        kod, c = _aralik_kos(["--baslangic", "", "--bitis", ""], _aralik_baglantisi())
        self.assertEqual(kod, 1)
        self.assertIn("**Hazırlanamadı:** tarih geçersiz", c)
        kod, c = _aralik_kos(["--baslangic", "", "--bitis", "2026-01-01"], _aralik_baglantisi())
        self.assertEqual(kod, 1)
        self.assertIn("**Hazırlanamadı:** tarih geçersiz", c)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
            _aralik_kos(["--donem", "", "--bitis", "2026-01-01"], _aralik_baglantisi())
        self.assertEqual(e.exception.code, 2)

    def test_araliga_donem_dusmuyor(self):
        kod, c = _aralik_kos(["--baslangic", "2020-01-01", "--bitis", "2020-12-31"], _aralik_baglantisi())
        self.assertEqual(kod, 1)
        self.assertIn("**Hazırlanamadı:** 2020-01-01..2020-12-31 aralığına düşen dönem yok", c)

    def test_varsayilan_baslangic_bugunden_sonraysa_durur(self):
        kod, c = _aralik_kos([], _aralik_baglantisi(ayar=[("2027-01-01",)]))
        self.assertEqual(kod, 1)
        self.assertIn("**Hazırlanamadı:**", c)

    def test_kapsam_satir_sahteciligi_olmaz(self):
        _, c = _aralik_kos([], _aralik_baglantisi(), ek={"bolum": "x\nkayit=999"})
        self.assertNotIn("kayit=999", c.splitlines())
        self.assertIn("bolum=x kayit=999", c.splitlines())
        self.assertEqual(c.splitlines()[-1], "kayit=0")

    def test_bugun_gecersizse_sebepli_durur(self):
        tampon = io.StringIO()
        with redirect_stdout(tampon):
            kod = okr_veri.main(["donemler"], ortam=ORTAM, baglan=lambda u: _aralik_baglantisi(), bugun="2026-13-40")
        self.assertEqual(kod, 1)
        self.assertIn("**Hazırlanamadı:** bugün geçersiz", tampon.getvalue())


class DonemlerKomutuTesti(unittest.TestCase):
    def test_donemler_cli(self):
        kod, c = _kos(["donemler"], _aralik_baglantisi())
        self.assertEqual(kod, 0)
        self.assertTrue(c.startswith("## kapsam\n"))
        self.assertNotIn("birlesik=", c)
        satirlar = c.splitlines()
        self.assertIn("- p-2025-fy: tur=fiscal_year durum=closed aralik=2025-09-01..2026-08-31 objective=0", satirlar)
        self.assertIn("- p-2026-fy: tur=fiscal_year durum=active aralik=2026-09-01..2027-08-31 objective=1", satirlar)
        alt = satirlar[satirlar.index("## mali ceyrekler"):]
        self.assertEqual(alt[1], "- 2026-FY Ç1: 2026-09-01..2026-11-30 (bugün)")
        self.assertEqual(alt[2], "- 2026-FY Ç2: 2026-12-01..2027-02-28")
        self.assertEqual(len([a for a in alt if a.startswith("- 2026-FY Ç")]), 4)
        self.assertTrue(alt[-1].startswith("not=dönemler yıllıktır;"))


DEPT_SUTUN = ["id", "slug", "name_tr"]
USER_SUTUN = ["id", "name"]
OBJ_SUTUN = ["id", "code", "department_id", "period_id", "title_tr", "owner_user_id", "weight"]
AYLIK_SUTUN = ["key_result_id", "month", "value"]
KR2_BASLIK = "Satış KR iki deneme oranı"


def _okr_baglantisi(agirliklar=(None, None), yalniz_finans=False, checkin=0, kesimden_sonra=False,
                    kopru_k2=False, ek_krlar=(), ek_aylik=()):
    """Task 7 fikstürü — adlar uydurmadır (B4). Satış O1: KR1 sum, KR2 avg %; Finans O1: ölçülemez KR; Pazarlama boş."""
    q = okr_veri.TABLO_SORGULARI
    krlar = [("k3", "of", "Finans KR deneme", 5.0, 5.0, 5.0, "adet", "last", None, "u2")]
    aylik = [("k3", "2026-09", 5.0), ("k3", "2026-10", 5.0)]
    objler = [("of", "O1", "dfin", "b", "Finans deneme hedefi", "u2", None)]
    if not yalniz_finans:
        krlar = [("k1", "os", "Satış KR bir deneme cirosu", 0.0, 0.0, 1200.0, "TL", "sum", agirliklar[0], "u1"),
                 ("k2", "os", KR2_BASLIK, 50.0, 60.0 if kopru_k2 else 50.0, 90.0, "%", "avg", agirliklar[1],
                  "u1")] + krlar
        aylik = [("k1", "2026-09", 100.0), ("k1", "2026-10", 100.0),
                 ("k2", "2026-09", 70.0), ("k2", "2026-10", 80.0)] + aylik
        objler = objler + [("os", "O1", "dsat", "b", "Satış deneme hedefi", "u1", None)]
        krlar = krlar + list(ek_krlar)                    # Task 8: Satış O1'e ek KR'lar
        aylik = aylik + list(ek_aylik)
    if kopru_k2:                                          # k2: aylık satırı yok → saklı özet (köprü)
        aylik = [x for x in aylik if x[0] != "k2"]
    if kesimden_sonra:                                    # tüm aylık satırlar kesimden (2026-11-13) sonra
        aylik = [(x[0], {"2026-09": "2026-12", "2026-10": "2027-01"}[x[1]], x[2]) for x in aylik]
    sonuc = {q["periods"]: [("a", "p-2025-fy", "fiscal_year", "closed", "2025-09-01", "2026-08-31"),
                            ("b", "p-2026-fy", "fiscal_year", "active", "2026-09-01", "2027-08-31")],
             q["departments"]: [("dfin", "finans", "Finans"), ("dpaz", "pazarlama", "Pazarlama"),
                                ("dsat", "satis", "Satış")],
             q["users"]: [("u1", "Deniz Örnek"), ("u2", "Ada Deneme")],
             q["objectives"]: objler,
             q["key_results"]: krlar,
             q["monthly"]: aylik,
             "SELECT count(*) FROM public.checkins": [(checkin,)]}
    sutun = {q["periods"]: PERIOD_SUTUN, q["departments"]: DEPT_SUTUN, q["users"]: USER_SUTUN,
             q["objectives"]: OBJ_SUTUN, q["key_results"]: KR_SUTUNLARI, q["monthly"]: AYLIK_SUTUN}
    return _SahteBaglanti(_SahteImlec(sonuc, sutunlar=sutun))


def _satir(cikti, bas):
    bulunan = [s for s in cikti.splitlines() if s.startswith(bas)]
    if len(bulunan) != 1:
        raise AssertionError("%r ile başlayan tek satır yok:\n%s" % (bas, cikti))
    return bulunan[0]


class YardimciTesti(unittest.TestCase):
    def test_sayi_yaz(self):
        self.assertEqual(okr_veri.sayi_yaz(57500), "57500")
        self.assertEqual(okr_veri.sayi_yaz(99.2), "99.2")
        self.assertEqual(okr_veri.sayi_yaz(4.4666), "4.47")
        self.assertEqual(okr_veri.sayi_yaz(0.0), "0")
        self.assertEqual(okr_veri.sayi_yaz(-0.001), "0")

    def test_cift_yaz(self):
        cift = {"annual": 40, "std": None, "status_pct": 40, "with_std": 0, "measurable": 2, "out_of_scope": False}
        self.assertEqual(okr_veri.cift_yaz(cift, True),
                         "yuzde=40 std=yok yillik=40 durum=Gelişime Açık std_kapsam=0/2")
        self.assertEqual(okr_veri.cift_yaz(cift, False),
                         "yuzde=— std=yok yillik=— durum=— sebep=ölçülebilir KR yok")
        disarida = {"annual": 0, "std": None, "status_pct": 0, "with_std": 0, "measurable": 0, "out_of_scope": True}
        for olculebilir in (True, False):
            self.assertEqual(okr_veri.cift_yaz(disarida, olculebilir),
                             "yuzde=— std=yok yillik=— durum=Değerlendirme Dışı "
                             "sebep=değerlendirme dışı (KR'ların ilk değerlendirme ayı tamamlanmadı)")


class BolumlerKomutuTesti(unittest.TestCase):
    def test_bolumler_cli(self):
        kod, c = _kos(["bolumler", "--donem", "p-2026-fy"], _okr_baglantisi())
        self.assertEqual(kod, 0)
        self.assertTrue(c.startswith("## kapsam\n"))
        self.assertIn("komut=bolumler", c.splitlines())
        self.assertIn("kayit=3", c.splitlines())
        self.assertEqual(_satir(c, "- Satış:"),
                         "- Satış: yuzde=82 std=82 yillik=40 durum=Beklenen std_kapsam=2/2 objective=1 kr=2")

    def test_bolumler_olculemez_bolum_tire(self):
        kod, c = _kos(["bolumler", "--donem", "p-2026-fy"], _okr_baglantisi())
        self.assertEqual(kod, 0)
        self.assertEqual(_satir(c, "- Finans:"),
                         "- Finans: yuzde=— std=yok yillik=— durum=— sebep=ölçülebilir KR yok objective=1 kr=1")
        self.assertEqual(_satir(c, "- Pazarlama:"),
                         "- Pazarlama: yuzde=— std=yok yillik=— durum=— sebep=ölçülebilir KR yok objective=0 kr=0")

    def test_bolum_adi_buyuk_kucuk_ve_slug(self):
        beklenen = "- Satış: yuzde=82 std=82 yillik=40 durum=Beklenen std_kapsam=2/2 objective=1 kr=2"
        for ad in ("satış", "SATIŞ", "satis", "Satış"):
            with self.subTest(ad=ad):
                kod, c = _kos(["bolumler", "--donem", "p-2026-fy", "--bolum", ad], _okr_baglantisi())
                self.assertEqual(kod, 0)
                self.assertEqual([s for s in c.splitlines() if s.startswith("- ")], [beklenen])
                self.assertIn("bolum=Satış", c.splitlines())
                self.assertIn("kayit=1", c.splitlines())

    def test_bolum_bulunamaz(self):
        kod, c = _kos(["bolumler", "--donem", "p-2026-fy", "--bolum", "Lojistik"], _okr_baglantisi())
        self.assertEqual(kod, 1)
        self.assertEqual(c.strip(),
                         "**Hazırlanamadı:** bölüm bulunamadı: Lojistik (geçerli: Finans, Pazarlama, Satış)")

    def test_bos_bolum_tum_bolumlere_dusmez(self):
        kod, c = _kos(["bolumler", "--donem", "p-2026-fy", "--bolum", ""], _okr_baglantisi())
        self.assertEqual(kod, 1)
        self.assertIn("**Hazırlanamadı:** bölüm bulunamadı: ", c)

    def test_aralik_bayraklari_dogrulanir(self):
        for komut in ("bolumler", "objektifler", "sirket"):
            with self.subTest(komut=komut), redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as e:
                _kos([komut, "--baslangic", "2026-09-01"], _okr_baglantisi())
            self.assertEqual(e.exception.code, 2)

    def test_bolum_bul_turkce_harf(self):
        depts = [{"name_tr": "İnsan Kaynakları", "slug": "ik"}, {"name_tr": "Satış", "slug": "satis"}]
        with redirect_stdout(io.StringIO()):
            self.assertIs(okr_veri.bolum_bul(depts, "insan kaynakları"), depts[0])
            self.assertIs(okr_veri.bolum_bul(depts, "İNSAN KAYNAKLARI"), depts[0])
            self.assertIs(okr_veri.bolum_bul(depts, "IK"), None)       # I → ı: "ık" ≠ "ik"
            self.assertIs(okr_veri.bolum_bul(depts, "ik"), depts[0])


class ObjektiflerKomutuTesti(unittest.TestCase):
    def test_objektifler_en_dusuk_kr(self):
        kod, c = _kos(["objektifler", "--donem", "p-2026-fy"], _okr_baglantisi())
        self.assertEqual(kod, 0)
        self.assertTrue(c.startswith("## kapsam\n"))
        self.assertIn("kayit=2", c.splitlines())
        self.assertEqual(
            _satir(c, "- Satış / O1 "),
            "- Satış / O1 Satış deneme hedefi: donem=p-2026-fy agirlik=yok yuzde=82 std=82 yillik=40 "
            "durum=Beklenen std_kapsam=2/2 kr=2 olculmeyen=0 sifir_sayilan=0 olculemeyen=0 degerlendirme_disi=0 sorumlu=Deniz Örnek "
            "en_dusuk_kr=%s (%%63, agirlik=yok)" % KR2_BASLIK)
        self.assertEqual(
            _satir(c, "- Finans / O1 "),
            "- Finans / O1 Finans deneme hedefi: donem=p-2026-fy agirlik=yok yuzde=— std=yok yillik=— durum=— "
            "sebep=ölçülebilir KR yok kr=1 olculmeyen=0 sifir_sayilan=0 olculemeyen=1 degerlendirme_disi=0 sorumlu=Ada Deneme "
            "en_dusuk_kr=yok")

    def test_objektifler_agirlikli(self):
        kod, c = _kos(["objektifler", "--donem", "p-2026-fy", "--bolum", "satis"],
                      _okr_baglantisi(agirliklar=(75.0, 25.0)))
        self.assertEqual(kod, 0)
        satir = _satir(c, "- Satış / O1 ")
        self.assertIn(" yuzde=91 std=91 ", satir)
        self.assertTrue(satir.endswith("en_dusuk_kr=%s (%%63, agirlik=25)" % KR2_BASLIK))
        self.assertNotIn("- Finans", c)

    def test_en_dusuk_kr_esitlikte_buyuk_agirlik(self):
        def kr(id_, pct_current, w):
            return {"id": id_, "title_tr": id_, "start": 0, "current": pct_current, "target": 100,
                    "rollup": "last", "weight": w, "measured_by_cutoff": True, "std": None, "evaluable": True}
        o = {"krs": [kr("a", 40, 10.0), kr("b", 40, 30.0), kr("c", 40, None), kr("d", 90, 60.0)]}
        self.assertEqual(okr_veri.en_dusuk_kr(o)["id"], "b")
        o = {"krs": [kr("a", 40, None), kr("b", 40, None)]}
        self.assertEqual(okr_veri.en_dusuk_kr(o)["id"], "a")
        o = {"krs": [dict(kr("a", 10, 5.0), measured_by_cutoff=False), kr("b", 50, None)]}
        self.assertEqual(okr_veri.en_dusuk_kr(o)["id"], "b")
        self.assertIsNone(okr_veri.en_dusuk_kr({"krs": []}))


class SirketKomutuTesti(unittest.TestCase):
    def test_sirket_cli(self):
        kod, c = _kos(["sirket", "--donem", "p-2026-fy"], _okr_baglantisi())
        self.assertEqual(kod, 0)
        self.assertTrue(c.startswith("## kapsam\n"))
        satirlar = c.splitlines()
        self.assertIn("paylar=betik hesabı; sitede sayım var, pay yok", satirlar)
        self.assertIn("checkin_notu=Nove PYS'de check-in kaydı yok", satirlar)
        govde = satirlar[satirlar.index("kayit=3") + 1:]
        self.assertEqual(govde, [
            "- sirket: yuzde=82 std=82 yillik=40 durum=Beklenen std_kapsam=2/2",
            "- sayim: bolum=3 objective=2 kr=3 olculebilir=2 olculmeyen=0 sifir_sayilan=0 olculemeyen=1 degerlendirme_disi=0 "
            "ozetten=0",
            "- kr_dagilimi (n=2): Beklenenin Üzerinde=0 (%0) · Beklenen=1 (%50) · Beklenenin Altında=1 (%50) · "
            "Gelişime Açık=0 (%0) · Başlamadı=0 (%0)",
            "- objective_dagilimi (n=1): Beklenenin Üzerinde=0 (%0) · Beklenen=1 (%100) · "
            "Beklenenin Altında=0 (%0) · Gelişime Açık=0 (%0) · Başlamadı=0 (%0)",
            "- gelisime_acik_kr=0 (%59 ve altı; Başlamadı dahil)",
            "- checkin=0",
        ])

    def test_sirket_checkin_varsa_not_yok(self):
        _, c = _kos(["sirket", "--donem", "p-2026-fy"], _okr_baglantisi(checkin=4))
        self.assertNotIn("checkin_notu=", c)
        self.assertIn("- checkin=4", c.splitlines())

    def test_sirket_bos_dagilim_pay_tire(self):
        kod, c = _kos(["sirket", "--donem", "p-2026-fy"], _okr_baglantisi(yalniz_finans=True))
        self.assertEqual(kod, 0)
        self.assertEqual(_satir(c, "- sirket:"),
                         "- sirket: yuzde=— std=yok yillik=— durum=— sebep=ölçülebilir KR yok")
        self.assertEqual(_satir(c, "- kr_dagilimi"),
                         "- kr_dagilimi (n=0): Beklenenin Üzerinde=0 (—) · Beklenen=0 (—) · "
                         "Beklenenin Altında=0 (—) · Gelişime Açık=0 (—) · Başlamadı=0 (—)")
        self.assertTrue(_satir(c, "- objective_dagilimi").startswith("- objective_dagilimi (n=0): "))

    def test_sirket_bolum_almaz(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
            _kos(["sirket", "--bolum", "Satış"], _okr_baglantisi())
        self.assertEqual(e.exception.code, 2)

    def test_sirket_yardimi_bolum_gostermez(self):
        yardim = io.StringIO()
        with redirect_stdout(yardim), self.assertRaises(SystemExit):
            okr_veri.main(["sirket", "-h"])
        self.assertNotIn("--bolum", yardim.getvalue())
        self.assertIn("--donem", yardim.getvalue())


class SebepTesti(unittest.TestCase):
    """B7: ölçülebilir KR var ama kesime kadar ölçülmemişse sebep `kesime kadar aylık veri yok`'tur — ilk
    değerlendirme ayının veri giriş penceresi açıkken. `PENCERE_ACIK` (2026-10-05): 2026-09 tamamlandı, penceresi
    2026-10-10'a dek açık. Pencere kapanınca aynı KR'lar %0 sayılır (`SifirSayilanTesti`)."""
    VERI_YOK = "yuzde=— std=yok yillik=— durum=— sebep=kesime kadar aylık veri yok"
    OLCULEBILIR_YOK = "yuzde=— std=yok yillik=— durum=— sebep=ölçülebilir KR yok"
    PENCERE_ACIK = "2026-10-05"

    def test_bolumler_kesimden_sonra(self):
        kod, c = _kos(["bolumler", "--donem", "p-2026-fy"], _okr_baglantisi(kesimden_sonra=True),
                      bugun=self.PENCERE_ACIK)
        self.assertEqual(kod, 0)
        self.assertEqual(_satir(c, "- Satış:"), "- Satış: %s objective=1 kr=2" % self.VERI_YOK)
        self.assertEqual(_satir(c, "- Finans:"), "- Finans: %s objective=1 kr=1" % self.OLCULEBILIR_YOK)

    def test_objektifler_kesimden_sonra(self):
        kod, c = _kos(["objektifler", "--donem", "p-2026-fy"], _okr_baglantisi(kesimden_sonra=True),
                      bugun=self.PENCERE_ACIK)
        self.assertEqual(kod, 0)
        satir = _satir(c, "- Satış / O1 ")
        self.assertIn(" %s kr=2 olculmeyen=2 sifir_sayilan=0 olculemeyen=0 " % self.VERI_YOK, satir)
        self.assertTrue(satir.endswith("en_dusuk_kr=yok"))
        self.assertIn(" %s kr=1 " % self.OLCULEBILIR_YOK, _satir(c, "- Finans / O1 "))

    def test_sirket_kesimden_sonra(self):
        kod, c = _kos(["sirket", "--donem", "p-2026-fy"], _okr_baglantisi(kesimden_sonra=True),
                      bugun=self.PENCERE_ACIK)
        self.assertEqual(kod, 0)
        self.assertEqual(_satir(c, "- sirket:"), "- sirket: %s" % self.VERI_YOK)
        self.assertEqual(_satir(c, "- sayim:"),
                         "- sayim: bolum=3 objective=2 kr=3 olculebilir=2 olculmeyen=2 sifir_sayilan=0 olculemeyen=1 "
                         "degerlendirme_disi=0 ozetten=0")
        self.assertTrue(_satir(c, "- kr_dagilimi").startswith("- kr_dagilimi (n=0): "))

    def test_en_dusuk_kr_ozetten_isaretli(self):
        kod, c = _kos(["objektifler", "--donem", "p-2026-fy", "--bolum", "Satış"], _okr_baglantisi(kopru_k2=True))
        self.assertEqual(kod, 0)
        self.assertTrue(_satir(c, "- Satış / O1 ").endswith(
            "en_dusuk_kr=%s (%%25, agirlik=yok, özetten)" % KR2_BASLIK))
        _, c = _kos(["objektifler", "--donem", "p-2026-fy", "--bolum", "Satış"], _okr_baglantisi())
        self.assertNotIn("özetten", c)

    def test_objektifler_bos_bolum(self):
        kod, c = _kos(["objektifler", "--donem", "p-2026-fy", "--bolum", "Pazarlama"], _okr_baglantisi())
        self.assertEqual(kod, 0)
        satirlar = c.splitlines()
        self.assertEqual(satirlar[-1], "- objective yok")
        self.assertEqual(satirlar[-2], "kayit=0")


# Task 8: "Satış" O1'e üç KR (adlar uydurmadır, B4). K3 aylık satırsız saklı `current 0` (köprü); K4 yalnız
# kesimden sonraki ayda dolu (ölçülmemiş); K5 iki ayı gerçek `0` (ölçülmüş sıfır).
K3_BASLIK, K4_BASLIK, K5_BASLIK, K6_BASLIK = "Satış K3 deneme", "Satış K4 deneme", "Satış K5 deneme", "Satış K6 deneme"
UC_KR = [("s3", "os", K3_BASLIK, 0.0, 0.0, 10.0, "adet", "last", None, "u1"),
         ("s4", "os", K4_BASLIK, 0.0, 0.0, 100.0, "adet", "sum", None, None),
         ("s5", "os", K5_BASLIK, 0.0, 0.0, 100.0, "adet", "sum", None, "u1")]
UC_AYLIK = [("s4", "2026-12", 5.0), ("s5", "2026-09", 0.0), ("s5", "2026-10", 0.0)]


def _uc_kr_baglantisi(ek_krlar=(), ek_aylik=()):
    return _okr_baglantisi(ek_krlar=UC_KR + list(ek_krlar), ek_aylik=UC_AYLIK + list(ek_aylik))


def _alt_bolum(cikti, baslik):
    """`baslik` satırından sonraki `- ` satırları (sonraki `## ` başlığına kadar)."""
    satirlar = cikti.splitlines()
    i = satirlar.index(baslik)
    out = []
    for s in satirlar[i + 1:]:
        if s.startswith("## "):
            break
        out.append(s)
    return out


class KrKomutuTesti(unittest.TestCase):
    def test_kr_dort_durum_ayri(self):
        kod, c = _kos(["kr", "--donem", "p-2026-fy"], _uc_kr_baglantisi())
        self.assertEqual(kod, 0)
        self.assertTrue(c.startswith("## kapsam\n"))
        self.assertEqual(
            _satir(c, "- Finans / O1 / Finans KR deneme: hedef="),
            "- Finans / O1 / Finans KR deneme: hedef=5 baslangic=5 su_an=5 kalan=0 birim=adet kural=last "
            "yuzde=— std=yok yillik=— durum=— sebep=ölçülemiyor (hedef = başlangıç) son_dolu_ay=2026-10 "
            "agirlik=yok sorumlu=Ada Deneme")
        # K4 ve K3: 2026-09'un penceresi kapandı (2026-10-10), kesime kadar değer yok → %0 sayılır (ef27c77)
        self.assertEqual(
            _satir(c, "- Satış / O1 / %s: hedef=" % K4_BASLIK),
            "- Satış / O1 / %s: hedef=100 baslangic=0 su_an=— kalan=— birim=adet kural=sum "
            "yuzde=0 std=0 yillik=0 durum=Veri Bekleniyor sebep=veri yok, %%0 sayıldı son_dolu_ay=yok "
            "agirlik=yok sorumlu=yok" % K4_BASLIK)
        self.assertEqual(
            _satir(c, "- Satış / O1 / %s: hedef=" % K3_BASLIK),
            "- Satış / O1 / %s: hedef=10 baslangic=0 su_an=— kalan=— birim=adet kural=last "
            "yuzde=0 std=0 yillik=0 durum=Veri Bekleniyor sebep=veri yok, %%0 sayıldı son_dolu_ay=yok "
            "agirlik=yok sorumlu=Deniz Örnek" % K3_BASLIK)
        k5 = _satir(c, "- Satış / O1 / %s: hedef=" % K5_BASLIK)
        self.assertEqual(
            k5, "- Satış / O1 / %s: hedef=100 baslangic=0 su_an=0 kalan=100 birim=adet kural=sum "
            "yuzde=0 std=0 yillik=0 durum=Başlamadı son_dolu_ay=2026-10 agirlik=yok sorumlu=Deniz Örnek"
            % K5_BASLIK)
        self.assertNotIn("—", k5)
        self.assertNotIn("not=", k5)

    def test_kr_baslangicin_gerisinde_notu(self):
        ek = [("s9", "os", "Satış geri giden deneme", 90.0, 0.0, 99.5, "puan", "avg", None, "u1"),
              ("s10", "os", "Satış ilerleyen deneme", 50.0, 0.0, 100.0, "puan", "avg", None, "u1")]
        aylik = [("s9", "2026-09", 81.4), ("s10", "2026-09", 75.0)]
        kod, c = _kos(["kr", "--donem", "p-2026-fy"], _okr_baglantisi(ek_krlar=ek, ek_aylik=aylik))
        self.assertEqual(kod, 0)
        geri = _satir(c, "- Satış / O1 / Satış geri giden deneme: hedef=")
        self.assertIn(": hedef=99.5 baslangic=90 su_an=81.4 ", geri)
        self.assertIn(" yuzde=0 ", geri)
        self.assertTrue(geri.endswith(" ilerleme_notu=%s" % okr_veri.GERIDE_NOTU))
        self.assertEqual(okr_veri.GERIDE_NOTU, "şu an başlangıcın gerisinde; yüzde 0'a kırpılır")
        self.assertNotIn("ilerleme_notu", _satir(c, "- Satış / O1 / Satış ilerleyen deneme: hedef="))

    def test_kr_oran_notu(self):
        ek = [("s7", "os", "Satış puan deneme", 0.0, 0.0, 10.0, "puan", "avg", None, "u1"),
              ("s8", "os", "Satış boşluklu oran deneme", 0.0, 0.0, 50.0, " % ", "avg", None, "u1")]
        aylik = [("s7", "2026-09", 4.0), ("s8", "2026-09", 20.0)]
        kod, c = _kos(["kr", "--donem", "p-2026-fy"], _okr_baglantisi(ek_krlar=ek, ek_aylik=aylik))
        self.assertEqual(kod, 0)
        self.assertTrue(_satir(c, "- Satış / O1 / %s: hedef=" % KR2_BASLIK).endswith(" oran_notu=evet"))
        self.assertTrue(
            _satir(c, "- Satış / O1 / Satış boşluklu oran deneme: hedef=").endswith(" oran_notu=evet"))
        self.assertNotIn("oran_notu", _satir(c, "- Satış / O1 / Satış puan deneme: hedef="))
        self.assertNotIn("oran_notu", _satir(c, "- Satış / O1 / Satış KR bir deneme cirosu: hedef="))
        self.assertIn("oran_notu=aylık oranların ortalaması; ayların hacmi farklıysa gerçek orandan sapabilir",
                      c.splitlines())
        self.assertEqual(okr_veri.ORAN_NOTU,
                         "aylık oranların ortalaması; ayların hacmi farklıysa gerçek orandan sapabilir")

    def test_oran_kr_mi(self):
        self.assertTrue(okr_veri.oran_kr_mi({"rollup": "avg", "unit": "%"}))
        self.assertTrue(okr_veri.oran_kr_mi({"rollup": "avg", "unit": " % "}))
        self.assertFalse(okr_veri.oran_kr_mi({"rollup": "avg", "unit": "puan"}))
        self.assertFalse(okr_veri.oran_kr_mi({"rollup": "sum", "unit": "%"}))
        self.assertFalse(okr_veri.oran_kr_mi({"rollup": "avg", "unit": None}))

    def test_kr_oran_kr_yoksa_kapsamda_not_yok(self):
        kod, c = _kos(["kr", "--donem", "p-2026-fy", "--bolum", "Finans"], _okr_baglantisi())
        self.assertEqual(kod, 0)
        self.assertIn("bolum=Finans", c.splitlines())
        self.assertFalse(any(s.startswith("oran_notu=") for s in c.splitlines()))
        self.assertNotIn("oran_notu", c)

    def test_kr_son_dolu_ay_ve_kalan(self):
        kod, c = _kos(["kr", "--donem", "p-2026-fy"], _okr_baglantisi())
        self.assertEqual(kod, 0)
        kr1 = _satir(c, "- Satış / O1 / Satış KR bir deneme cirosu: hedef=")
        self.assertIn(": hedef=1200 baslangic=0 su_an=200 kalan=1000 birim=TL kural=sum ", kr1)
        self.assertIn(" son_dolu_ay=2026-10 ", kr1)
        satirlar = c.splitlines()
        self.assertIn("son_dolu_ay=2026-10", satirlar)
        self.assertIn("kalan=hedef − şu an (betik hesabı)", satirlar)
        self.assertIn("kayit=3", satirlar)

    def test_kr_kapsam_son_dolu_ay_yok(self):
        kod, c = _kos(["kr", "--donem", "p-2026-fy"], _okr_baglantisi(kesimden_sonra=True))
        self.assertEqual(kod, 0)
        self.assertIn("son_dolu_ay=yok", c.splitlines())

    def test_kr_olculemeyenler_bolumu(self):
        kod, c = _kos(["kr", "--donem", "p-2026-fy"], _uc_kr_baglantisi())
        self.assertEqual(kod, 0)
        self.assertEqual(_alt_bolum(c, "## olculemeyenler"), [      # %0 sayılan K3/K4 yüzde taşır: burada yok
            "- Finans / O1 / Finans KR deneme: ölçülemiyor (hedef = başlangıç)",
        ])
        kod, c = _kos(["kr", "--donem", "p-2026-fy"], _uc_kr_baglantisi(), bugun="2026-10-05")
        self.assertEqual(_alt_bolum(c, "## olculemeyenler"), [      # pencere açık: K3/K4 veri bekliyor
            "- Finans / O1 / Finans KR deneme: ölçülemiyor (hedef = başlangıç)",
            "- Satış / O1 / %s: kesime kadar aylık veri yok" % K3_BASLIK,
            "- Satış / O1 / %s: kesime kadar aylık veri yok" % K4_BASLIK,
        ])
        kod, c = _kos(["kr", "--donem", "p-2026-fy", "--bolum", "Satış"], _okr_baglantisi())
        self.assertEqual(kod, 0)
        self.assertEqual(_alt_bolum(c, "## olculemeyenler"), ["- yok"])

    def test_kr_bolum_filtresi(self):
        kod, c = _kos(["kr", "--donem", "p-2026-fy", "--bolum", "Satış"], _uc_kr_baglantisi())
        self.assertEqual(kod, 0)
        self.assertNotIn("Finans", c)
        self.assertIn("kayit=5", c.splitlines())
        self.assertEqual(len([s for s in c.splitlines() if s.startswith("- Satış / ") and ": hedef=" in s]), 5)

    def test_kr_aralik_bayraklari_dogrulanir(self):
        for komut in ("kr", "eksik-veri"):
            with self.subTest(komut=komut), redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as e:
                _kos([komut, "--bitis", "2026-09-01"], _okr_baglantisi())
            self.assertEqual(e.exception.code, 2)


class EksikVeriKomutuTesti(unittest.TestCase):
    BASLIKLAR = ("## hic aylik verisi yok", "## kesime kadar verisi yok", "## son tamamlanan ayda verisi yok")

    def test_eksik_veri_uc_grup(self):
        k6 = [("s6", "os", K6_BASLIK, 0.0, 0.0, 100.0, "adet", "sum", 20.0, "u1")]
        kod, c = _kos(["eksik-veri", "--donem", "p-2026-fy"],
                      _uc_kr_baglantisi(ek_krlar=k6, ek_aylik=[("s6", "2026-09", 10.0)]))
        self.assertEqual(kod, 0)
        self.assertTrue(c.startswith("## kapsam\n"))
        hic, kesime, son_ay = (_alt_bolum(c, b) for b in self.BASLIKLAR)
        # K3, K4: 2026-09'un penceresi kapandı → %0 sayılır, satırda işaretli (ef27c77)
        self.assertEqual(hic, ["- Satış / O1 / %s: kural=last son_dolu_ay=yok sorumlu=Deniz Örnek "
                               "not=veri yok, %%0 sayıldı" % K3_BASLIK])
        self.assertEqual(kesime, ["- Satış / O1 / %s: kural=sum son_dolu_ay=yok sorumlu=yok "
                                  "not=veri yok, %%0 sayıldı" % K4_BASLIK])
        self.assertEqual(son_ay,
                         ["- Satış / O1 / %s: kural=sum son_dolu_ay=2026-09 sorumlu=Deniz Örnek" % K6_BASLIK])
        satirlar = c.splitlines()
        for s in ("hic=1", "kesime_kadar=1", "son_ay=1", "kayit=3"):
            self.assertIn(s, satirlar)

    def test_eksik_veri_bos(self):
        kod, c = _kos(["eksik-veri", "--donem", "p-2026-fy"], _okr_baglantisi())
        self.assertEqual(kod, 0)
        for b in self.BASLIKLAR:
            with self.subTest(baslik=b):
                self.assertEqual(_alt_bolum(c, b), ["- yok"])
        for s in ("hic=0", "kesime_kadar=0", "son_ay=0", "kayit=0"):
            self.assertIn(s, c.splitlines())

    def test_eksik_veri_kapali_donem_son_aya_bakmaz(self):
        # Varsayılan aralık iki dönemi birleştirir; p-2025-fy KR'ının dönemi 2026-10'u içermez (Review Focus 2).
        kod, c = _kos(["eksik-veri"], _okr_baglantisi())
        self.assertEqual(kod, 0)
        self.assertEqual(_alt_bolum(c, "## son tamamlanan ayda verisi yok"), ["- yok"])

    def test_load_tree_tasiyici_alanlar(self):
        b = _okr_baglantisi(ek_krlar=[("s6", "os", K6_BASLIK, 0.0, 0.0, 100.0, "adet", "sum", None, "u1")],
                            ek_aylik=[("s6", "2026-10", 1.0), ("s6", "2026-09", 2.0)])
        rows = okr_veri.tablolari_oku(b)
        _, depts = okr_veri.okr_hesap.load_tree(rows, ["b"], "2026-11-13")
        krlar = {k["id"]: k for d in depts for o in d["objectives"] for k in o["krs"]}
        self.assertEqual(krlar["s6"]["filled_months"], ["2026-09", "2026-10"])
        self.assertEqual(krlar["s6"]["period_months"][0], "2026-09")
        self.assertEqual(len(krlar["s6"]["period_months"]), 12)


# İlk değerlendirme ayı (Nove Performance 6de62f9). BUGUN 2026-11-13: son tamamlanan ay 2026-10, 2026-11'den
# başlayan KR dışarıda. Fikstür satırlarına `ceiling` ve `evaluation_from` eklenir (12 sütun).
DISARIDA_BASLIK = "Satış dışarıda deneme"
DISARIDA_SEBEP = "değerlendirme dışı (2026-11 sonunda başlar)"
SEVIYE_DISARIDA = ("yuzde=— std=yok yillik=— durum=Değerlendirme Dışı "
                   "sebep=değerlendirme dışı (KR'ların ilk değerlendirme ayı tamamlanmadı)")


def _disarida_baglantisi():
    """Satış O1'e veri girilmiş ama değerlendirmesi 2026-11 sonunda başlayan bir KR."""
    return _okr_baglantisi(
        ek_krlar=[("s11", "os", DISARIDA_BASLIK, 0.0, 0.0, 100.0, "adet", "last", None, "u1", False, "2026-11")],
        ek_aylik=[("s11", "2026-09", 50.0)])


def _satis_hepsi_disarida():
    """Satış O1'in iki KR'ı da 2026-11'den değerlendirilir; Finans aynen kalır."""
    b = _okr_baglantisi()
    q = okr_veri.TABLO_SORGULARI["key_results"]
    b.imlec.sonuclar[q] = [x + (False, "2026-11") if x[1] == "os" else x for x in b.imlec.sonuclar[q]]
    return b


class DegerlendirmeDisiTesti(unittest.TestCase):
    def test_kapsam_hesap_surumu(self):
        _, c = _kos(["bolumler", "--donem", "p-2026-fy"], _okr_baglantisi())
        self.assertIn("hesap=Nove Performance 3f9ab7c", c.splitlines())

    def test_sema_yeni_sutun_izni(self):
        sorgular = dict(okr_veri.sema_sorgulari())
        self.assertIn("degerlendirme_ayi_izni", sorgular)
        self.assertIn("has_column_privilege(current_user, 'public.key_results', 'evaluation_from', 'SELECT')",
                      sorgular["degerlendirme_ayi_izni"])
        _, cikti = _kos(["sema"], _SahteBaglanti(_SahteImlec()))
        self.assertIn("- degerlendirme_ayi_izni:", cikti)

    def test_veri_var_ama_disarida_yuzdeyi_degistirmez(self):
        _, c = _kos(["objektifler", "--donem", "p-2026-fy", "--bolum", "satis"], _disarida_baglantisi())
        satir = _satir(c, "- Satış / O1 ")
        self.assertIn(" yuzde=82 std=82 yillik=40 durum=Beklenen std_kapsam=2/2 kr=3 ", satir)
        self.assertTrue(satir.endswith("en_dusuk_kr=%s (%%63, agirlik=yok)" % KR2_BASLIK))
        _, c = _kos(["bolumler", "--donem", "p-2026-fy", "--bolum", "satis"], _disarida_baglantisi())
        self.assertEqual(_satir(c, "- Satış:"),
                         "- Satış: yuzde=82 std=82 yillik=40 durum=Beklenen std_kapsam=2/2 objective=1 kr=3")
        _, c = _kos(["sirket", "--donem", "p-2026-fy"], _disarida_baglantisi())
        self.assertEqual(_satir(c, "- sirket:"), "- sirket: yuzde=82 std=82 yillik=40 durum=Beklenen std_kapsam=2/2")
        self.assertTrue(_satir(c, "- kr_dagilimi").startswith("- kr_dagilimi (n=2): "))

    def test_kr_satiri_degeri_gosterir_yuzdeyi_gostermez(self):
        _, c = _kos(["kr", "--donem", "p-2026-fy", "--bolum", "satis"], _disarida_baglantisi())
        self.assertEqual(
            _satir(c, "- Satış / O1 / %s: hedef=" % DISARIDA_BASLIK),
            "- Satış / O1 / %s: hedef=100 baslangic=0 su_an=50 kalan=50 birim=adet kural=last "
            "yuzde=— std=yok yillik=— durum=Değerlendirme Dışı sebep=%s son_dolu_ay=2026-09 agirlik=yok "
            "sorumlu=Deniz Örnek" % (DISARIDA_BASLIK, DISARIDA_SEBEP))
        self.assertEqual(_alt_bolum(c, "## olculemeyenler"),
                         ["- Satış / O1 / %s: %s" % (DISARIDA_BASLIK, DISARIDA_SEBEP)])

    def test_hepsi_disarida_seviye_sifir_degil(self):
        _, c = _kos(["bolumler", "--donem", "p-2026-fy", "--bolum", "satis"], _satis_hepsi_disarida())
        self.assertEqual(_satir(c, "- Satış:"), "- Satış: %s objective=1 kr=2" % SEVIYE_DISARIDA)
        _, c = _kos(["objektifler", "--donem", "p-2026-fy", "--bolum", "satis"], _satis_hepsi_disarida())
        self.assertIn(" agirlik=yok %s kr=2 " % SEVIYE_DISARIDA, _satir(c, "- Satış / O1 "))
        self.assertTrue(_satir(c, "- Satış / O1 ").endswith(" en_dusuk_kr=yok"))
        _, c = _kos(["sirket", "--donem", "p-2026-fy"], _satis_hepsi_disarida())
        self.assertIn("- gelisime_acik_kr=0 (%59 ve altı; Başlamadı dahil)", c.splitlines())
        self.assertTrue(_satir(c, "- objective_dagilimi").startswith("- objective_dagilimi (n=0): "))

    # --- inceleme düzeltmeleri: "Değerlendirme Dışı", "Veri Bekleniyor"dan önce gelir ---

    @staticmethod
    def _dkr(start, target, evaluable, measured=True):
        return {"start": start, "current": start, "target": target, "rollup": "last",
                "measured_by_cutoff": measured, "evaluable": evaluable, "std": None}

    def test_sebep_disaridaki_olculebilir_kr_veri_yok_demez(self):
        krs = [self._dkr(5, 5, True), self._dkr(0, 100, False, measured=False)]
        self.assertEqual(okr_veri._sebep(krs), okr_veri.OLCULEBILIR_YOK)
        krs = [self._dkr(5, 5, True), self._dkr(0, 100, True, measured=False)]
        self.assertEqual(okr_veri._sebep(krs), okr_veri.VERI_YOK)

    def test_kr_sayimi_disaridakini_ayri_sayar(self):
        krs = [self._dkr(0, 100, True, measured=False), self._dkr(5, 5, True),
               self._dkr(0, 100, False, measured=False), self._dkr(5, 5, False)]
        self.assertEqual(okr_veri._kr_sayimi(krs), (1, 1, 2))

    def test_objektif_ve_sirket_sayimi(self):
        _, c = _kos(["objektifler", "--donem", "p-2026-fy", "--bolum", "satis"], _disarida_baglantisi())
        self.assertIn(" kr=3 olculmeyen=0 sifir_sayilan=0 olculemeyen=0 degerlendirme_disi=1 ", _satir(c, "- Satış / O1 "))
        _, c = _kos(["sirket", "--donem", "p-2026-fy"], _disarida_baglantisi())
        self.assertEqual(_satir(c, "- sayim:"),
                         "- sayim: bolum=3 objective=2 kr=4 olculebilir=2 olculmeyen=0 sifir_sayilan=0 olculemeyen=1 "
                         "degerlendirme_disi=1 ozetten=0")

    def test_eksik_veri_disaridakini_listelemez(self):
        ek = [("s12", "os", "Satış dışarıda köprü deneme", 0.0, 0.0, 100.0, "adet", "sum", None, "u1", False,
               "2026-11"),
              ("s13", "os", "Satış dışarıda eksik ay deneme", 0.0, 0.0, 100.0, "adet", "sum", None, "u1", False,
               "2026-11"),
              ("s14", "os", "Satış dışarıda kesimden sonra deneme", 0.0, 0.0, 100.0, "adet", "sum", None, "u1",
               False, "2026-11")]
        aylik = [("s13", "2026-09", 1.0), ("s14", "2026-12", 1.0)]
        kod, c = _kos(["eksik-veri", "--donem", "p-2026-fy"], _okr_baglantisi(ek_krlar=ek, ek_aylik=aylik))
        self.assertEqual(kod, 0)
        for b in EksikVeriKomutuTesti.BASLIKLAR:
            with self.subTest(baslik=b):
                self.assertEqual(_alt_bolum(c, b), ["- yok"])
        for s in ("hic=0", "kesime_kadar=0", "son_ay=0", "degerlendirme_disi=3", "kayit=0"):
            self.assertIn(s, c.splitlines())
        _, c = _kos(["eksik-veri", "--donem", "p-2026-fy"], _okr_baglantisi())
        self.assertIn("degerlendirme_disi=0", c.splitlines())


# Vadesi gelen verisiz KR %0 (Nove Performance ef27c77; Bahadır Bey kararı, 2026-12-07). BUGUN 2026-11-13: veri
# giriş penceresi kapanan son ay 2026-10; dönem 2026-09'da başladığı için ilk ayı belirsiz KR'ın vadesi geldi.
SIFIR = "veri yok, %0 sayıldı"


class SifirSayilanTesti(unittest.TestCase):
    def test_kapsam_son_kapanan_ay(self):
        _, c = _kos(["bolumler", "--donem", "p-2026-fy"], _okr_baglantisi())
        self.assertIn("son_kapanan_ay=2026-10 (veri giriş penceresi kapanmış son ay; ilk değerlendirme ayı buna "
                      "kadar olup kesime kadar verisi olmayan ölçülebilir KR %0 sayılır)", c.splitlines())
        _, c = _kos(["bolumler", "--donem", "p-2026-fy"], _okr_baglantisi(), bugun="2026-11-10")
        self.assertTrue(any(s.startswith("son_kapanan_ay=2026-09 ") for s in c.splitlines()))

    def test_seviyeler_sifir(self):
        b = _okr_baglantisi(kesimden_sonra=True)
        _, c = _kos(["bolumler", "--donem", "p-2026-fy"], b)
        self.assertEqual(_satir(c, "- Satış:"),
                         "- Satış: yuzde=0 std=0 yillik=0 durum=Başlamadı std_kapsam=2/2 objective=1 kr=2")
        self.assertEqual(_satir(c, "- Finans:"),     # ölçülemeyen KR %0'a dönmez
                         "- Finans: yuzde=— std=yok yillik=— durum=— sebep=ölçülebilir KR yok objective=1 kr=1")
        _, c = _kos(["objektifler", "--donem", "p-2026-fy"], _okr_baglantisi(kesimden_sonra=True))
        satir = _satir(c, "- Satış / O1 ")
        self.assertIn(" yuzde=0 std=0 yillik=0 durum=Başlamadı std_kapsam=2/2 kr=2 olculmeyen=2 sifir_sayilan=2 "
                      "olculemeyen=0 ", satir)
        self.assertTrue(satir.endswith("en_dusuk_kr=Satış KR bir deneme cirosu (%%0, agirlik=yok, %s)" % SIFIR))
        _, c = _kos(["sirket", "--donem", "p-2026-fy"], _okr_baglantisi(kesimden_sonra=True))
        self.assertEqual(_satir(c, "- sirket:"), "- sirket: yuzde=0 std=0 yillik=0 durum=Başlamadı std_kapsam=2/2")
        self.assertEqual(_satir(c, "- sayim:"),
                         "- sayim: bolum=3 objective=2 kr=3 olculebilir=2 olculmeyen=2 sifir_sayilan=2 olculemeyen=1 "
                         "degerlendirme_disi=0 ozetten=0")
        self.assertTrue(_satir(c, "- kr_dagilimi").startswith("- kr_dagilimi (n=2): "))

    def test_agirlikli_ortalamaya_kendi_agirligiyla_girer(self):
        # Satış O1: k1 ağırlık 60, k2 40; k2'nin aylık satırı yok ve saklı özeti başlangıçta → %0
        b = _okr_baglantisi(agirliklar=(60.0, 40.0))
        q = okr_veri.TABLO_SORGULARI["monthly"]
        b.imlec.sonuclar[q] = [x for x in b.imlec.sonuclar[q] if x[0] != "k2"]
        _, c = _kos(["objektifler", "--donem", "p-2026-fy", "--bolum", "satis"], b)
        # k1 sum: 200/1200 yıllık 17, StD 200/(1200/12*2)=100 → ağırlıklı yıllık 17*0.6=10, StD 100*0.6=60
        self.assertIn(" yuzde=60 std=60 yillik=10 ", _satir(c, "- Satış / O1 "))
        self.assertIn(" sifir_sayilan=1 ", _satir(c, "- Satış / O1 "))

    def test_kopru_degerli_kr_notunu_korur(self):
        _, c = _kos(["kr", "--donem", "p-2026-fy", "--bolum", "satis"], _okr_baglantisi(kopru_k2=True))
        k2 = _satir(c, "- Satış / O1 / %s: hedef=" % KR2_BASLIK)
        self.assertIn(" su_an=60 ", k2)
        self.assertIn(" not=%s" % okr_veri.KOPRU_NOTU, k2)
        self.assertNotIn(SIFIR, k2)

    def test_eksik_veri_sifir_sayilani_isaretler(self):
        # işaretli satırlar: EksikVeriKomutuTesti.test_eksik_veri_uc_grup
        kod, c = _kos(["eksik-veri", "--donem", "p-2026-fy"], _uc_kr_baglantisi())
        self.assertEqual(kod, 0)
        self.assertEqual(c.count("not=" + SIFIR), 2)
        self.assertIn("sifir_sayilan=2", c.splitlines())
        # pencere açıkken aynı KR'lar listede, ama %0 sayılmadıkları için işaretsiz
        _, c = _kos(["eksik-veri", "--donem", "p-2026-fy"], _uc_kr_baglantisi(), bugun="2026-10-05")
        self.assertNotIn(SIFIR, c)
        self.assertIn("sifir_sayilan=0", c.splitlines())


class FiksturTesti(unittest.TestCase):
    def test_fikstur_adlari_uydurma(self):
        b = _uc_kr_baglantisi()
        adlar = {ad for _, ad in b.imlec.sonuclar[okr_veri.TABLO_SORGULARI["users"]]}
        self.assertEqual(adlar, {"Deniz Örnek", "Ada Deneme"})


class IzinDosyasiTesti(unittest.TestCase):
    YOL = KOK / "docs" / "okr-veri-izin.sql"

    def _ifadeler(self):
        govde = "\n".join(s for s in self.YOL.read_text(encoding="utf-8").splitlines()
                          if not s.strip().startswith("--"))
        return [i.strip() for i in govde.split(";") if i.strip()]

    def test_dosya_var_ve_ifadeler_dar(self):
        self.assertTrue(self.YOL.exists())
        ifadeler = self._ifadeler()
        self.assertEqual(len(ifadeler), 5)
        for i in ifadeler:
            with self.subTest(ifade=i[:40]):
                self.assertRegex(i, r"^(SELECT\b|GRANT SELECT ON public\.app_settings TO okr_okuyucu$|"
                                    r"CREATE POLICY okr_okuyucu_aralik ON public\.app_settings FOR SELECT "
                                    r"TO okr_okuyucu USING \(key = 'default_range_start'\)$)")
                self.assertIsNone(re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|REVOKE|TRUNCATE)\b", i, re.I))

    def test_anayasa_atfi_birebir(self):
        def duz(m):
            return re.sub(r"(?m)^-- ?", "", m).replace("\n", " ")

        def sade(m):
            return " ".join(m.split())

        dosya = sade(duz(self.YOL.read_text(encoding="utf-8")))
        anayasa = sade((KOK / "ANAYASA.md").read_text(encoding="utf-8"))
        claude = sade((KOK / "CLAUDE.md").read_text(encoding="utf-8"))
        alinti = "Prod veritabanına yazma yoktur: `INSERT`/`UPDATE`/`DELETE`, DDL ve migration yasak."
        self.assertIn(alinti, dosya)
        self.assertIn(alinti, anayasa)
        yasak = "Veri kaynaklarına, prod veritabanına yazma; DDL ya da migration"
        self.assertIn(yasak, dosya)
        self.assertIn(yasak, claude)


if __name__ == "__main__":
    unittest.main()
