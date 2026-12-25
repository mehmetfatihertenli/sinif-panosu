#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sınıf Panosu — masaüstü arka planı (Pardus ETAP Faz 1 / Faz 2 / Faz 3)

Panoyu tarayıcıda değil, masaüstü katmanında (duvar kağıdının yerinde) gösterir:
  - tüm pencerelerin altında durur, görev çubuğunda görünmez
  - oturum açılınca kendiliğinden başlar
  - panelleri (görev çubuğunu) örtmez, ekranın kullanılabilir alanını kaplar

Kayıt dosyası: ~/.local/share/sinif-panosu/durum.json
Yedekler:      ~/Belgeler (Documents) klasörüne yazılır

Kullanım:
  sinif-panosu            -> masaüstü arka planı olarak açılır
  sinif-panosu --pencere  -> deneme için normal pencerede açılır
"""
import base64
import collections
import json
import os
import re
import time
import subprocess
import sys
import threading
import urllib.request

import gi

try:  # dokunma alanını sınırlamak için (python3-gi-cairo)
    import cairo
    gi.require_foreign("cairo")
except (ImportError, AttributeError):
    cairo = None

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

WEBKIT_HATASI = None
for _surum in ("4.1", "4.0"):
    try:
        gi.require_version("WebKit2", _surum)
        from gi.repository import WebKit2  # noqa: E402
        break
    except (ValueError, ImportError) as _h:
        WEBKIT_HATASI = _h
else:
    WebKit2 = None

PROGRAM_DIZINI = os.environ.get("SINIF_PANOSU_PAKET") or os.path.dirname(os.path.abspath(__file__))
PAKET_SAYFA = os.path.join(PROGRAM_DIZINI, "index.html")
VERI_DIZINI = os.path.join(GLib.get_user_data_dir(), "sinif-panosu")
GUNCEL_DIZIN = os.path.join(VERI_DIZINI, "guncel")
DURUM_DOSYASI = os.path.join(VERI_DIZINI, "durum.json")
UYGULAMA_KIMLIGI = "tr.okul.SinifPanosu"
TUR_DOSYASI = os.path.join(VERI_DIZINI, "pencere_turu.txt")
PENCERE_TURLERI = (("normal", "Normal (önerilen)"), ("masaustu", "Masaüstü katmanı"), ("panel", "Panel"))


def pencere_turu_oku():
    """Pencere türü: normal = her zaman altta duran sıradan pencere (Cinnamon'da dokunmalar hep çalışır),
    masaustu = masaüstü katmanı (eski davranış), panel = alt katmandaki panel penceresi."""
    try:
        with open(TUR_DOSYASI, encoding="utf-8") as f:
            t = f.read().strip()
        if t in dict(PENCERE_TURLERI):
            return t
    except OSError:
        pass
    return "normal"


def yeniden_baslat():
    """Programı (güncel masaüstü programı varsa onunla) yeniden başlat."""
    args = sys.argv[1:]
    alt = os.path.join(GUNCEL_DIZIN, "sinif_panosu.py")
    if os.environ.get("SINIF_PANOSU_ALT") and os.path.exists(alt):
        os.execv(sys.executable, [sys.executable, alt] + args)
    os.execv(sys.executable, [sys.executable, os.path.join(PROGRAM_DIZINI, "sinif_panosu.py")] + args)


def surum_sayisi(s):
    try:
        return tuple(int(x) for x in str(s).strip().split(".")[:3])
    except ValueError:
        return (0,)


def paket_surumu():
    try:
        with open(os.path.join(PROGRAM_DIZINI, "surum.json"), encoding="utf-8") as f:
            return json.load(f).get("surum", "0")
    except (OSError, ValueError):
        return "0"


MGM_SERVIS = "https://servis.mgm.gov.tr/web/"
MGM_YOLLAR = re.compile(r"^(merkezler|merkezler/iller|merkezler/ililcesi|sondurumlar|tahminler/gunluk|tahminler/saatlik)(\?[^\s#]*)?$")


def guncel_python_calistir():
    """GitHub'dan inen daha yeni masaüstü programı varsa onu çalıştır.
    Yeni program hemen çökerse (bozuk indirme vb.) kenara alınır ve paketteki sürümle devam edilir."""
    if os.environ.get("SINIF_PANOSU_ALT"):
        return
    yol = os.path.join(GUNCEL_DIZIN, "sinif_panosu.py")
    try:
        with open(os.path.join(GUNCEL_DIZIN, "py_surum.txt"), encoding="utf-8") as f:
            py_surum = f.read().strip()
    except OSError:
        return
    if not os.path.exists(yol) or surum_sayisi(py_surum) <= surum_sayisi(paket_surumu()):
        return
    ortam = dict(os.environ, SINIF_PANOSU_ALT="1", SINIF_PANOSU_PAKET=PROGRAM_DIZINI)
    bas = time.time()
    try:
        kod = subprocess.call([sys.executable, yol] + sys.argv[1:], env=ortam)
    except OSError:
        kod = 1
    if kod == 0:
        sys.exit(0)
    if time.time() - bas < 30:
        print("Güncel masaüstü programı açılamadı, paketteki sürüm kullanılıyor.", file=sys.stderr)
        try:
            os.replace(yol, yol + ".bozuk")
        except OSError:
            pass
        return
    sys.exit(kod)


def sayfa_sec():
    """İnternetten indirilen sürüm paketle gelenden yeniyse onu aç."""
    try:
        with open(os.path.join(GUNCEL_DIZIN, "surum.txt"), encoding="utf-8") as f:
            indirilen = f.read().strip()
        yol = os.path.join(GUNCEL_DIZIN, "index.html")
        if os.path.exists(yol) and surum_sayisi(indirilen) > surum_sayisi(paket_surumu()):
            return yol
    except OSError:
        pass
    return PAKET_SAYFA


def duvar_kagidi():
    """Masaüstünün duvar kâğıdını bul: (file:// adresi, yerleşim seçeneği, renk)."""
    kaynak = Gio.SettingsSchemaSource.get_default()
    for sema, anahtar, secenek, renk in (
            ("org.cinnamon.desktop.background", "picture-uri", "picture-options", "primary-color"),
            ("org.gnome.desktop.background", "picture-uri", "picture-options", "primary-color"),
            ("org.mate.background", "picture-filename", "picture-options", "primary-color")):
        if kaynak is None or kaynak.lookup(sema, True) is None:
            continue
        try:
            ayar = Gio.Settings.new(sema)
            deger = ayar.get_string(anahtar)
            if deger and not deger.startswith("file://"):
                deger = GLib.filename_to_uri(deger, None)
            if deger:
                yol = GLib.filename_from_uri(deger)[0]
                if os.path.isfile(yol):
                    return deger, ayar.get_string(secenek), ayar.get_string(renk), (sema, ayar)
        except (GLib.Error, TypeError, ValueError):
            continue
    try:  # XFCE
        cikti = subprocess.run(["xfconf-query", "-c", "xfce4-desktop", "-l"], capture_output=True, text=True, timeout=3).stdout
        for anahtar in sorted(k for k in cikti.split() if k.endswith("last-image")):
            yol = subprocess.run(["xfconf-query", "-c", "xfce4-desktop", "-p", anahtar], capture_output=True, text=True, timeout=3).stdout.strip()
            if os.path.isfile(yol):
                return GLib.filename_to_uri(yol, None), "zoom", "#203040", None
    except (OSError, subprocess.SubprocessError):
        pass
    return None, "zoom", "#203040", None


def atomik_yaz(yol, metin):
    os.makedirs(os.path.dirname(yol), exist_ok=True)
    gecici = yol + ".tmp"
    with open(gecici, "w", encoding="utf-8") as f:
        f.write(metin)
        f.flush()
        os.fsync(f.fileno())
    os.replace(gecici, yol)


def belgeler_dizini():
    d = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOCUMENTS)
    if not d or not os.path.isdir(d):
        d = os.path.expanduser("~")
    return d


class PanoPenceresi(Gtk.ApplicationWindow):
    def __init__(self, uygulama, pencere_modu=False):
        super().__init__(application=uygulama, title="Sınıf Panosu")
        self.pencere_modu = pencere_modu
        self.tam_alan = True
        self.pano_genislik = None
        self.gizli = False
        self._hedef = None
        self._duzeltme = 0
        self._tani = collections.deque(maxlen=400)
        self.saydam = self._saydamlik()
        self._pencere_turu()
        self.web = self._web_gorunumu()
        self.add(self.web)
        # Sorun raporu için: pencereye ve sayfaya gelen dokunma/odak olaylarını kısa bir kayıtta tut
        self.connect("event", self._olay_kaydet, "pencere")
        self.web.connect("event", self._olay_kaydet, "sayfa")
        self.web.load_uri(GLib.filename_to_uri(sayfa_sec(), None))

        ekran = Gdk.Screen.get_default()
        ekran.connect("size-changed", lambda *_: self._ekran_degisti())
        ekran.connect("monitors-changed", lambda *_: self._ekran_degisti())
        ekran.connect("composited-changed", lambda *_: self._ekran_degisti())
        self._son_bolge = None
        if not self.pencere_modu:
            # Başka bir program (ör. gece ışığı) ekranı yenileyince dokunma bölgesi kaybolabiliyor
            # ya da masaüstü katmanındaki başka bir pencere panonun üstüne çıkabiliyor: düzenli denetle
            GLib.timeout_add_seconds(3, self._bekci)
        # Sayfa çökerse (ör. bellek yetmezliği) kendini yeniden yükle
        self.web.connect("web-process-terminated", lambda *_: GLib.timeout_add_seconds(2, self._yeniden_yukle))

    # ---- Saydamlık: duvar kâğıdı ve masaüstü simgeleri görünsün ---------------
    def _saydamlik(self):
        # Gerçek pencere saydamlığı akıllı tahtalarda iz bırakıyor ve sistemi yavaşlatıyor.
        # Bu yüzden varsayılan olarak duvar kâğıdının kendisi panonun arkasına çizilir.
        # Saydam pencere denemek için: SINIF_PANOSU_SAYDAM=1 sinif-panosu
        if os.environ.get("SINIF_PANOSU_SAYDAM") != "1":
            return False
        ekran = self.get_screen()
        gorsel = ekran.get_rgba_visual()
        if gorsel is not None and ekran.is_composited():
            self.set_visual(gorsel)
            self.set_app_paintable(True)
            self.connect("draw", self._temizle)
            return True
        return False

    @staticmethod
    def _temizle(_w, cr):
        cr.set_source_rgba(0, 0, 0, 0)
        cr.set_operator(0)  # cairo.OPERATOR_CLEAR
        cr.paint()
        cr.set_operator(2)  # cairo.OPERATOR_OVER
        return False

    def _masaustu_bilgisi(self):
        uri, secenek, renk, izleme = duvar_kagidi()
        if izleme is not None and not hasattr(self, "_zemin_izleme"):
            self._zemin_izleme = izleme[1]  # referansı tut, yoksa sinyal kaybolur
            self._zemin_izleme.connect("changed", lambda *_: self._zemin_degisti())
        ekran = Gdk.Display.get_default()
        monitor = ekran.get_primary_monitor() or ekran.get_monitor(0)
        geo, alan = monitor.get_geometry(), monitor.get_workarea()
        return {"saydam": self.saydam, "zemin": uri, "secenek": secenek, "renk": renk,
                "ekranG": geo.width, "ekranY": geo.height, "alanG": alan.width}

    def _zemin_degisti(self):
        self._calistir("SP.zeminGuncelle && SP.zeminGuncelle(" + json.dumps(self._masaustu_bilgisi()) + ");")

    # ---- Masaüstü katmanı ---------------------------------------------------
    def _pencere_turu(self):
        if self.pencere_modu:
            self.set_default_size(1366, 768)
            return
        self.tur = pencere_turu_oku()
        # Masaüstü katmanındaki pencereler Cinnamon'da başka bir program açılınca dokunmayı alamayabiliyor;
        # bu yüzden varsayılan olarak "her zaman altta" duran sıradan bir pencere kullanılır.
        self.set_type_hint({"masaustu": Gdk.WindowTypeHint.DESKTOP, "panel": Gdk.WindowTypeHint.DOCK}.get(self.tur, Gdk.WindowTypeHint.NORMAL))
        self.set_decorated(False)
        self.set_keep_below(True)
        self.set_accept_focus(True)
        self.set_focus_on_map(False)
        self.connect("button-press-event", self._odaklan)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.stick()
        self.connect("configure-event", lambda *_: GLib.timeout_add(200, self._konum_denetle) and False)
        # İlk bölge bilgisi gelene kadar pencere görünmesin (ekranı bir an duvar kâğıdıyla kaplamasın)
        self.connect("realize", lambda *_: self._gorunur_sekil(cairo.Region(cairo.RectangleInt(0, 0, 1, 1))) if self._sekil_var() else None)
        self._yerles()

    def _yerles(self):
        if self.pencere_modu:
            return
        alan, geo = self._kullanilabilir_alan()
        self._alan, self._geo = alan, geo
        if self.gizli:
            # Gizliyken pencere kapatılmaz (yeniden açınca donmasın diye), köşede 1 piksele iner
            x, y, g, h = alan.x + alan.width - 1, alan.y, 1, 1
        elif self.tam_alan or not self.pano_genislik or self._sekil_var():
            # Şekil desteği varsa pencere hep ekran boyundadır; görünen kısım pencere şekliyle belirlenir.
            # Böylece araç büyütülürken ya da etkinlik açılırken pencere yeniden boyutlanmaz, görüntü kaymaz.
            x, y, g, h = alan.x, alan.y, alan.width, alan.height
        else:
            # Normalde pencere yalnızca sağdaki pano sütunu kadardır; masaüstü simgeleri görünür
            g = max(300, min(alan.width, int(self.pano_genislik)))
            x, y, h = alan.x + alan.width - g, alan.y, alan.height
        self._hedef = (x, y, g, h)
        self._duzeltme = 0
        self.set_size_request(g, h)
        self.resize(g, h)
        self.move(x, y)
        if hasattr(self, "web"):
            self._calistir("SP.zeminKonum && SP.zeminKonum(%d, %d);" % (x - geo.x, y - geo.y))

    def _kullanilabilir_alan(self):
        """Görev çubuğu (alt panel) hariç alanı verir; panel hiçbir koşulda örtülmez.
        Oturum açılışında pano panelden önce başlayabilir ya da panel bir an kaybolabilir; o sırada
        çalışma alanı tüm ekran görünür. Pano tüm ekranı kaplarsa pencere yöneticisi onu tam ekran sayar
        ve alt paneli gizler. Bu yüzden son bilinen panel alanı kullanılır, o da yoksa pano ekrandan
        en az bir piksel kısa tutulur (tam ekran sayılmaz). Çalışma alanı düzelince bekçi yeniden yerleştirir."""
        ekran = Gdk.Display.get_default()
        monitor = ekran.get_primary_monitor() or ekran.get_monitor(0)
        geo, alan = monitor.get_geometry(), monitor.get_workarea()
        ham = (alan.x, alan.y, alan.width, alan.height)
        self._ham_alan = ham
        if alan.width < 200 or alan.height < 200:
            alan = geo
        tam_ekran = alan.width >= geo.width and alan.height >= geo.height
        anahtar = "%dx%d+%d+%d" % (geo.width, geo.height, geo.x, geo.y)
        if not tam_ekran:
            if self._son_alan_oku().get(anahtar) != [alan.x, alan.y, alan.width, alan.height]:
                self._son_alan_yaz(anahtar, [alan.x, alan.y, alan.width, alan.height])
            return alan, geo
        k = self._son_alan_oku().get(anahtar)
        r = Gdk.Rectangle()
        if k and len(k) == 4 and k[2] >= 200 and k[3] >= 200:
            r.x, r.y, r.width, r.height = k
        else:
            r.x, r.y, r.width, r.height = geo.x, geo.y, geo.width, geo.height - 1
        return r, geo

    def _son_alan_oku(self):
        if getattr(self, "_alan_bellek", None) is None:
            try:
                with open(os.path.join(VERI_DIZINI, "calisma-alani.json"), encoding="utf-8") as f:
                    self._alan_bellek = json.load(f) or {}
            except (OSError, ValueError):
                self._alan_bellek = {}
        return self._alan_bellek

    def _son_alan_yaz(self, anahtar, deger):
        self._son_alan_oku()[anahtar] = deger
        try:
            os.makedirs(VERI_DIZINI, exist_ok=True)
            atomik_yaz(os.path.join(VERI_DIZINI, "calisma-alani.json"), json.dumps(self._alan_bellek))
        except OSError:
            pass

    def _alan_degisti_mi(self):
        try:
            ekran = Gdk.Display.get_default()
            monitor = ekran.get_primary_monitor() or ekran.get_monitor(0)
            a, g = monitor.get_workarea(), monitor.get_geometry()
            simdi = (a.x, a.y, a.width, a.height)
            eski = getattr(self, "_ham_alan", None)
            geo = getattr(self, "_geo", None)
            return simdi != eski or geo is None or (g.x, g.y, g.width, g.height) != (geo.x, geo.y, geo.width, geo.height)
        except Exception:  # noqa: BLE001
            return False

    def _tam_ekrandan_cik(self):
        # Pencere yöneticisi panoyu tam ekrana aldıysa (alt panel gizlenir) geri al
        p = self.get_window()
        if p is not None and p.get_state() & Gdk.WindowState.FULLSCREEN:
            self.unfullscreen()

    def _odaklan(self, *_):
        # Klavyenin (ekran klavyesi dahil) panoya yazabilmesi için tıklanınca odağı al
        pencere = self.get_window()
        if pencere is not None and not self.has_toplevel_focus():
            try:
                pencere.focus(Gtk.get_current_event_time())
            except Exception:  # noqa: BLE001
                pass
        return False

    def _one_al(self, tam):
        """Etkinlikler, büyütülmüş araç ya da bir pencere açılınca pano açık programların önüne gelsin;
        kapanınca yine en alta insin."""
        if self.pencere_modu or getattr(self, "tur", "") == "masaustu":
            return
        if tam:
            self.set_keep_below(False)
            self.present_with_time(Gtk.get_current_event_time() or Gdk.CURRENT_TIME)
        else:
            self.set_keep_below(True)

    _KAYIT_TURLERI = None

    def _olay_kaydet(self, _w, olay, nereden):
        try:
            if PanoPenceresi._KAYIT_TURLERI is None:
                E = Gdk.EventType
                PanoPenceresi._KAYIT_TURLERI = {E.BUTTON_PRESS: "basma", E.BUTTON_RELEASE: "bırakma", E.TOUCH_BEGIN: "dokunma",
                                                E.TOUCH_END: "dokunma-bitti", E.FOCUS_CHANGE: "odak", E.MAP: "göster", E.UNMAP: "gizle",
                                                E.WINDOW_STATE: "durum", E.GRAB_BROKEN: "yakalama-koptu", E.VISIBILITY_NOTIFY: "görünürlük",
                                                E.TOUCH_CANCEL: "dokunma-iptal"}
            ad = PanoPenceresi._KAYIT_TURLERI.get(olay.type)
            if ad is None:
                return False
            ek = ""
            ok, x, y = olay.get_coords()
            if ok:
                ek += " x=%d y=%d" % (x, y)
            if olay.type == Gdk.EventType.FOCUS_CHANGE:
                ek += " içeri" if olay.focus_change.in_ else " dışarı"
            if olay.type == Gdk.EventType.WINDOW_STATE:
                ek += " " + str(olay.window_state.new_window_state)
            self._tani.append("%s %s %s%s" % (time.strftime("%H:%M:%S"), nereden, ad, ek))
        except Exception:  # noqa: BLE001
            pass
        return False

    def tani_raporu(self):
        """Pencerenin durumu ve üstündeki pencereler (sorun raporu için)."""
        satir = []
        try:
            p = self.get_window()
            satir.append("Sürüm: paket %s, çalışan dosya %s" % (paket_surumu(), os.path.abspath(__file__)))
            satir.append("Pencere türü: %s | gizli=%s tam=%s genişlik=%s" % (getattr(self, "tur", "?"), self.gizli, self.tam_alan, self.pano_genislik))
            satir.append("Konum: %s boyut: %s hedef: %s" % (self.get_position(), self.get_size(), self._hedef))
            satir.append("Odakta: %s | görünür: %s | durum: %s" % (self.has_toplevel_focus(), self.get_visible(), p.get_state() if p else None))
            satir.append("Masaüstü: %s %s" % (os.environ.get("XDG_CURRENT_DESKTOP"), os.environ.get("XDG_SESSION_TYPE")))
            b = self._son_bolge or {}
            satir.append("Dokunma bölgesi: tam=%s kutu sayısı=%s g=%s" % (b.get("tam"), len(b.get("kutular") or []), b.get("g")))
            yigin = self.get_screen().get_window_stack() or []
            sira = next((i for i, w in enumerate(yigin) if w == p), -1)
            satir.append("Pencere sırası: %d / %d (büyük sayı = üstte)" % (sira, len(yigin)))
            for w in yigin[sira + 1:] if sira >= 0 else []:
                c = w.get_frame_extents()
                bilgi = ""
                try:
                    gi.require_version("GdkX11", "3.0")
                    from gi.repository import GdkX11  # noqa: F401
                    xid = w.get_xid()
                    bilgi = subprocess.run(["xprop", "-id", str(xid), "WM_CLASS", "_NET_WM_WINDOW_TYPE", "_NET_WM_STATE"],
                                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3, universal_newlines=True).stdout
                    bilgi = " | ".join(x.split("=", 1)[-1].strip() for x in bilgi.splitlines())
                except Exception as h:  # noqa: BLE001
                    bilgi = str(h)
                satir.append("  üstteki pencere: %dx%d+%d+%d görünür=%s %s" % (c.width, c.height, c.x, c.y, w.is_visible(), bilgi))
        except Exception as h:  # noqa: BLE001
            satir.append("Pencere bilgisi alınamadı: %s" % h)
        satir.append("Son olaylar:")
        satir.extend(list(self._tani)[-120:])
        return "\n".join(satir)

    def _ekran_degisti(self):
        self._yerles()
        GLib.timeout_add(800, self._ekran_sonrasi)

    def _ekran_sonrasi(self):
        self._yerles()
        self._bolge_yenile()
        self._ustte_tut()
        self._calistir("SP.alanBildirZorla && SP.alanBildirZorla();")
        return False

    def _bolge_yenile(self):
        if self._son_bolge is not None:
            self._bolge(self._son_bolge)

    def _ustte_tut(self):
        """Masaüstü katmanında (simge penceresi vb.) panonun üstüne çıkan tam ekran pencere varsa panoyu öne al.
        Pano masaüstü türünde olduğu için normal programların önüne geçmez."""
        pencere = self.get_window()
        if pencere is None or self.gizli or not self.get_visible():
            return
        try:
            ekran = self.get_screen()
            yigin = ekran.get_window_stack() or []
            sira = next((i for i, w in enumerate(yigin) if w == pencere), -1)
            if sira < 0:
                return
            geo = getattr(self, "_geo", None)
            for w in yigin[sira + 1:]:
                if not w.is_visible():
                    continue
                c = w.get_frame_extents()
                if geo is not None and c.x <= geo.x and c.y <= geo.y and c.width >= geo.width and c.height >= geo.height:
                    pencere.raise_()
                    return
        except Exception as h:  # noqa: BLE001
            print("Pencere sırası denetlenemedi:", h, file=sys.stderr)

    def _bekci(self):
        if not self.pencere_modu and self._alan_degisti_mi():
            # Alt panel geldi/gitti ya da boyutu değişti: panoyu yeni alana yerleştir
            self._ekran_degisti()
            return True
        if not self.pencere_modu:
            self._tam_ekrandan_cik()
        if not self.gizli and self.get_visible():
            if self._hedef:
                x, y, g, h = self._hedef
                gx, gy = self.get_position()
                gg, _ = self.get_size()
                if abs(gx - x) > 2 or abs(gy - y) > 2 or abs(gg - g) > 2:
                    self._duzeltme = 0
                    self.resize(g, h)
                    self.move(x, y)
            self._bolge_yenile()
            self._ustte_tut()
        return True

    def _konum_denetle(self, *_):
        """Pencere yöneticisi pencereyi istenen yere koymadıysa (ekrandan taşma) düzelt."""
        if self.pencere_modu or not self._hedef:
            return False
        x, y, g, h = self._hedef
        gx, gy = self.get_position()
        gg, gh = self.get_size()
        if abs(gx - x) > 2 or abs(gy - y) > 2 or abs(gg - g) > 2:
            # Pencere yöneticisi ya da bir dokunma hareketi pencereyi kaydırdıysa yerine geri koy
            # (çok sık düzeltip pencere yöneticisiyle çekişmemek için saniyede en fazla birkaç kez)
            simdi = time.time()
            if simdi - getattr(self, "_son_duzeltme", 0) > 10:
                self._duzeltme = 0
            if self._duzeltme < 12:
                self._duzeltme += 1
                self._son_duzeltme = simdi
                self.resize(g, h)
                self.move(x, y)
        elif hasattr(self, "web") and hasattr(self, "_geo"):
            self._calistir("SP.zeminKonum && SP.zeminKonum(%d, %d);" % (gx - self._geo.x, gy - self._geo.y))
        return False

    def _yeniden_yukle(self):
        self.web.reload()
        return False

    # ---- Web görünümü -------------------------------------------------------
    def _web_gorunumu(self):
        icerik = WebKit2.UserContentManager()
        icerik.register_script_message_handler("pano")
        icerik.connect("script-message-received::pano", self._mesaj)

        if not self.pencere_modu:
            icerik.add_script(WebKit2.UserScript(
                "window.__MASAUSTU__ = " + json.dumps(self._masaustu_bilgisi()) + ";",
                WebKit2.UserContentInjectedFrames.TOP_FRAME, WebKit2.UserScriptInjectionTime.START, None, None))

        # Kayıtlı panoyu sayfa betikleri çalışmadan önce sayfaya ver
        if os.path.isfile(DURUM_DOSYASI):
            try:
                with open(DURUM_DOSYASI, encoding="utf-8") as f:
                    kayit = json.load(f)
                betik = "window.__PANO_DURUM__ = " + json.dumps(kayit, ensure_ascii=True) + ";"
                icerik.add_script(WebKit2.UserScript(
                    betik, WebKit2.UserContentInjectedFrames.TOP_FRAME,
                    WebKit2.UserScriptInjectionTime.START, None, None))
            except (OSError, ValueError) as h:
                print("Kayıt okunamadı:", h, file=sys.stderr)

        veri = WebKit2.WebsiteDataManager(
            base_data_directory=os.path.join(VERI_DIZINI, "web"),
            base_cache_directory=os.path.join(GLib.get_user_cache_dir(), "sinif-panosu"))
        baglam = WebKit2.WebContext.new_with_website_data_manager(veri)
        web = WebKit2.WebView(web_context=baglam, user_content_manager=icerik)
        if self.saydam:
            web.set_background_color(Gdk.RGBA(0, 0, 0, 0))

        a = web.get_settings()
        a.set_enable_javascript(True)
        a.set_allow_file_access_from_file_urls(True)
        a.set_media_playback_requires_user_gesture(False)
        for ad, deger in (("enable-media-stream", True), ("enable-mediasource", True),
                          ("enable-webaudio", True), ("enable-developer-extras", "--gelistirici" in sys.argv),
                          ("enable-back-forward-navigation-gestures", False),
                          ("enable-write-console-messages-to-stdout", "--gelistirici" in sys.argv)):
            try:
                a.set_property(ad, deger)
            except TypeError:
                pass
        # Eski Faz 1 ekran kartlarında boş ekranı önlemek için GPU hızlandırmasını kapat
        if os.environ.get("SINIF_PANOSU_GPU") != "1":
            try:
                a.set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.NEVER)
            except (AttributeError, TypeError):
                pass

        web.connect("permission-request", self._izin)
        web.connect("decide-policy", self._karar)
        web.connect("create", self._yeni_pencere)
        web.connect("context-menu", lambda *_: True)  # sağ tık menüsünü kapat
        return web

    def _izin(self, _web, istek):
        # Yalnızca mikrofon/kamera (gürültü ölçer, Güneş Sistemi) iznini ver
        if isinstance(istek, WebKit2.UserMediaPermissionRequest) or (
                hasattr(WebKit2, "DeviceInfoPermissionRequest") and isinstance(istek, WebKit2.DeviceInfoPermissionRequest)):
            istek.allow()
        else:
            istek.deny()
        return True

    def _pdf_ac(self, m):
        """Öğretmen mesajındaki PDF'yi geçici klasöre yazar ve sistemin PDF programında açar."""
        try:
            ham = base64.b64decode(str(m.get("veri") or ""), validate=True)
            if not ham.startswith(b"%PDF-") or len(ham) > 20 * 1048576:
                raise ValueError("geçersiz PDF")
            ad = re.sub(r"[^\w .()-]", " ", os.path.basename(str(m.get("ad") or "")))[:80].strip(" .")
            ad = re.sub(r"\.pdf$", "", ad, flags=re.I) or "Belge"
            dizin = os.path.join(GLib.get_user_cache_dir(), "sinif-panosu", "mesajlar")
            os.makedirs(dizin, mode=0o700, exist_ok=True)
            for eski in os.listdir(dizin):
                yol = os.path.join(dizin, eski)
                if eski.endswith(".pdf") and os.path.isfile(yol) and time.time() - os.path.getmtime(yol) > 7 * 86400:
                    os.remove(yol)
            yol = os.path.join(dizin, ad + ".pdf")
            with open(yol, "wb") as f:
                f.write(ham)
            Gio.AppInfo.launch_default_for_uri(GLib.filename_to_uri(yol, None), None)
        except (OSError, ValueError, GLib.Error) as h:
            self._bildir("⚠ PDF açılamadı: " + str(h))

    def _disarida_ac(self, adres):
        if adres and adres.startswith(("http://", "https://")):
            try:
                Gio.AppInfo.launch_default_for_uri(adres, None)
            except GLib.Error as h:
                print("Bağlantı açılamadı:", h, file=sys.stderr)

    def _yeni_pencere(self, _web, eylem):
        # window.open ve target=_blank bağlantıları varsayılan tarayıcıda açılır
        self._disarida_ac(eylem.get_request().get_uri())
        return None

    def _karar(self, _web, karar, tur):
        if tur == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            eylem = karar.get_navigation_action()
            adres = eylem.get_request().get_uri()
            if (eylem.get_navigation_type() == WebKit2.NavigationType.LINK_CLICKED
                    and adres.startswith(("http://", "https://"))):
                self._disarida_ac(adres)
                karar.ignore()
                return True
        return False

    # ---- Sayfadan gelen mesajlar (kayıt, dosya) ----------------------------
    def _mesaj(self, _icerik, sonuc):
        try:
            deger = sonuc.get_js_value() if hasattr(sonuc, "get_js_value") else sonuc
            m = json.loads(deger.to_string())
        except Exception as h:  # noqa: BLE001
            print("Mesaj okunamadı:", h, file=sys.stderr)
            return
        tur = m.get("tur")
        if tur == "kaydet":
            try:
                atomik_yaz(DURUM_DOSYASI, m.get("veri") or "{}")
            except OSError as h:
                print("Kayıt yazılamadı:", h, file=sys.stderr)
                self._bildir("⚠ Kayıt dosyası yazılamadı")
        elif tur == "dosya":
            ad = os.path.basename(m.get("ad") or "sinif-panosu.txt")
            yol = os.path.join(belgeler_dizini(), ad)
            try:
                atomik_yaz(yol, m.get("icerik") or "")
                self._bildir("⬇ Kaydedildi: " + yol)
            except OSError as h:
                self._bildir("⚠ Dosya yazılamadı: " + str(h))

        elif tur == "resim":
            try:
                ad = str(m.get("ad") or "")
                ham = base64.b64decode(str(m.get("veri") or ""), validate=True)
                if not re.match(r"^[a-z0-9-]+\.png$", ad) or not ham.startswith(b"\x89PNG") or len(ham) > 30 * 1048576:
                    raise ValueError("geçersiz resim")
                yol = os.path.join(belgeler_dizini(), ad)
                with open(yol, "wb") as f:
                    f.write(ham)
                self._bildir("⬇ Kaydedildi: " + yol)
            except (OSError, ValueError) as h:
                self._bildir("⚠ Resim kaydedilemedi: " + str(h))

        elif tur == "pdf":
            self._pdf_ac(m)

        elif tur == "bolge":
            if not self.pencere_modu:
                tam = bool(m.get("tam"))
                gen = m.get("genislik")
                if gen and m.get("g"):
                    gen = gen * self.get_allocated_width() / max(1.0, float(m["g"]))
                if tam != self.tam_alan or (gen and abs((self.pano_genislik or 0) - gen) > 4):
                    tam_degisti = tam != self.tam_alan
                    self.tam_alan, self.pano_genislik = tam, gen
                    self._yerles()
                    if tam_degisti:
                        self._one_al(tam)
                self._bolge(m)
        elif tur == "guncelle":
            adresler = [x for x in (m.get("adresler") or [m.get("adres") or ""]) if isinstance(x, str)]
            threading.Thread(target=self._guncelle, args=(adresler, m.get("surum") or ""), daemon=True).start()
        elif tur == "eposta":
            threading.Thread(target=self._eposta, args=(m,), daemon=True).start()
        elif tur == "tani":
            self._tani_gonder(str(m.get("metin") or ""))
        elif tur == "yetenek":
            self._calistir("window.SP && SP.kopruYetenek && SP.kopruYetenek(" + json.dumps({"hava": 1, "ek": 1, "oyun": 1, "disac": 1, "ekJson": 1, "paket": 1, "resim": 1, "pdf": 1, "py": paket_surumu()}) + ");")
        elif tur == "oyun_ac":
            adres = str(m.get("adres") or "")
            if adres.startswith("file://") and "/sinif-panosu/" in adres:
                OyunPenceresi(self, adres, str(m.get("baslik") or "Etkinlik"))
        elif tur == "tarayici_ac":
            self._tarayicida_ac(str(m.get("adres") or ""))
        elif tur == "paket_indir":
            threading.Thread(target=self._paket_indir, args=(m,), daemon=True).start()
        elif tur == "paket_ac":
            self._paket_ac()
        elif tur == "ek":
            threading.Thread(target=self._ek_indir, args=(m,), daemon=True).start()
        elif tur == "hava":
            threading.Thread(target=self._hava, args=(m.get("no"), str(m.get("yol") or "")), daemon=True).start()

    # ---- Dokunma bölgesi: panonun dışındaki dokunuşlar masaüstüne geçer ----
    def _bolge(self, m):
        self._son_bolge = m
        pencere = self.get_window()
        if pencere is None or cairo is None or self.gizli:
            return
        try:
            if m.get("tam") or not m.get("kutular"):
                # Tüm pencere dokunmayı alsın
                tum = cairo.RectangleInt(0, 0, max(1, self.get_allocated_width()), max(1, self.get_allocated_height()))
                pencere.input_shape_combine_region(cairo.Region(tum), 0, 0)
                self._gorunur_sekil(cairo.Region(tum))
                return
            k = self.get_allocated_width() / max(1.0, float(m.get("g") or 1))
            kutular = []
            for parca in m["kutular"]:
                x, y, w, h = [int(round(v * k)) for v in parca[:4]]
                yc = int(round((parca[4] if len(parca) > 4 else 0) * k))
                kutular.extend(self._yuvarlak(x, y, max(1, w), max(1, h), yc))
            pencere.input_shape_combine_region(cairo.Region(kutular), 0, 0)
            # Görünür şekil de aynı: araçların arasındaki boşluklarda pano çizilmez,
            # alttaki masaüstü simgeleri (klasörler) görünür ve kullanılabilir kalır
            self._gorunur_sekil(cairo.Region(kutular))
        except (TypeError, ValueError, AttributeError) as h:
            print("Dokunma bölgesi ayarlanamadı:", h, file=sys.stderr)

    def _sekil_var(self):
        return cairo is not None and os.environ.get("SINIF_PANOSU_SEKIL") != "0" and getattr(self, "_sekil_ok", True)

    def _gorunur_sekil(self, bolge):
        if not self._sekil_var():
            return
        try:
            self.shape_combine_region(bolge)
        except (TypeError, ValueError, AttributeError) as h:
            print("Pencere şekli ayarlanamadı, dar pencereye geçiliyor:", h, file=sys.stderr)
            self._sekil_ok = False
            self._yerles()

    @staticmethod
    def _yuvarlak(x, y, w, h, yc):
        """Köşeleri yuvarlatılmış dikdörtgeni yatay şeritlerden oluşan bölgeye çevirir."""
        yc = max(0, min(int(yc), w // 2, h // 2))
        if yc < 2:
            return [cairo.RectangleInt(x, y, w, h)]
        l = [cairo.RectangleInt(x, y + yc, w, h - 2 * yc)]
        for i in range(yc):
            d = yc - i - 0.5
            girinti = int(round(yc - (yc * yc - d * d) ** 0.5))
            l.append(cairo.RectangleInt(x + girinti, y + i, w - 2 * girinti, 1))
            l.append(cairo.RectangleInt(x + girinti, y + h - 1 - i, w - 2 * girinti, 1))
        return l

    # ---- Güncelleme: yeni sürüm kullanıcı klasörüne indirilir, yönetici izni gerekmez ----
    def _guncelle(self, adresler, surum):
        if isinstance(adresler, str):
            adresler = [adresler]
        son_hata = None
        for adres in adresler:  # okul ağı bir adresi engellerse sıradakini dene
            try:
                if not adres.startswith("https://"):
                    raise ValueError("Güvenli olmayan adres")
                if not adres.endswith("/"):
                    adres += "/"
                istek = urllib.request.Request(adres + "uygulama.html", headers={"User-Agent": "SinifPanosu", "Cache-Control": "no-cache"})
                with urllib.request.urlopen(istek, timeout=60) as c:
                    html = c.read().decode("utf-8")
                if "SP.baslat" not in html or len(html) < 10000:
                    raise ValueError("İndirilen dosya geçersiz")
                atomik_yaz(os.path.join(GUNCEL_DIZIN, "index.html"), html)
                atomik_yaz(os.path.join(GUNCEL_DIZIN, "surum.txt"), surum)
                yeni_py = self._python_indir(adres, surum)
                GLib.idle_add(self._guncellendi, surum, yeni_py)
                return
            except Exception as h:  # noqa: BLE001
                son_hata = h
                print("Güncelleme bu adresten alınamadı:", adres, h, file=sys.stderr)
        print("Güncelleme başarısız:", son_hata, file=sys.stderr)
        GLib.idle_add(self._bildir, "⚠ Güncelleme indirilemedi. İnternet bağlantısını ya da okulun internet filtresini kontrol edin.")

    def _hava(self, no, yol):
        """Meteoroloji Genel Müdürlüğü verisi: tarayıcı doğrudan alamadığı için masaüstü programı aracılık eder."""
        try:
            if not MGM_YOLLAR.match(yol):
                raise ValueError("İzin verilmeyen adres")
            istek = urllib.request.Request(MGM_SERVIS + yol, headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) SinifPanosu", "Accept": "application/json, text/plain, */*",
                "Origin": "https://www.mgm.gov.tr", "Referer": "https://www.mgm.gov.tr/"})
            with urllib.request.urlopen(istek, timeout=20) as c:
                metin = c.read().decode("utf-8")
            json.loads(metin)
            yanit = (True, metin)
        except Exception as h:  # noqa: BLE001
            yanit = (False, str(h))
        GLib.idle_add(self._calistir, "window.SP && SP.havaYanit && SP.havaYanit(" + json.dumps(no) + "," +
                      ("true" if yanit[0] else "false") + "," + json.dumps(yanit[1]) + ");")

    def tani_baslat(self):
        self._calistir("window.SP && SP.taniTopla ? SP.taniTopla() : window.webkit.messageHandlers.pano.postMessage(JSON.stringify({tur:'tani',metin:'(sayfa yanıt vermedi)'}));")
        self._tani_zaman = GLib.timeout_add_seconds(4, lambda: (self._tani_gonder("(sayfa 4 sn içinde yanıt vermedi)"), False)[1])

    def _tani_gonder(self, sayfa):
        if getattr(self, "_tani_zaman", None):
            GLib.source_remove(self._tani_zaman)
            self._tani_zaman = None
        elif sayfa.startswith("(sayfa 4 sn"):
            return
        metin = "=== MASAÜSTÜ PROGRAMI ===\n" + self.tani_raporu() + "\n\n=== SAYFA ===\n" + sayfa
        yol = os.path.join(belgeler_dizini(), "sinif-panosu-sorun-raporu.txt")
        try:
            atomik_yaz(yol, metin)
        except OSError:
            yol = ""
        self._calistir("window.SP && SP.taniGonder && SP.taniGonder(" + json.dumps(metin) + "," + json.dumps(yol) + ");")

    def _tarayicida_ac(self, adres):
        """Kamerayla el tanıyan etkinlikleri (MediaPipe) sistem tarayıcısında açar: gömülü WebKit
        kamera görüntüsünü el tanımaya aktaramayabiliyor. Önce Chrome/Chromium, yoksa varsayılan tarayıcı."""
        def yanit(tamam, ne):
            self._calistir("window.SP && SP.tarayiciSonuc && SP.tarayiciSonuc(" + ("true" if tamam else "false") + "," + json.dumps(ne) + ");")
        try:
            yol = GLib.filename_from_uri(adres)[0] if adres.startswith("file://") else ""
        except GLib.Error:
            yol = ""
        izinli = [os.path.realpath(os.path.join(VERI_DIZINI, "ekler")), os.path.realpath(os.path.join(PROGRAM_DIZINI, "ekler"))]
        gercek = os.path.realpath(yol) if yol else ""
        if not gercek.endswith(".html") or not os.path.isfile(gercek) or not any(gercek.startswith(d + os.sep) for d in izinli):
            return yanit(False, "geçersiz dosya")
        uri = GLib.filename_to_uri(gercek, None)
        import shutil
        for ad in ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser"):
            yolu = shutil.which(ad)
            if yolu:
                try:
                    subprocess.Popen([yolu, "--app=" + uri, "--start-fullscreen", "--autoplay-policy=no-user-gesture-required"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    return yanit(True, ad)
                except OSError:
                    pass
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
            return yanit(True, "varsayilan")
        except GLib.Error as h:
            return yanit(False, str(h))

    def _ek_indir(self, m):
        """Büyük ek dosyaları (ör. 3B kodlama oyunu) bir kez indirip kullanıcı klasöründe saklar."""
        import hashlib
        no, ad, ozet = m.get("no"), os.path.basename(str(m.get("ad") or "")), str(m.get("ozet") or "")
        dizin = os.path.join(VERI_DIZINI, "ekler")
        yol = os.path.join(dizin, ad)

        def yanit(tamam, deger):
            GLib.idle_add(self._calistir, "window.SP && SP.ekYanit && SP.ekYanit(" + json.dumps(no) + "," + ("true" if tamam else "false") + "," + json.dumps(deger) + ");")
        try:
            if not ad.endswith((".html", ".json")) or not re.match(r"^[0-9a-f]{6,40}$", ozet):
                raise ValueError("geçersiz istek")
            for aday in (yol, os.path.join(PROGRAM_DIZINI, "ekler", ad)):
                if os.path.isfile(aday):
                    with open(aday, "rb") as f:
                        if hashlib.md5(f.read()).hexdigest().startswith(ozet):
                            return yanit(True, GLib.filename_to_uri(aday, None))
            son = None
            for adres in [a for a in (m.get("adresler") or []) if isinstance(a, str) and a.startswith("https://")]:
                try:
                    if not adres.endswith("/"):
                        adres += "/"
                    istek = urllib.request.Request(adres + ad, headers={"User-Agent": "SinifPanosu", "Cache-Control": "no-cache"})
                    with urllib.request.urlopen(istek, timeout=120) as c:
                        toplam = int(c.headers.get("Content-Length") or 0)
                        parca, veri, sonBildirim = [], 0, 0
                        while True:
                            b = c.read(262144)
                            if not b:
                                break
                            parca.append(b)
                            veri += len(b)
                            if toplam and veri - sonBildirim > 524288:
                                sonBildirim = veri
                                GLib.idle_add(self._calistir, "window.SP && SP.ekIlerleme && SP.ekIlerleme(%s, %.3f);" % (json.dumps(no), veri / float(toplam)))
                    icerik = b"".join(parca)
                    if not hashlib.md5(icerik).hexdigest().startswith(ozet):
                        raise ValueError("dosya eksik ya da farklı sürüm")
                    os.makedirs(dizin, exist_ok=True)
                    gecici = yol + ".tmp"
                    with open(gecici, "wb") as f:
                        f.write(icerik)
                    os.replace(gecici, yol)
                    return yanit(True, GLib.filename_to_uri(yol, None))
                except Exception as h:  # noqa: BLE001
                    son = h
            raise son or ValueError("adres yok")
        except Exception as h:  # noqa: BLE001
            yanit(False, str(h))

    # ---- Büyük güncelleme: .deb paketini İndirilenler klasörüne indirir, denetler ve kurulum penceresini açar ----
    PAKET_KONAK = ("github.com", "drive.google.com", "drive.usercontent.google.com")

    def _paket_indir(self, m):
        import hashlib
        from urllib.parse import urlsplit

        def sonuc(tamam, deger):
            GLib.idle_add(self._calistir, "window.SP && SP.paketSonuc && SP.paketSonuc(" + ("true" if tamam else "false") + "," + json.dumps(deger) + ");")
        if getattr(self, "paket_iniyor", False):
            return
        self.paket_iniyor = True
        gecici = None
        try:
            ad, ozet = str(m.get("ad") or ""), str(m.get("ozet") or "").lower()
            if not re.match(r"^sinif-panosu_[0-9.]+_all\.deb$", ad) or not re.match(r"^[0-9a-f]{64}$", ozet):
                raise ValueError("geçersiz paket bilgisi")
            dizin = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD) or os.path.expanduser("~")
            os.makedirs(dizin, exist_ok=True)
            yol = os.path.join(dizin, ad)

            def dosya_ozeti(y):
                h = hashlib.sha256()
                with open(y, "rb") as f:
                    for b in iter(lambda: f.read(1048576), b""):
                        h.update(b)
                return h.hexdigest()
            tamam = os.path.isfile(yol) and dosya_ozeti(yol) == ozet
            son = None
            for adres in [] if tamam else [a for a in (m.get("adresler") or []) if isinstance(a, str)]:
                try:
                    u = urlsplit(adres)
                    if u.scheme != "https" or u.hostname not in self.PAKET_KONAK:
                        raise ValueError("izin verilmeyen adres")
                    gecici = yol + ".indiriliyor"
                    h, alinan, bildirilen = hashlib.sha256(), 0, 0
                    istek = urllib.request.Request(adres, headers={"User-Agent": "SinifPanosu"})
                    with urllib.request.urlopen(istek, timeout=60) as c, open(gecici, "wb") as f:
                        toplam = int(c.headers.get("Content-Length") or 0)
                        while True:
                            b = c.read(262144)
                            if not b:
                                break
                            if not alinan and not b.startswith(b"!<arch>\n"):
                                raise ValueError("inen dosya .deb değil")
                            alinan += len(b)
                            if alinan > 400 * 1048576:
                                raise ValueError("dosya çok büyük")
                            f.write(b)
                            h.update(b)
                            if toplam and alinan - bildirilen > 524288:
                                bildirilen = alinan
                                GLib.idle_add(self._calistir, "window.SP && SP.paketIlerleme && SP.paketIlerleme(%.3f);" % min(1, alinan / float(toplam)))
                    if h.hexdigest() != ozet:
                        raise ValueError("dosya eksik ya da farklı")
                    os.replace(gecici, yol)
                    tamam = True
                    break
                except Exception as hata:  # noqa: BLE001
                    son = hata
                    print("Paket bu adresten alınamadı:", adres, hata, file=sys.stderr)
            if not tamam:
                raise son or ValueError("adres yok")
            self.paket_yolu = yol
            sonuc(True, yol)
            GLib.idle_add(self._paket_ac)
        except Exception as hata:  # noqa: BLE001
            sonuc(False, str(hata))
        finally:
            self.paket_iniyor = False
            if gecici and os.path.exists(gecici):
                try:
                    os.remove(gecici)
                except OSError:
                    pass

    def _paket_ac(self):
        """İndirilen paketi sistemin paket kurucusunda açar; açılamazsa klasörünü gösterir."""
        yol = getattr(self, "paket_yolu", None)
        if yol and os.path.isfile(yol):
            for hedef in (yol, os.path.dirname(yol)):
                try:
                    Gio.AppInfo.launch_default_for_uri(GLib.filename_to_uri(hedef, None), None)
                    break
                except GLib.Error as h:
                    print("Paket açılamadı:", h, file=sys.stderr)
        return False

    def _python_indir(self, adres, surum):
        """Masaüstü programının yeni sürümü (varsa) — bir dahaki açılışta kullanılır."""
        try:
            istek = urllib.request.Request(adres + "sinif_panosu.py", headers={"User-Agent": "SinifPanosu", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(istek, timeout=60) as c:
                kod = c.read().decode("utf-8")
            if "class PanoUygulamasi" not in kod or "def main" not in kod:
                raise ValueError("geçersiz dosya")
            compile(kod, "sinif_panosu.py", "exec")
            eski = None
            yol = os.path.join(GUNCEL_DIZIN, "sinif_panosu.py")
            try:
                with open(os.path.abspath(__file__), encoding="utf-8") as f:
                    eski = f.read()
            except OSError:
                pass
            atomik_yaz(yol, kod)
            atomik_yaz(os.path.join(GUNCEL_DIZIN, "py_surum.txt"), surum)
            return kod != eski
        except Exception as h:  # noqa: BLE001
            print("Masaüstü programı güncellenmedi:", h, file=sys.stderr)
        return False

    def _guncellendi(self, surum, yeni_py=False):
        self._bildir("✓ Sürüm " + surum + " kuruldu, pano yeniden açılıyor…")
        if yeni_py and not self.pencere_modu:
            # Masaüstü programı da değişti: değişikliklerin hemen geçerli olması için yeniden başlat
            GLib.timeout_add(1500, lambda: (yeniden_baslat(), False)[1])
            return False
        GLib.timeout_add(1500, lambda: (self.web.load_uri(GLib.filename_to_uri(sayfa_sec(), None)), False)[1])
        return False

    # ---- Geliştiriciye öneri: e-posta formu servisine gönderilir ----
    def _eposta(self, m):
        icerik = m.get("icerik") or {}
        try:
            if m.get("web3forms"):
                adres = "https://api.web3forms.com/submit"
                govde = dict(icerik, access_key=m["web3forms"], subject=icerik.get("_subject", "Sınıf Panosu"), from_name="Sınıf Panosu")
            else:
                adres = "https://formsubmit.co/ajax/" + (m.get("alici") or "")
                govde = dict(icerik, _template="table", _captcha="false")
            istek = urllib.request.Request(adres, data=json.dumps(govde).encode("utf-8"), method="POST",
                                           headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "SinifPanosu"})
            with urllib.request.urlopen(istek, timeout=30) as c:
                if c.status >= 300:
                    raise OSError("HTTP %d" % c.status)
            GLib.idle_add(self._bildir, "💌 Teşekkürler! Öneriniz geliştiriciye iletildi.")
        except Exception as h:  # noqa: BLE001
            print("Öneri gönderilemedi:", h, file=sys.stderr)
            kayit = json.dumps(m.get("kayit") or {})
            GLib.idle_add(self._calistir, "SP.oneriKuyrugaEkle && SP.oneriKuyrugaEkle(" + kayit + ");"
                          "SP.bildir('İnternet yok gibi görünüyor. Öneriniz kaydedildi, bağlantı gelince gönderilecek.');")

    def _calistir(self, betik):
        try:
            self.web.evaluate_javascript(betik, -1, None, None, None, None, None)
        except (AttributeError, TypeError):
            self.web.run_javascript(betik, None, None, None)
        return False

    def _bildir(self, metin):
        self._calistir("window.SP && SP.bildir(" + json.dumps(metin) + ");")
        return False


class OyunPenceresi(Gtk.Window):
    """3B oyunlar için ayrı, tam ekran pencere. Ana pano eski tahtalarda kararlı kalsın diye ekran kartı
    hızlandırması olmadan çalışır; bu pencere ise oyunun akıcı olması için ekran kartını kullanır."""

    def __init__(self, pano, adres, baslik):
        super().__init__(title=baslik)
        self.pano = pano
        self.set_icon_name("sinif-panosu")
        self.set_keep_above(True)
        self.set_decorated(False)
        katman = Gtk.Overlay()
        self.add(katman)
        icerik = WebKit2.UserContentManager()
        baglam = pano.web.get_context() if hasattr(pano, "web") else None
        web = WebKit2.WebView(web_context=baglam, user_content_manager=icerik) if baglam else WebKit2.WebView()
        a = web.get_settings()
        a.set_enable_javascript(True)
        a.set_allow_file_access_from_file_urls(True)
        for ad, deger in (("enable-webgl", True), ("enable-webaudio", True), ("enable-back-forward-navigation-gestures", False),
                          ("enable-media-stream", True), ("enable-mediasource", True)):
            try:
                a.set_property(ad, deger)
            except TypeError:
                pass
        # Kamerayla çalışan etkinlikler (ör. Güneş Sistemi) bu pencerede de kamera izni alabilsin
        web.connect("permission-request", pano._izin)
        if os.environ.get("SINIF_PANOSU_OYUN_GPU") != "0":
            try:
                a.set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.ALWAYS)
            except (AttributeError, TypeError):
                pass
        web.connect("context-menu", lambda *_: True)
        katman.add(web)
        kapat = Gtk.Button(label="✕  Panoya dön")
        kapat.set_halign(Gtk.Align.CENTER)
        kapat.set_valign(Gtk.Align.START)
        kapat.set_margin_top(6)
        kapat.get_style_context().add_class("oyun-kapat")
        saglayici = Gtk.CssProvider()
        saglayici.load_from_data(b".oyun-kapat { background: rgba(220,38,38,.92); color: #fff; font-weight: bold; font-size: 15px;"
                                 b" border-radius: 20px; padding: 6px 18px; border: none; box-shadow: 0 2px 8px rgba(0,0,0,.35); }")
        kapat.get_style_context().add_provider(saglayici, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        kapat.connect("clicked", lambda *_: self.destroy())
        katman.add_overlay(kapat)
        self.connect("key-press-event", lambda _w, o: (self.destroy(), True)[1] if o.keyval == Gdk.KEY_Escape else False)
        self.connect("destroy", lambda *_: pano._calistir("window.SP && SP.oyunKapandi && SP.oyunKapandi();"))
        ekran = Gdk.Display.get_default()
        monitor = ekran.get_primary_monitor() or ekran.get_monitor(0)
        geo = monitor.get_geometry()
        self.move(geo.x, geo.y)
        self.set_default_size(geo.width, geo.height)
        self.show_all()
        self.fullscreen()
        self.present()
        web.load_uri(adres)


class PanoUygulamasi(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=UYGULAMA_KIMLIGI, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.pencere = None
        self.pencere_modu = False

    def do_command_line(self, komut):
        self.pencere_modu = "--pencere" in komut.get_arguments()[1:]
        self.activate()
        return 0

    def do_activate(self):
        if WebKit2 is None:
            d = Gtk.MessageDialog(message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE,
                                  text="Sınıf Panosu için WebKitGTK gerekli")
            d.format_secondary_text("Terminalde şu komutla kurun:\n\nsudo apt install gir1.2-webkit2-4.1\n\n"
                                    "(Eski Pardus sürümlerinde: gir1.2-webkit2-4.0)\n\nAyrıntı: %s" % WEBKIT_HATASI)
            d.run()
            d.destroy()
            return
        if self.pencere is None:
            self.pencere = PanoPenceresi(self, self.pencere_modu)
            self.hold()  # pencere gizlenince de uygulama tepside çalışmaya devam etsin
            self.tepsi = TepsiSimgesi(self)
        self.pencere.show_all()
        self.pencere.present()
        if self.pencere.gizli:
            self.goster(True)

    # ---- Tepsi menüsünden çağrılanlar ----
    def gizle_goster(self, *_):
        if self.pencere is None:
            return
        self.goster(self.pencere.gizli)

    def goster(self, ac):
        p = self.pencere
        p.gizli = not ac
        if not p.get_visible():
            p.show_all()
        if ac:
            p.deiconify()  # "Masaüstünü göster" ile küçülmüşse geri getir
        p._calistir("document.body.classList.toggle('pano-gizli', %s); SP.alanBildirZorla && SP.alanBildirZorla();" % ("false" if ac else "true"))
        p._yerles()
        if p.gizli and cairo is not None and p.get_window() is not None:
            p.get_window().input_shape_combine_region(cairo.Region(cairo.RectangleInt(0, 0, 1, 1)), 0, 0)
        self.tepsi.guncelle()

    def sayfada(self, betik):
        if self.pencere is None:
            return
        if self.pencere.gizli or not self.pencere.get_visible():
            self.goster(True)
        self.pencere._calistir(betik)

    def yeniden_yukle(self, *_):
        if self.pencere is not None:
            self.pencere.web.load_uri(GLib.filename_to_uri(sayfa_sec(), None))


SIMGE = "/usr/share/icons/hicolor/scalable/apps/sinif-panosu.svg"


class TepsiSimgesi:
    """Alt paneldeki saatin yanında duran simge: panoyu aç/kapat, araçlar, yardım."""

    def __init__(self, uygulama):
        self.u = uygulama
        self.menu = Gtk.Menu()
        self.oge_goster = Gtk.MenuItem(label="Panoyu gizle")
        self.oge_goster.connect("activate", uygulama.gizle_goster)
        self.menu.append(self.oge_goster)
        self.menu.append(Gtk.SeparatorMenuItem())
        for etiket, betik in (("🎲  Etkinlikler ve oyunlar", "SP.etkinlikAc && SP.etkinlikAc();"),
                              ("＋  Araç ekle", "SP.panelAc && SP.panelAc('widget');"),
                              ("⚙  Ayarlar", "SP.panelAc && SP.panelAc('pano');"),
                              ("🔔  Zil saatleri", "SP.zilModal && SP.zilModal();"),
                              ("?  Nasıl kullanılır", "SP.yardim && SP.yardim();"),
                              ("💌  Geliştiriciye öneride bulun", "SP.oneriModal && SP.oneriModal();"),
                              ("⟳  Güncellemeleri denetle", "SP.guncelle && SP.guncelle(false);")):
            oge = Gtk.MenuItem(label=etiket)
            oge.connect("activate", lambda _o, b=betik: uygulama.sayfada(b))
            self.menu.append(oge)
        self.menu.append(Gtk.SeparatorMenuItem())
        yenile = Gtk.MenuItem(label="↻  Panoyu yeniden yükle")
        yenile.connect("activate", uygulama.yeniden_yukle)
        self.menu.append(yenile)
        rapor = Gtk.MenuItem(label="🩺  Sorun raporu gönder")
        rapor.connect("activate", lambda *_: uygulama.pencere and uygulama.pencere.tani_baslat())
        self.menu.append(rapor)
        bastan = Gtk.MenuItem(label="⟲  Programı yeniden başlat")
        bastan.connect("activate", lambda *_: yeniden_baslat())
        self.menu.append(bastan)
        tur_ogesi = Gtk.MenuItem(label="🖥  Pencere türü (düğmeler çalışmazsa)")
        alt = Gtk.Menu()
        grup = None
        simdiki = pencere_turu_oku()
        for kod, ad in PENCERE_TURLERI:
            oge = Gtk.RadioMenuItem.new_with_label_from_widget(grup, ad)
            grup = oge
            oge.set_active(kod == simdiki)
            oge.connect("toggled", lambda o, k=kod: o.get_active() and self._tur_sec(k))
            alt.append(oge)
        tur_ogesi.set_submenu(alt)
        self.menu.append(tur_ogesi)
        self.menu.show_all()
        self.simge = None
        simge_adi = SIMGE if os.path.exists(SIMGE) else "applications-education"
        try:  # Cinnamon / MATE / Xfce: XApp durum simgesi
            gi.require_version("XApp", "1.0")
            from gi.repository import XApp
            self.simge = XApp.StatusIcon()
            self.simge.set_icon_name(simge_adi)
            self.simge.set_tooltip_text("Sınıf Panosu — aç / kapat")
            self.simge.set_secondary_menu(self.menu)
            self.simge.connect("activate", lambda _s, dugme, _z: uygulama.gizle_goster() if dugme == 1 else None)
            self.tur = "xapp"
        except (ValueError, ImportError, AttributeError):
            self.simge = Gtk.StatusIcon()
            if os.path.exists(SIMGE):
                self.simge.set_from_file(SIMGE)
            else:
                self.simge.set_from_icon_name(simge_adi)
            self.simge.set_tooltip_text("Sınıf Panosu — aç / kapat")
            self.simge.connect("activate", uygulama.gizle_goster)
            self.simge.connect("popup-menu", lambda _s, dugme, zaman: self.menu.popup(None, None, None, None, dugme, zaman))
            self.simge.set_visible(True)
            self.tur = "gtk"

    def _tur_sec(self, kod):
        if kod == pencere_turu_oku():
            return
        try:
            os.makedirs(VERI_DIZINI, exist_ok=True)
            atomik_yaz(TUR_DOSYASI, kod)
        except OSError as h:
            print("Pencere türü kaydedilemedi:", h, file=sys.stderr)
            return
        GLib.timeout_add(300, lambda: (yeniden_baslat(), False)[1])

    def guncelle(self):
        gorunur = self.u.pencere is not None and not self.u.pencere.gizli
        self.oge_goster.set_label("Panoyu gizle" if gorunur else "Panoyu göster")


def main():
    guncel_python_calistir()
    return PanoUygulamasi().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
