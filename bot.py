import asyncio
import html
import json
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import requests
from telegram import Update
from telegram.error import RetryAfter
from telegram.ext import (Application, CommandHandler, ContextTypes,
                          MessageHandler, filters)

# ================= CONFIGURACIÓN =================
TOKEN = "9085297481:AAEci9HtP4fRXOGu-C6pe7A29EXYWaDv5DY"
ADMIN_ID = 7363132023
TU_YAPE = "925 912 101"

# Niveles: (descuento_desde_%, ID_del_grupo, ID_del_tema, título)
NIVELES = [
    (15, -1004350744200, None, "🟡 15% a 25%"),
    (26, -1004392384735, None, "🟠 26% a 45%"),
    (46, -1004456432525, None, "🔶 46% a 55%"),
    (56, -1004342973958, None, "🔥 56% a 79%"),
    (80, -1003876040617, None, "🚨 80% a 100%"),
]

TRIAL_DIAS = 7                 # días gratis al registrarse
INTERVALO_PRIORIDAD_MIN = 5    # cada cuántos minutos se revisan los productos de reventa (modo Cyber)
INTERVALO_GENERAL_MIN = 15     # cada cuántos minutos se revisa el resto
MAX_ALERTAS_CICLO = 60         # máximo de avisos por revisión (primero reventa y mayor descuento)
ERROR_PRECIO = 80              # desde este % se marca "posible error de precio"
PAUSA_ENTRE_CONSULTAS = 0.6    # segundos entre consultas a una misma tienda
PLANES = "1 mes: S/ 15\n3 meses: S/ 39\n6 meses: S/ 69\n1 año: S/ 120"

# Tiendas confirmadas que usan VTEX (misma forma de leer precios)
TIENDAS_VTEX = {
    "Promart": "https://www.promart.pe",
    "Oechsle": "https://www.oechsle.pe",
    "Plaza Vea": "https://www.plazavea.com.pe",
    "Wong": "https://www.wong.pe",
    "Metro": "https://www.metro.pe",
    "Shopstar": "https://www.shopstar.pe",
    "Coolbox": "https://www.coolbox.pe",
    "Estilos": "https://www.estilos.com.pe",
}

# Tiendas por probar. Al iniciar, el bot detecta solo si usan VTEX, Shopify o WooCommerce
# y activa las que respondan. También puedes sumar tiendas desde Telegram con /agregar.
CANDIDATAS = {
    "Columbia": ["https://www.columbia.com.pe", "https://www.columbiasportswear.com.pe",
                 "https://www.columbia.pe"],
    "iShop": ["https://pe.tiendasishop.com"],  # Shopify (confirmado en su sitio)
    "Mac Center": ["https://www.maccenter.com.pe", "https://www.maccenter.pe",
                   "https://maccenter.com.pe"],
    "Impacto": ["https://www.impacto.com.pe"],
    "Tai Loy": ["https://www.tailoy.com.pe"],
    "Carsa": ["https://www.carsa.pe"],
    "Juntoz": ["https://www.juntoz.com"],
    "Memory Kings": ["https://www.memorykings.pe"],
    "Infotec": ["https://www.infotec.com.pe"],
    "Sercoplus": ["https://www.sercoplus.com"],
    "Movistar": ["https://tienda.movistar.com.pe"],
    "Claro": ["https://tienda.claro.com.pe"],
    "Tottus": ["https://www.tottus.com.pe"],
    "Miniso": ["https://www.miniso.pe", "https://miniso.pe", "https://www.miniso.com.pe",
               "https://miniso.com.pe"],
    "Inkafarma": ["https://inkafarma.pe", "https://www.inkafarma.pe"],
    "Mifarma": ["https://mifarma.com.pe", "https://www.mifarma.com.pe"],
}

# Tiendas cuya página de búsqueda publica sus productos (JSON-LD). {q} se reemplaza por la búsqueda.
CANDIDATAS_PLANTILLA = {
    "Tottus": "https://www.tottus.com.pe/tottus-pe/search?Ntt={q}",
    "Sodimac": "https://www.sodimac.com.pe/sodimac-pe/search?Ntt={q}",
    "Nike": "https://www.nike.com.pe/search?q={q}",
    "Adidas": "https://www.adidas.pe/search?q={q}",
    "Aruma": "https://www.aruma.pe/search?q={q}",
}

# Productos de alta rotación para reventa: se revisan más seguido y se avisan primero
BUSQUEDAS_PRIORIDAD = [
    "iphone", "macbook", "ipad", "apple watch", "airpods", "laptop", "tablet",
    "samsung galaxy", "playstation", "nintendo switch",
    "reloj", "invicta", "versace", "casio", "g-shock",
    "jordan", "dunk", "air force", "new balance", "adidas samba",
    "ray-ban", "oakley", "lentes de sol",
]
# Resto de categorías
BUSQUEDAS = [
    "televisor", "celular", "audifonos", "consola", "monitor", "parlante",
    "refrigeradora", "lavadora", "cocina", "licuadora", "microondas", "colchon", "aspiradora",
    "zapatillas", "polo", "jean", "casaca", "perfume",
    "aceite", "leche", "arroz", "cerveza", "pañales",
]
RE_REVENTA = re.compile(
    r"iphone|macbook|ipad|airpods|apple watch|reloj|invicta|versace|casio|g-shock|seiko|citizen|"
    r"laptop|tablet|galaxy|playstation|ps5|nintendo|xbox|smartwatch|garmin|gopro|dji|"
    r"jordan|dunk|air force|new balance|samba|yeezy|retro|ray-ban|rayban|oakley|lentes|gafas",
    re.I)
# =================================================

# Si existe un archivo token.txt en la carpeta, se usa ese token en lugar del de arriba
if os.path.exists("token.txt"):
    with open("token.txt", encoding="utf-8") as f:
        _t = f.read().strip()
        if _t:
            TOKEN = _t

MIN_DESCUENTO = min(n[0] for n in NIVELES)
ARCHIVO_EXTRA = "tiendas_extra.json"
ARCHIVO_VIGILADOS = "vigilados.json"

# Productos que se vigilan en TODAS las tiendas, con un umbral de descuento propio.
# "palabras": todas deben aparecer en el nombre del producto. "busquedas": qué se busca en cada tienda.
VIGILADOS_INICIALES = [
    {"nombre": "Multistyler Gama Uniq Radiant 9 en 1",
     "busquedas": ["multistyler gama", "gama uniq radiant", "uniq radiant"],
     "palabras": ["gama", "radiant"],
     "min": 5},
]

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # oculta líneas que muestran el token
db = sqlite3.connect("datos.db", check_same_thread=False, isolation_level=None)
db.executescript("""
CREATE TABLE IF NOT EXISTS usuarios(id INTEGER PRIMARY KEY, nombre TEXT, vence REAL);
CREATE TABLE IF NOT EXISTS precios(tienda TEXT, sku TEXT, nombre TEXT, precio REAL, fecha REAL);
CREATE TABLE IF NOT EXISTS alertados(clave TEXT PRIMARY KEY, fecha REAL);
""")
try:
    db.execute("ALTER TABLE usuarios ADD COLUMN en_grupo INTEGER DEFAULT 0")
except sqlite3.OperationalError:
    pass  # la columna ya existe
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "es-PE,es;q=0.9",
}
HEADERS_BOT = {
    "User-Agent": "Mozilla/5.0 (compatible; OfertasBot/1.0; monitor de precios) AppleWebKit/537.36 "
                  "Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "es-PE,es;q=0.9",
}
HEADERS_WEB = {
    "User-Agent": HEADERS["User-Agent"],
    "Accept-Language": "es-PE,es;q=0.9",
}
DB_LOCK = threading.RLock()
LOCK_REVISAR = threading.Lock()


def nivel_de(desc):
    for n in sorted(NIVELES, key=lambda x: x[0], reverse=True):
        if desc >= n[0]:
            return n
    return None


def grupos_unicos():
    return sorted({n[1] for n in NIVELES if n[1]})


# ---------- LECTURA DE TIENDAS ----------
def leer_vtex(tienda, base, termino):
    r = requests.get(f"{base}/api/catalog_system/pub/products/search",
                     params={"ft": termino, "_from": 0, "_to": 49},
                     headers=HEADERS, timeout=20)
    r.raise_for_status()
    salida = []
    for p in r.json():
        try:
            item = p["items"][0]
            oferta = item["sellers"][0]["commertialOffer"]
            precio = float(oferta["Price"] or 0)
            if precio > 0 and oferta.get("AvailableQuantity", 0) > 0:
                salida.append({"tienda": tienda, "sku": item["itemId"],
                               "nombre": p["productName"], "precio": precio,
                               "lista": float(oferta.get("ListPrice") or 0),
                               "link": p.get("link", base)})
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return salida


def leer_shopify(tienda, base):
    """Tiendas Shopify: catálogo público con precio y precio anterior."""
    salida = []
    for pagina in range(1, 5):
        r = requests.get(f"{base}/products.json", params={"limit": 250, "page": pagina},
                         headers=HEADERS_BOT, timeout=25)
        r.raise_for_status()
        productos = r.json().get("products", [])
        for pr in productos:
            mejor = None
            for v in pr.get("variants", []):
                try:
                    if v.get("available") is False:
                        continue
                    precio = float(v["price"])
                    anterior = float(v.get("compare_at_price") or 0)
                except (KeyError, TypeError, ValueError):
                    continue
                if precio > 0 and (mejor is None or precio < mejor[0]):
                    mejor = (precio, anterior)
            if mejor:
                salida.append({"tienda": tienda, "sku": str(pr.get("id")), "nombre": pr.get("title", ""),
                               "precio": mejor[0], "lista": mejor[1],
                               "link": f"{base}/products/{pr.get('handle', '')}"})
        if len(productos) < 250:
            break
        time.sleep(0.5)
    return salida


def leer_woo(tienda, base):
    """Tiendas WooCommerce: API pública de la tienda."""
    salida = []
    for pagina in range(1, 6):
        r = requests.get(f"{base}/wp-json/wc/store/v1/products",
                         params={"per_page": 100, "page": pagina}, headers=HEADERS_BOT, timeout=25)
        r.raise_for_status()
        items = r.json()
        for it in items:
            try:
                pr = it["prices"]
                divisor = 10 ** int(pr.get("currency_minor_unit", 2))
                precio = float(pr["price"]) / divisor
                lista = float(pr.get("regular_price") or 0) / divisor
                if precio <= 0 or it.get("is_in_stock") is False:
                    continue
                salida.append({"tienda": tienda, "sku": str(it["id"]), "nombre": html.unescape(it["name"]),
                               "precio": precio, "lista": lista, "link": it["permalink"]})
            except (KeyError, TypeError, ValueError):
                continue
        if len(items) < 100:
            break
        time.sleep(0.5)
    return salida


def _items_jsonld(texto):
    """Devuelve los productos que la página declara en su JSON-LD (lista estándar schema.org)."""
    salida = []
    for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', texto, re.S):
        cuerpo = m.group(1).strip()
        if "&quot;" in cuerpo:
            cuerpo = html.unescape(cuerpo)
        try:
            datos = json.loads(cuerpo)
        except ValueError:
            continue
        pila = [datos]
        while pila:
            o = pila.pop()
            if isinstance(o, dict):
                if o.get("@type") == "ItemList":
                    salida.extend(o.get("itemListElement", []))
                pila.extend(o.values())
            elif isinstance(o, list):
                pila.extend(o)
    return salida


def _productos_ripley(texto):
    salida, vistos = [], set()
    for el in _items_jsonld(texto):
        try:
            it = el["item"]
            o = it["offers"]
            if isinstance(o, list):
                o = o[0]
            if "availability" in o and not str(o["availability"]).endswith("InStock"):
                continue
            precio = float(o["price"])
            lista = 0.0
            specs = o.get("priceSpecification", [])
            if isinstance(specs, dict):
                specs = [specs]
            for ps in specs:
                if str(ps.get("priceType", "")).endswith("ListPrice"):
                    lista = float(ps["price"])
            sku = it["url"].rstrip("/").split("/")[-1]
            if precio <= 0 or sku in vistos:
                continue
            vistos.add(sku)
            salida.append({"tienda": "Ripley", "sku": sku, "nombre": it["name"],
                           "precio": precio, "lista": lista,
                           "link": "https://simple.ripley.com.pe/search/" + quote(it["name"], safe="")})
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    return salida


def leer_ripley(termino):
    r = requests.get("https://simple.ripley.com.pe/search/" + quote(termino),
                     headers=HEADERS_WEB, timeout=25)
    r.raise_for_status()
    return _productos_ripley(r.text)


def _productos_falabella(texto):
    """Falabella publica 2 o 3 precios por producto: [tarjeta CMR, oferta, normal].
    Se usa el de oferta (público, sin tarjeta) como precio y el más alto como precio normal."""
    salida, vistos = [], set()
    for el in _items_jsonld(texto):
        try:
            it = el["item"]
            ofertas = it["offers"]
            if isinstance(ofertas, dict):
                ofertas = [ofertas]
            precios = sorted({float(x["price"]) for x in ofertas if float(x["price"]) > 0})
            if not precios:
                continue
            if len(precios) >= 3:
                precio, lista = precios[1], precios[-1]
            elif len(precios) == 2:
                precio, lista = precios[0], precios[1]
            else:
                precio, lista = precios[0], 0.0
            m = re.search(r"/product/(\d+)", it["url"])
            sku = m.group(1) if m else it["url"]
            if sku in vistos:
                continue
            vistos.add(sku)
            salida.append({"tienda": "Falabella", "sku": sku, "nombre": it["name"],
                           "precio": precio, "lista": lista, "link": it["url"]})
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    return salida


def leer_falabella(termino):
    r = requests.get("https://www.falabella.com.pe/falabella-pe/search",
                     params={"Ntt": termino}, headers=HEADERS_WEB, timeout=25)
    r.raise_for_status()
    return _productos_falabella(r.text)


def _productos_puma(texto):
    """Puma publica solo el precio actual: el descuento se detecta contra el historial propio."""
    salida, vistos = [], set()
    for el in _items_jsonld(texto):
        try:
            it = el["item"]
            o = it["offers"]
            if isinstance(o, list):
                o = o[0]
            precio = float(o["price"])
            url = it["url"]
            m = re.search(r"/(\d+)\.html\?color=(\w+)", url)
            sku = f"{m.group(1)}-{m.group(2)}" if m else url
            if precio <= 0 or sku in vistos:
                continue
            vistos.add(sku)
            salida.append({"tienda": "Puma", "sku": sku, "nombre": it["name"],
                           "precio": precio, "lista": 0.0, "link": url})
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    return salida


def leer_puma(termino):
    r = requests.get("https://pe.puma.com/search", params={"q": termino},
                     headers=HEADERS_WEB, timeout=25)
    r.raise_for_status()
    return _productos_puma(r.text)


def _productos_hiraoka(texto):
    salida, vistos = [], set()
    for b in re.split(r'<li class="item product product-item">', texto)[1:]:
        try:
            href = re.search(r'href="([^"]+)"', b).group(1)
            nombres = [html.unescape(re.sub(r"\s+", " ", x)).strip()
                       for x in re.findall(r'class="product-item-link"[^>]*>\s*(.*?)\s*</a>', b, re.S)]
            nombres = [x for x in nombres if x]
            precios = {}
            for monto, tipo in re.findall(r'data-price-amount="([\d.]+)"[^>]*?data-price-type="(\w+)"', b):
                precios[tipo] = float(monto)
            precio = precios.get("finalPrice", 0.0)
            lista = precios.get("oldPrice", 0.0)
            m = re.search(r'data-product-sku="([^"]+)"', b)
            sku = m.group(1) if m else href
            if precio <= 0 or not nombres or sku in vistos:
                continue
            vistos.add(sku)
            salida.append({"tienda": "Hiraoka", "sku": sku, "nombre": nombres[-1],
                           "precio": precio, "lista": lista, "link": href})
        except (AttributeError, KeyError, ValueError, IndexError):
            continue
    return salida


def leer_hiraoka(termino):
    r = requests.get("https://hiraoka.com.pe/catalogsearch/result/", params={"q": termino},
                     headers=HEADERS_WEB, timeout=25)
    r.raise_for_status()
    return _productos_hiraoka(r.text)


def _productos_jsonld(texto, tienda):
    """Lector genérico: cualquier página que publique su lista de productos en JSON-LD."""
    salida, vistos = [], set()
    for el in _items_jsonld(texto):
        try:
            it = el.get("item", el)
            o = it["offers"]
            ofertas = o if isinstance(o, list) else [o]
            if "availability" in ofertas[0] and not str(ofertas[0]["availability"]).endswith("InStock"):
                continue
            precios = sorted({float(x["price"]) for x in ofertas if float(x.get("price") or 0) > 0})
            if not precios:
                continue
            lista = 0.0
            for x in ofertas:
                specs = x.get("priceSpecification", [])
                if isinstance(specs, dict):
                    specs = [specs]
                for ps in specs:
                    if str(ps.get("priceType", "")).endswith("ListPrice"):
                        lista = float(ps["price"])
            if len(precios) >= 3:
                precio, anterior = precios[1], precios[-1]
            elif len(precios) == 2:
                precio, anterior = precios[0], precios[1]
            else:
                precio, anterior = precios[0], 0.0
            lista = lista or anterior
            url = it["url"]
            if url in vistos:
                continue
            vistos.add(url)
            salida.append({"tienda": tienda, "sku": url, "nombre": it["name"],
                           "precio": precio, "lista": lista, "link": url})
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            continue
    return salida


def leer_jsonld(tienda, plantilla, termino):
    r = requests.get(plantilla.replace("{q}", quote(termino)), headers=HEADERS_WEB, timeout=25)
    r.raise_for_status()
    return _productos_jsonld(r.text, tienda)


# Todas las fuentes de ofertas: nombre -> función(termino) que devuelve la lista de productos
FUENTES = {}
for _n, _b in TIENDAS_VTEX.items():
    FUENTES[_n] = (lambda t, n=_n, b=_b: leer_vtex(n, b, t))
FUENTES["Ripley"] = leer_ripley
FUENTES["Falabella"] = leer_falabella  # incluye Saga Falabella
FUENTES["Puma"] = leer_puma
FUENTES["Hiraoka"] = leer_hiraoka


def _fuente_catalogo(funcion):
    """Convierte una lectura de catálogo completo en una fuente que se consulta una vez por ciclo."""
    ultimo = {"t": 0.0}

    def leer(termino):
        ahora = time.time()
        if ahora - ultimo["t"] < 840:
            return []
        productos = funcion()
        ultimo["t"] = ahora
        return productos
    leer.es_catalogo = True
    return leer


def activar_tienda(nombre, bases, plantilla=None):
    """Detecta si la tienda usa VTEX, Shopify, WooCommerce o JSON-LD y la activa. Devuelve la plataforma o None."""
    if plantilla:
        try:
            n = 0
            for termino in ("laptop", "zapatillas", "reloj"):
                n += len(leer_jsonld(nombre, plantilla, termino))
                if n:
                    FUENTES[nombre] = (lambda t, nom=nombre, pl=plantilla: leer_jsonld(nom, pl, t))
                    return "JSON-LD"
                time.sleep(0.3)
        except Exception:
            pass
        if not bases:
            return None
    for base in bases:
        base = base.rstrip("/")
        try:  # VTEX
            n = 0
            for termino in ("laptop", "polo", "zapatillas", "reloj"):
                n += len(leer_vtex(nombre, base, termino))
                if n:
                    FUENTES[nombre] = (lambda t, nom=nombre, b=base: leer_vtex(nom, b, t))
                    return "VTEX"
                time.sleep(0.3)
        except Exception:
            pass
        try:  # Shopify
            r = requests.get(f"{base}/products.json", params={"limit": 5}, headers=HEADERS_BOT, timeout=15)
            if r.status_code == 200 and r.json().get("products"):
                FUENTES[nombre] = _fuente_catalogo(lambda nom=nombre, b=base: leer_shopify(nom, b))
                return "Shopify"
        except Exception:
            pass
        try:  # WooCommerce
            r = requests.get(f"{base}/wp-json/wc/store/v1/products", params={"per_page": 5},
                             headers=HEADERS_BOT, timeout=15)
            datos = r.json() if r.status_code == 200 else None
            if isinstance(datos, list) and datos and "prices" in datos[0]:
                FUENTES[nombre] = _fuente_catalogo(lambda nom=nombre, b=base: leer_woo(nom, b))
                return "WooCommerce"
        except Exception:
            pass
    return None


def variantes_base(base):
    base = base.strip().rstrip("/")
    if not base.startswith("http"):
        base = "https://" + base
    alterna = base.replace("://www.", "://") if "://www." in base else base.replace("://", "://www.")
    return [base, alterna]


def cargar_extra():
    try:
        with open(ARCHIVO_EXTRA, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def guardar_extra(datos):
    with open(ARCHIVO_EXTRA, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=1)


def _nombre_de_url(url):
    host = re.sub(r"^https?://(www\.)?", "", url.strip()).split("/")[0]
    return host.split(".")[0].replace("-", " ").title()


def cargar_dominios_txt():
    """Lee dominios.txt: una tienda por línea ('Nombre https://dominio' o solo el dominio)."""
    resultado = {}
    try:
        with open("dominios.txt", encoding="utf-8") as f:
            for linea in f:
                linea = linea.strip()
                if not linea or linea.startswith("#"):
                    continue
                partes = linea.split()
                url = partes[-1]
                if "." not in url:
                    continue
                nombre = " ".join(partes[:-1]) if len(partes) > 1 else _nombre_de_url(url)
                resultado[nombre] = url
    except OSError:
        pass
    return resultado


def candidatas_todas():
    c = {n: (b, None) for n, b in CANDIDATAS.items()}
    for n, pl in CANDIDATAS_PLANTILLA.items():
        c[n] = (c[n][0] if n in c else [], pl)
    for n, url in cargar_dominios_txt().items():
        c[n] = (variantes_base(url), None)
    for n, valor in cargar_extra().items():
        c[n] = ([], valor) if "{q}" in valor else (variantes_base(valor), None)
    return c


def detectar_candidatas():
    """Prueba todas las tiendas candidatas. Devuelve (activadas, pendientes)."""
    por_probar = [(n, v) for n, v in candidatas_todas().items() if n not in FUENTES]

    def probar(item):
        nombre, (bases, plantilla) = item
        return nombre, activar_tienda(nombre, bases, plantilla)

    with ThreadPoolExecutor(max_workers=8) as pool:
        resultados = list(pool.map(probar, por_probar))
    activadas = [(n, p) for n, p in resultados if p]
    pendientes = [n for n, p in resultados if not p]
    return activadas, pendientes


# ---------- DETECCIÓN DE OFERTAS ----------
ESTADO = {}        # último resultado por tienda
FALLOS = {}        # revisiones seguidas con error, por tienda
AVISOS_ADMIN = []  # avisos pendientes de enviar al administrador


def _norm(texto):
    """Minúsculas y sin tildes, para comparar nombres."""
    t = unicodedata.normalize("NFD", str(texto).lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


def cargar_vigilados():
    try:
        with open(ARCHIVO_VIGILADOS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        guardar_vigilados(VIGILADOS_INICIALES)
        return list(VIGILADOS_INICIALES)


def guardar_vigilados(lista):
    with open(ARCHIVO_VIGILADOS, "w", encoding="utf-8") as f:
        json.dump(lista, f, ensure_ascii=False, indent=1)


def terminos_vigilados():
    salida = []
    for v in cargar_vigilados():
        for b in v.get("busquedas", []):
            if b not in salida:
                salida.append(b)
    return salida


def coincide_vigilado(nombre):
    """Devuelve el producto vigilado al que pertenece este nombre, o None."""
    n = _norm(nombre)
    for v in cargar_vigilados():
        palabras = [_norm(w) for w in v.get("palabras", [])]
        if palabras and all(w in n for w in palabras):
            return v
    return None


def _evaluar(p, ahora, alertas):
    with DB_LOCK:
        prom, n, maxp, minp = db.execute(
            "SELECT AVG(precio), COUNT(*), MAX(precio), MIN(precio) FROM precios WHERE tienda=? AND sku=?",
            (p["tienda"], p["sku"])).fetchone()
        ultimo = db.execute(
            "SELECT precio FROM precios WHERE tienda=? AND sku=? ORDER BY fecha DESC LIMIT 1",
            (p["tienda"], p["sku"])).fetchone()
        if not ultimo or abs(ultimo[0] - p["precio"]) > 0.01:
            db.execute("INSERT INTO precios VALUES(?,?,?,?,?)",
                       (p["tienda"], p["sku"], p["nombre"], p["precio"], ahora))
        # precio de referencia: historial propio si hay datos; si no, el precio tachado de la tienda
        ref = prom if (n or 0) >= 3 and prom else p["lista"]
        if not ref and maxp and maxp > p["precio"]:
            ref = maxp  # tienda sin precio normal: se compara con el precio más alto visto
        if not ref or ref <= p["precio"]:
            return
        desc = (ref - p["precio"]) / ref * 100
        vigilado = coincide_vigilado(p["nombre"])
        if desc < (vigilado["min"] if vigilado else MIN_DESCUENTO):
            return
        clave = f'{p["tienda"]}:{p["sku"]}:{round(p["precio"])}'
        if db.execute("SELECT 1 FROM alertados WHERE clave=? AND fecha>?",
                      (clave, ahora - 86400)).fetchone():
            return
        db.execute("INSERT OR REPLACE INTO alertados VALUES(?,?)", (clave, ahora))
    p["ref"], p["desc"] = ref, desc
    p["vigilado"] = vigilado["nombre"] if vigilado else None
    p["reventa"] = bool(RE_REVENTA.search(p["nombre"]))
    p["hist"] = (minp, maxp) if (n or 0) >= 1 and minp is not None else None
    alertas.append(p)


def _procesar_tienda(tienda, leer, terminos, ahora):
    alertas, leidos, error = [], 0, None
    lista = terminos[:1] if getattr(leer, "es_catalogo", False) else terminos
    for termino in lista:
        try:
            productos = leer(termino)
        except Exception as e:
            error = str(e)[:120]
            logging.warning("Fallo %s/%s: %s", tienda, termino, error)
            break  # si la tienda falla, no insistimos en esta revisión
        leidos += len(productos)
        time.sleep(PAUSA_ENTRE_CONSULTAS)
        for p in productos:
            _evaluar(p, ahora, alertas)
    return tienda, alertas, leidos, error


def _registrar_fallo(tienda, error):
    if error:
        FALLOS[tienda] = FALLOS.get(tienda, 0) + 1
        if FALLOS[tienda] == 3:
            AVISOS_ADMIN.append(f"⚠️ {tienda} falla desde hace 3 revisiones: {error}")
    else:
        if FALLOS.get(tienda, 0) >= 3:
            AVISOS_ADMIN.append(f"✅ {tienda} volvió a responder")
        FALLOS[tienda] = 0


def revisar(terminos=None):
    """Revisa todas las tiendas en paralelo (una por hilo). terminos=None revisa todo."""
    if terminos is None:
        terminos = terminos_vigilados() + BUSQUEDAS_PRIORIDAD + BUSQUEDAS
    with LOCK_REVISAR:
        ahora = time.time()
        fuentes = list(FUENTES.items())
        with ThreadPoolExecutor(max_workers=8) as pool:
            resultados = list(pool.map(
                lambda it: _procesar_tienda(it[0], it[1], terminos, ahora), fuentes))
        alertas = []
        for tienda, al, leidos, error in resultados:
            alertas.extend(al)
            ESTADO[tienda] = {"leidos": leidos, "error": error}
            _registrar_fallo(tienda, error)
            logging.info("%s: %d productos leídos%s", tienda, leidos,
                         f" (ERROR: {error})" if error else "")
        return alertas


def _probar_una(item):
    tienda, leer = item
    total, error = 0, None
    for termino in ("televisor", "leche"):
        try:
            total += len(leer(termino))
        except Exception as e:
            error = str(e)[:70]
            break
        time.sleep(0.4)
        if getattr(leer, "es_catalogo", False):
            break
    if error:
        return f"❌ {tienda}: {error}"
    if total == 0:
        return f"⚠️ {tienda}: responde pero sin productos"
    return f"✅ {tienda}: {total} productos"


def probar_tiendas():
    """Prueba rápida de cada tienda; devuelve una línea por tienda."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(_probar_una, list(FUENTES.items())))


def formato(p, titulo):
    extra = ""
    if p["desc"] >= ERROR_PRECIO:
        extra += "\n⚠️ Posible error de precio: abre rápido"
    if p.get("vigilado"):
        extra += "\n⭐ Producto vigilado"
    if p.get("reventa"):
        extra += "\n💎 Alta rotación (buena para reventa)"
    hist = ""
    if p.get("hist"):
        if abs(p["hist"][0] - p["hist"][1]) < 0.01:
            hist = f'\n📊 Antes lo vimos en S/ {p["hist"][0]:.2f}'
        else:
            hist = f'\n📊 Historial visto: S/ {p["hist"][0]:.2f} a S/ {p["hist"][1]:.2f}'
    return (f'{titulo} | {p["desc"]:.0f}% OFF{extra}\n'
            f'🏬 {html.escape(p["tienda"])}\n'
            f'📦 {html.escape(p["nombre"])}\n'
            f'💰 <s>S/ {p["ref"]:.2f}</s> → <b>S/ {p["precio"]:.2f}</b>{hist}\n'
            f'🛒 <a href="{html.escape(p["link"], quote=True)}">Ver oferta</a>')


async def enviar(bot, chat_id, texto, hilo=None):
    for _ in range(3):
        try:
            await bot.send_message(chat_id, texto, parse_mode="HTML", message_thread_id=hilo)
            return
        except RetryAfter as e:
            espera = e.retry_after
            espera = espera.total_seconds() if hasattr(espera, "total_seconds") else espera
            await asyncio.sleep(int(espera) + 1)
        except Exception as e:
            logging.warning("No se pudo enviar a %s: %s", chat_id, e)
            return


async def avisar_admin(bot, texto):
    try:
        await bot.send_message(ADMIN_ID, texto)
    except Exception as e:
        logging.warning("No pude avisar al admin: %s", e)


async def _ciclo(context: ContextTypes.DEFAULT_TYPE, terminos):
    alertas = await asyncio.to_thread(revisar, terminos)
    while AVISOS_ADMIN:
        await avisar_admin(context.bot, AVISOS_ADMIN.pop(0))
    if not alertas:
        return
    # primero los productos de reventa y los de mayor descuento
    alertas.sort(key=lambda a: (bool(a.get("vigilado")), a.get("reventa", False), a["desc"]),
                 reverse=True)
    alertas = alertas[:MAX_ALERTAS_CICLO]
    activos = [r[0] for r in db.execute("SELECT id FROM usuarios WHERE vence>?", (time.time(),))]
    for a in alertas:
        nivel = nivel_de(a["desc"])
        if a.get("vigilado"):
            # los productos vigilados siempre te llegan por privado, aunque el descuento sea chico
            await enviar(context.bot, ADMIN_ID, formato(a, nivel[3] if nivel else "⭐ VIGILADO"))
        if not nivel:
            continue
        _, chat_id, hilo, titulo = nivel
        texto = formato(a, titulo)
        if chat_id:
            await enviar(context.bot, chat_id, texto, hilo)
            await asyncio.sleep(3.2)  # Telegram permite ~20 mensajes por minuto en un grupo
        else:
            for uid in activos:
                await enviar(context.bot, uid, texto)
                await asyncio.sleep(0.05)


async def tarea_prioridad(context: ContextTypes.DEFAULT_TYPE):
    await _ciclo(context, terminos_vigilados() + BUSQUEDAS_PRIORIDAD)


async def tarea_general(context: ContextTypes.DEFAULT_TYPE):
    await _ciclo(context, BUSQUEDAS)


async def tarea(context: ContextTypes.DEFAULT_TYPE):
    await _ciclo(context, None)


# ---------- CONTROL DE LOS GRUPOS ----------
async def enviar_enlace_grupo(bot, uid):
    enlaces = []
    for gid in grupos_unicos():
        try:
            e = await bot.create_chat_invite_link(
                gid, member_limit=1, expire_date=int(time.time()) + 86400)
            enlaces.append(e.invite_link)
        except Exception as ex:
            logging.warning("No se pudo crear enlace para %s: %s", gid, ex)
    if not enlaces:
        return
    try:
        await bot.send_message(
            uid, "🚨 Únete a los grupos de ofertas:\n" + "\n".join(enlaces) +
                 "\n(Enlaces personales, duran 24 horas. Si caducan, escribe /grupos)")
        db.execute("UPDATE usuarios SET en_grupo=1 WHERE id=?", (uid,))
    except Exception as ex:
        logging.warning("No se pudo enviar enlaces a %s: %s", uid, ex)


async def expulsar_vencidos(context: ContextTypes.DEFAULT_TYPE):
    if not grupos_unicos():
        return
    filas = db.execute("SELECT id FROM usuarios WHERE vence<? AND en_grupo=1 AND id!=?",
                       (time.time(), ADMIN_ID)).fetchall()
    for (uid,) in filas:
        for gid in grupos_unicos():
            try:
                await context.bot.ban_chat_member(gid, uid)
                await context.bot.unban_chat_member(gid, uid, only_if_banned=True)
            except Exception as e:
                logging.warning("No se pudo expulsar a %s de %s: %s", uid, gid, e)
        db.execute("UPDATE usuarios SET en_grupo=0 WHERE id=?", (uid,))
        try:
            await context.bot.send_message(
                uid, "⛔ Tu acceso venció y saliste de los grupos de ofertas. "
                     "Usa /pagar para renovar.")
        except Exception:
            pass


async def mostrar_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    hilo = update.message.message_thread_id
    await update.message.reply_text(
        f"ID del grupo: {update.effective_chat.id}\n"
        f"ID del tema: {hilo if hilo else 'ninguno (no estás dentro de un tema)'}")


# ---------- COMANDOS DE USUARIO ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    existe = db.execute("SELECT 1 FROM usuarios WHERE id=?", (u.id,)).fetchone()
    if not existe:
        vence = time.time() + TRIAL_DIAS * 86400
        db.execute("INSERT INTO usuarios(id, nombre, vence) VALUES(?,?,?)",
                   (u.id, u.full_name, vence))
        await update.message.reply_text(
            f"👋 ¡Bienvenido! Tienes {TRIAL_DIAS} días de acceso GRATIS a las mejores ofertas.\n"
            "Comandos: /estado (ver tu acceso), /grupos (enlaces de los grupos) y /pagar (suscribirte).")
        await enviar_enlace_grupo(context.bot, u.id)
        try:
            await context.bot.send_message(
                ADMIN_ID, f"🆕 Nuevo usuario: {u.full_name} (ID {u.id})")
        except Exception:
            pass
    else:
        await update.message.reply_text("Ya estás registrado. Usa /estado, /grupos o /pagar.")


async def estado(update: Update, context: ContextTypes.DEFAULT_TYPE):
    fila = db.execute("SELECT vence FROM usuarios WHERE id=?", (update.effective_user.id,)).fetchone()
    if not fila:
        return await update.message.reply_text("Escribe /start para registrarte.")
    resta = fila[0] - time.time()
    if resta > 0:
        await update.message.reply_text(f"✅ Tu acceso está activo. Te quedan {resta/86400:.1f} días.")
    else:
        await update.message.reply_text("⛔ Tu acceso venció. Usa /pagar para renovarlo.")


async def grupos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    fila = db.execute("SELECT vence FROM usuarios WHERE id=?", (update.effective_user.id,)).fetchone()
    if not fila:
        return await update.message.reply_text("Escribe /start para registrarte.")
    if fila[0] <= time.time():
        return await update.message.reply_text("⛔ Tu acceso venció. Usa /pagar para renovarlo.")
    await enviar_enlace_grupo(context.bot, update.effective_user.id)


async def pagar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    await update.message.reply_text(
        f"💳 Planes:\n{PLANES}\n\n"
        f"📲 Haz el Yape al {TU_YAPE} y envíame aquí la captura del pago.\n"
        f"Tu ID: {uid}\nActivaré tu acceso en breve.")


async def recibir_captura(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    await context.bot.forward_message(ADMIN_ID, update.effective_chat.id, update.message.message_id)
    await context.bot.send_message(
        ADMIN_ID, f"💰 Captura de {u.full_name} (ID {u.id})\nPara activar: /activar {u.id} 30")
    await update.message.reply_text("📩 Recibí tu captura. Te activo en breve.")


async def texto_libre(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Comandos disponibles:\n/estado – ver tu acceso\n/grupos – enlaces de los grupos\n"
        "/pagar – suscribirte")


# ---------- COMANDOS DE ADMIN ----------
def es_admin(update):
    return update.effective_user.id == ADMIN_ID


async def activar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not es_admin(update):
        return
    try:
        uid, dias = int(context.args[0]), int(context.args[1])
    except (IndexError, ValueError):
        return await update.message.reply_text("Uso: /activar ID DIAS")
    fila = db.execute("SELECT vence, en_grupo FROM usuarios WHERE id=?", (uid,)).fetchone()
    if not fila:
        return await update.message.reply_text("Ese usuario no existe.")
    nuevo = max(time.time(), fila[0]) + dias * 86400
    db.execute("UPDATE usuarios SET vence=? WHERE id=?", (nuevo, uid))
    await update.message.reply_text(f"✅ Activado {dias} días a {uid}.")
    try:
        await context.bot.send_message(uid, f"✅ Tu acceso fue activado por {dias} días. ¡Gracias!")
    except Exception:
        pass
    if not fila[1]:
        await enviar_enlace_grupo(context.bot, uid)


async def quitar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not es_admin(update):
        return
    try:
        uid = int(context.args[0])
    except (IndexError, ValueError):
        return await update.message.reply_text("Uso: /quitar ID")
    db.execute("UPDATE usuarios SET vence=0 WHERE id=?", (uid,))
    await expulsar_vencidos(context)
    await update.message.reply_text(f"⛔ Acceso quitado a {uid}.")


async def usuarios(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not es_admin(update):
        return
    filas = db.execute("SELECT id, nombre, vence FROM usuarios ORDER BY vence DESC").fetchall()
    lineas = []
    for uid, nombre, vence in filas[:60]:
        d = (vence - time.time()) / 86400
        lineas.append(f"{'✅' if d > 0 else '⛔'} {nombre} | {uid} | {max(d, 0):.1f} días")
    await update.message.reply_text("\n".join(lineas) or "Sin usuarios.")


async def tiendas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not es_admin(update):
        return
    await update.message.reply_text("🔎 Probando las tiendas, un momento...")
    filas = await asyncio.to_thread(probar_tiendas)
    await update.message.reply_text("Estado de las tiendas:\n" + "\n".join(filas))


async def agregar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/agregar Nombre https://tienda.com.pe  -> detecta la plataforma y la activa para siempre."""
    if not es_admin(update):
        return
    if len(context.args) < 2:
        return await update.message.reply_text(
            "Uso: /agregar Nombre https://tienda.com.pe\n"
            "Si el nombre tiene espacios, usa guion bajo: /agregar Mac_Center https://...\n"
            "Para una página de búsqueda: /agregar Nombre https://tienda.pe/buscar?q={q}")
    nombre = context.args[0].replace("_", " ")
    await update.message.reply_text(f"🔎 Probando {nombre}...")
    destino = context.args[1].strip()
    if "{q}" in destino:
        plataforma = await asyncio.to_thread(activar_tienda, nombre, [], destino)
    else:
        plataforma = await asyncio.to_thread(activar_tienda, nombre, variantes_base(destino))
    if plataforma:
        extra = cargar_extra()
        extra[nombre] = context.args[1].strip()
        guardar_extra(extra)
        await update.message.reply_text(
            f"✅ {nombre} activada ({plataforma}). Se guardó para los próximos arranques.")
    else:
        await update.message.reply_text(
            f"⚪ No pude leer {nombre} con VTEX, Shopify ni WooCommerce. Si es importante, "
            "mándale esa dirección a Claude para programarla aparte.")


async def quitartienda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not es_admin(update):
        return
    if not context.args:
        return await update.message.reply_text("Uso: /quitartienda Nombre")
    nombre = " ".join(context.args).replace("_", " ")
    existia = FUENTES.pop(nombre, None) is not None
    extra = cargar_extra()
    extra.pop(nombre, None)
    guardar_extra(extra)
    await update.message.reply_text(
        f"🗑️ {nombre} quitada." if existia else f"No encontré la tienda {nombre}.")


async def vigilar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/vigilar Nombre del producto [minimo %]  -> lo busca en todas las tiendas cada 5 minutos."""
    if not es_admin(update):
        return
    args = list(context.args)
    minimo = 5
    if args and args[-1].rstrip("%").isdigit():
        minimo = int(args.pop().rstrip("%"))
    texto = " ".join(args).strip()
    palabras = [w for w in _norm(texto).split() if len(w) >= 3]
    if not palabras:
        return await update.message.reply_text(
            "Uso: /vigilar Nombre del producto [descuento mínimo]\n"
            "Ejemplo: /vigilar Gama Uniq Radiant 5")
    lista = [v for v in cargar_vigilados() if _norm(v["nombre"]) != _norm(texto)]
    lista.append({"nombre": texto, "busquedas": [texto], "palabras": palabras, "min": minimo})
    guardar_vigilados(lista)
    await update.message.reply_text(
        f"⭐ Vigilando «{texto}» en todas las tiendas, cada 5 minutos.\n"
        f"Te aviso desde {minimo}% de descuento. Debe aparecer: {', '.join(palabras)}.")


async def novigilar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not es_admin(update):
        return
    texto = " ".join(context.args).strip()
    if not texto:
        return await update.message.reply_text("Uso: /novigilar Nombre del producto")
    antes = cargar_vigilados()
    lista = [v for v in antes if _norm(texto) not in _norm(v["nombre"])]
    guardar_vigilados(lista)
    await update.message.reply_text(
        f"🗑️ Quité {len(antes) - len(lista)} producto(s) de la vigilancia.")


async def vigilados(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not es_admin(update):
        return
    lista = cargar_vigilados()
    if not lista:
        return await update.message.reply_text("No hay productos vigilados. Usa /vigilar Nombre")
    await update.message.reply_text("⭐ Productos vigilados:\n" + "\n".join(
        f"• {v['nombre']} (desde {v['min']}%)" for v in lista))


def _consultar_precios(palabras):
    cond = " AND ".join(["LOWER(nombre) LIKE ?"] * len(palabras))
    with DB_LOCK:
        return db.execute(
            f"SELECT tienda, nombre, precio, MAX(fecha) FROM precios WHERE {cond} "
            "GROUP BY tienda, sku ORDER BY precio ASC LIMIT 12",
            [f"%{w}%" for w in palabras]).fetchall()


async def precios(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/precios Nombre  -> los precios más bajos que el bot ha visto, de menor a mayor."""
    if not es_admin(update):
        return
    palabras = [w for w in _norm(" ".join(context.args)).split() if len(w) >= 3]
    if not palabras:
        return await update.message.reply_text("Uso: /precios Nombre del producto")
    filas = await asyncio.to_thread(_consultar_precios, palabras)
    if not filas:
        return await update.message.reply_text(
            "Todavía no he visto ese producto en ninguna tienda. Si lo acabas de vigilar, "
            "espera la próxima revisión (máximo 5 minutos).")
    ahora = time.time()
    lineas = ["💰 Precios vistos (menor a mayor):"]
    for tienda, nombre, precio, fecha in filas:
        minutos = int((ahora - fecha) / 60)
        hace = f"hace {minutos} min" if minutos < 120 else f"hace {minutos // 60} h"
        lineas.append(f"S/ {precio:.2f} · {tienda} · {nombre[:55]} ({hace})")
    await update.message.reply_text("\n".join(lineas))


# ---------- ARRANQUE Y CONTROLES ----------
async def al_iniciar(app):
    """Revisa que el bot sea administrador en los grupos y te avisa por Telegram."""
    yo = await app.bot.get_me()
    lineas = [f"✅ Bot @{yo.username} iniciado.", "Estado de los grupos:"]
    for n in NIVELES:
        gid, titulo = n[1], n[3]
        try:
            m = await app.bot.get_chat_member(gid, yo.id)
            if m.status != "administrator":
                lineas.append(f"❌ {titulo}: el bot NO es administrador")
            elif not (getattr(m, "can_invite_users", False) and getattr(m, "can_restrict_members", False)):
                lineas.append(f"⚠️ {titulo}: faltan permisos (invitar usuarios / bloquear usuarios)")
            else:
                lineas.append(f"✅ {titulo}")
        except Exception as e:
            lineas.append(f"❌ {titulo}: no se pudo comprobar ({e})")
    lineas.append("")
    lineas.append("Estado de las tiendas:")
    lineas.extend(await asyncio.to_thread(probar_tiendas))
    texto = "\n".join(lineas)
    print(texto)
    await avisar_admin(app.bot, texto)


async def job_detectar(context: ContextTypes.DEFAULT_TYPE):
    activadas, pendientes = await asyncio.to_thread(detectar_candidatas)
    lineas = []
    if activadas:
        lineas.append("🔎 Tiendas nuevas activadas:")
        lineas.extend(f"✅ {n} ({p})" for n, p in activadas)
    if pendientes:
        visibles = pendientes[:15]
        resto = len(pendientes) - len(visibles)
        lineas.append("⚪ No compatibles por ahora: " + ", ".join(visibles) +
                      (f" y {resto} más" if resto > 0 else ""))
    if lineas:
        print("\n".join(lineas))
        await avisar_admin(context.bot, "\n".join(lineas))


async def manejar_errores(update, context):
    logging.error("Error controlado: %s", context.error)


def verificar_token():
    try:
        r = requests.get(f"https://api.telegram.org/bot{TOKEN}/getMe", timeout=15)
        if r.status_code == 200 and r.json().get("ok"):
            return True
        print("\n❌ TOKEN INVÁLIDO. Telegram no lo acepta.")
        print("   Copia el token desde @BotFather y guárdalo en un archivo llamado token.txt")
        print("   dentro de esta carpeta (solo el token, sin comillas ni espacios).")
    except Exception as e:
        print(f"\n❌ No hay conexión con Telegram: {e}")
    return False


def construir_app():
    db.execute("INSERT INTO usuarios(id, nombre, vence) VALUES(?,?,?) "
               "ON CONFLICT(id) DO UPDATE SET vence=excluded.vence",
               (ADMIN_ID, "Admin", time.time() + 3650 * 86400))
    app = Application.builder().token(TOKEN).post_init(al_iniciar).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("estado", estado))
    app.add_handler(CommandHandler("grupos", grupos))
    app.add_handler(CommandHandler("pagar", pagar))
    app.add_handler(CommandHandler("id", mostrar_id))
    app.add_handler(CommandHandler("activar", activar))
    app.add_handler(CommandHandler("quitar", quitar))
    app.add_handler(CommandHandler("usuarios", usuarios))
    app.add_handler(CommandHandler("tiendas", tiendas))
    app.add_handler(CommandHandler("vigilar", vigilar))
    app.add_handler(CommandHandler("novigilar", novigilar))
    app.add_handler(CommandHandler("vigilados", vigilados))
    app.add_handler(CommandHandler("precios", precios))
    app.add_handler(CommandHandler("agregar", agregar))
    app.add_handler(CommandHandler("quitartienda", quitartienda))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, recibir_captura))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, texto_libre))
    app.add_error_handler(manejar_errores)
    app.job_queue.run_repeating(tarea_prioridad, interval=INTERVALO_PRIORIDAD_MIN * 60, first=20)
    app.job_queue.run_repeating(tarea_general, interval=INTERVALO_GENERAL_MIN * 60, first=120)
    app.job_queue.run_repeating(expulsar_vencidos, interval=3600, first=60)
    app.job_queue.run_once(job_detectar, 30)
    return app


def main():
    if not verificar_token():
        try:
            input("\nPulsa Enter para cerrar...")
        except EOFError:
            pass
        return
    construir_app().run_polling()


if __name__ == "__main__":
    main()
