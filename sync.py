import os
import re
import requests
import pandas as pd
from PIL import Image
from io import BytesIO
from datetime import datetime
from supabase import create_client, Client
from dotenv import load_dotenv

# Cargar variables de entorno
load_dotenv()

# Configuración
SUPABASE_URL = os.getenv("SUPABASE_URL") or os.getenv("VITE_SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY") or os.getenv("SUPABASE_SERVICE_ROLE") or os.getenv("VITE_SUPABASE_ANON_KEY")
SPREADSHEET_ID = os.getenv("SPREADSHEET_ID", "16CTx8wJkiY45VDO9ft2r1VZZjsPyh5t_YGmhTOgQtrU")
DISCORD_WEBHOOK = os.getenv("DISCORD_WEBHOOK_URL")

# Nombres de recursos (PRODUCCIÓN)
PRODUCT_TABLE = "productos"
FOTOS_BUCKET = "fotos"

# URLs de origen
BEEPAW_API_URL = "https://beepex.dev/api/landings/products"
NETLIFY_SRC_URL = "https://beepawmayorista.netlify.app/ailen-l2.html"

# SKUs sin reposición confirmados por el proveedor (no tienen tránsito ni preventa)
SKUS_SIN_REPOSICION = {"11026", "11027", "11028", "11156"}

# SKUs cuya foto en el driveMap del proveedor es de OTRO producto: se usa la de un SKU hermano.
# (dic/2026: los comederos de acero 16-26 cm traían un comedero automático, piedras sanitarias, etc.)
FOTO_DE_OTRO_SKU = {"12066": "12071", "12067": "12071", "12068": "12071", "12069": "12071"}

def safe_int(val):
    if val is None or str(val).strip() == "":
        return 0
    try:
        s = str(val).replace(',', '.').strip()
        return int(round(float(s)))
    except:
        return 0

# Inicializar Supabase
if not SUPABASE_URL or not SUPABASE_KEY:
    print("Error: SUPABASE_URL o SUPABASE_KEY no definidos.")
    exit(1)

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

def send_discord_alert(message):
    if not DISCORD_WEBHOOK: return
    try:
        requests.post(DISCORD_WEBHOOK, json={"content": message})
    except Exception as e:
        print(f"Error enviando alerta Discord: {e}")

def normalizar_iva(val):
    if pd.isna(val) or val is None: return ""
    s = str(val).replace(',', '.').replace('%', '').strip()
    try:
        f = float(s)
        if f == 0.21: return "21"
        if f == 0.105: return "10.5"
        if f == 21.0: return "21"
        if f == 10.5: return "10.5"
        return str(f)
    except:
        if "21" in s: return "21"
        if "10" in s and "5" in s: return "10.5"
        return s

def limpiar_precio(val):
    """
    Limpia y convierte a entero strings de precios.
    Detecta si los últimos dígitos son centavos (ej: .00 o ,50) para truncarlos,
    pero protege los miles (ej: 59.999).
    """
    if pd.isna(val) or val is None: return 0
    s = str(val).replace('$', '').strip()
    if s.upper() == "SIN PVP": return 0
    
    # Quitar todos los espacios
    s = s.replace(' ', '').replace('\xa0', '')
    
    # Encontrar el último separador
    last_sep_idx = -1
    for i, char in enumerate(s):
        if char in ',.':
            last_sep_idx = i
            
    if last_sep_idx != -1:
        # Analizar qué hay después del último separador
        decimals_part = s[last_sep_idx+1:]
        # Si hay exactamente 2 dígitos después del punto/coma, son centavos.
        # Si hay 3 o más, es herencia de separador de miles o error de formato.
        if len(decimals_part) == 2:
            s = s[:last_sep_idx]
        elif len(decimals_part) == 1:
            # Caso raro de un solo decimal, también truncamos
            s = s[:last_sep_idx]
    
    # Eliminar cualquier carácter no numérico restante
    s = re.sub(r'[^\d]', '', s)
    
    try:
        return int(s) if s else 0
    except Exception:
        return 0

def get_drive_ids_from_netlify():
    """Extrae el mapeo de IDs de Drive desde el HTML de Netlify"""
    try:
        headers = {'User-Agent': 'Mozilla/5.0'}
        res = requests.get(NETLIFY_SRC_URL, headers=headers, timeout=10)
        html = res.text
        
        mapping = {}
        start_marker = 'DRIVE_IDS='
        start_idx = html.find(start_marker)
        if start_idx != -1:
            content_start = start_idx + len(start_marker)
            open_brace = html.find('{', content_start)
            close_brace = html.find('};', open_brace)
            if open_brace != -1 and close_brace != -1:
                obj_str = html[open_brace:close_brace+1]
                pairs = re.findall(r'["\']?(\w+)["\']?\s*:\s*["\']([\w\-]+)["\']', obj_str)
                for sku, drive_id in pairs:
                    mapping[sku] = drive_id
        return mapping
    except Exception as e:
        print(f"Error scraping Netlify: {e}")
        return {}

def limpiar_stock(val):
    if pd.isna(val) or val is None: return 0
    s = str(val).replace(',', '.').strip()
    try:
        # Intentar buscar el primer número que parezca un decimal o entero
        match = re.search(r'(\d+\.?\d*)', s)
        if match:
            return float(match.group(1))
    except:
        pass
    return 0

def clean_text(v):
    """Texto limpio o None (la API manda null / '' / 'nan' cuando no aplica)."""
    s = "" if v is None else str(v).strip()
    return None if s == "" or s.lower() in ("nan", "none", "null") else s

def clean_drive_id(v):
    """ID de archivo de Google Drive, o None si el valor es una URL / 'prueba' / vacío."""
    s = clean_text(v)
    if not s or s.lower() == "prueba" or s.startswith(("http://", "https://")) or len(s) <= 5:
        return None
    return s

THUMB_SIZE = 400
THUMB_QUALITY = 72

def thumb_path(sku):
    return f"thumbs/{sku}.webp"

def make_thumb(img):
    """Devuelve una copia reducida a THUMB_SIZE px (no modifica la original)."""
    t = img.copy()
    t.thumbnail((THUMB_SIZE, THUMB_SIZE), Image.Resampling.LANCZOS)
    return t

def upload_webp(bucket_name, path, img, quality, sku):
    """Codifica a WEBP y sube con upsert. Loguea errores sin cortar el sync."""
    buffer = BytesIO()
    img.save(buffer, format="WEBP", quality=quality)
    try:
        supabase.storage.from_(bucket_name).upload(
            path=path,
            file=buffer.getvalue(),
            file_options={"content-type": "image/webp", "x-upsert": "true"}
        )
    except Exception as upload_err:
        # Si ya existe y upsert falló por RLS, lo ignoramos suavemente
        if "already exists" not in str(upload_err).lower():
            print(f"❌ Error Storage en {sku} ({path}): {upload_err}")

def process_image(drive_id, sku, solo_drive=False):
    """Descarga, optimiza y sube la imagen a Supabase Storage.
    Devuelve (url_publica, vino_de_drive) o (None, False).
    solo_drive=True: no cae a los repos de GitHub (tienen las fotos viejas); se usa al
    reemplazar una foto porque el proveedor la cambió en Drive."""
    bucket_name = FOTOS_BUCKET
    file_path = f"{sku}.webp"
    
    # Fuentes de imagen (Priority: Direct URL -> Drive -> Fallback GitHub Repos)
    source_urls = []
    
    # 1. Si drive_id ya es una URL completa (desde Spreadsheet)
    if drive_id and (drive_id.startswith("http://") or drive_id.startswith("https://")):
        source_urls.append(drive_id)
    
    # 2. Si es un ID de Google Drive
    elif drive_id and drive_id.lower() != "prueba" and len(drive_id) > 5:
        source_urls.extend([
            f"https://drive.google.com/thumbnail?id={drive_id}&sz=w1200",
            f"https://lh3.googleusercontent.com/d/{drive_id}=w1000",
            f"https://drive.google.com/uc?id={drive_id}&export=download"
        ])
    
    # 3. Repositorios GitHub
    repos = [
        "https://raw.githubusercontent.com/fmz-mza/Beepexcuyo/main/images",
        "https://raw.githubusercontent.com/fmz-mza/beepaw/main/images"
    ]
    
    # Patrones de nombre: [Con prefijo (Beepexcuyo), Sin prefijo (Beepaw/Netlify/General)]
    naming_patterns = [f"SKU_{sku}", f"{sku}"]
    extensions = [".jpg", ".png", ".JPG", ".jpeg", ".PNG"]

    for repo in ([] if solo_drive else repos):
        for pattern in naming_patterns:
            for ext in extensions:
                source_urls.append(f"{repo}/{pattern}{ext}")

    img_data = None
    used_url = ""
    for url in source_urls:
        try:
            res = requests.get(url, timeout=10, stream=True)
            if res.status_code == 200 and len(res.content) > 1000:
                img_data = res.content
                used_url = url
                break
        except:
            continue

    if not img_data:
        print(f"❌ No se encontró imagen para SKU {sku} en ninguna fuente.")
        return None, False
    vino_de_drive = "drive.google.com" in used_url or "googleusercontent.com" in used_url

    try:
        print(f"📷 Procesando {sku} desde {used_url[:50]}...")
        img = Image.open(BytesIO(img_data))
        
        # Convertir a RGB
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGBA")
            bg = Image.new("RGB", img.size, (255, 255, 255))
            bg.paste(img, mask=img.split()[3])
            img = bg
        else:
            img = img.convert("RGB")

        # Original (lightbox / descargar / compartir): 1024px
        original = img.copy()
        original.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
        upload_webp(bucket_name, file_path, original, 75, sku)  # Calidad 75 para máximo ahorro

        # Miniatura para las cards del catálogo: 400px. Una imagen de 1024x1024 ocupa
        # ~4 MB decodificada en RAM; la miniatura ~0.6 MB (clave en celulares).
        upload_webp(bucket_name, thumb_path(sku), make_thumb(img), THUMB_QUALITY, sku)

        return supabase.storage.from_(bucket_name).get_public_url(file_path), vino_de_drive
    except Exception as e:
        print(f"⚠️ Error procesando {sku}: {e}")
        return None, False

def get_variant_key(name):
    if not name:
        return ""
    # Reemplazar guiones bajos por espacios, colapsar espacios múltiples y dividir por /
    clean = str(name).replace('_', ' ')
    clean = re.sub(r'\s+', ' ', clean)
    if '/' in clean:
        clean = clean.split('/')[0]
    return clean.strip().upper()

def run_sync():
    print(f"Iniciando sincronización: {datetime.now()}")
    
    # 1. Obtener datos de la nueva API
    try:
        res = requests.get(BEEPAW_API_URL, headers={'User-Agent': 'Mozilla/5.0'}, timeout=30)
        if res.status_code != 200:
            print(f"Error HTTP obteniendo datos de la API: {res.status_code}")
            return
        payload = res.json()
        products = payload.get("products", [])
        api_drive_map = payload.get("driveMap", {})
        print(f"Se obtuvieron {len(products)} productos de la API y {len(api_drive_map)} mapeos de imágenes.")
        
        # Unificar mapeo de imágenes: preferir API, fallback a Netlify
        netlify_mapping = api_drive_map if api_drive_map else get_drive_ids_from_netlify()
    except Exception as e:
        print(f"Error obteniendo datos de la API: {e}")
        return

    # Primer paso: Construir mapeo de precios base normales de variantes hermanas (SKU >= 11432)
    regular_prices_by_key = {}
    for row in products:
        sku_str = str(row.get("codigo", "")).strip()
        nombre = str(row.get("nombre", "")).strip()
        marca = str(row.get("marcaRaw", "")).strip()
        
        try:
            val_sku = int(sku_str)
            if val_sku >= 11432 and "GENERICOS" in marca.upper():
                precio_liqui = safe_int(row.get("liquidacion"))
                precio_lista_base = safe_int(row.get("precioBase"))
                # Si NO está en liquidación y tiene precio base válido
                if precio_liqui <= 0 and precio_lista_base > 0:
                    key = get_variant_key(nombre)
                    if key:
                        existing = regular_prices_by_key.get(key, 0)
                        if precio_lista_base > existing:
                            regular_prices_by_key[key] = precio_lista_base
        except Exception:
            pass

    stats = {"nuevos": 0, "actualizados": 0, "precios_cambiados": 0, "fotos_procesadas": 0, "fotos_actualizadas": 0}
    logs = []

    for row in products:
        sku = str(row.get("codigo", "")).strip()
        nombre = str(row.get("nombre", "")).replace('_', ' ').strip()
        
        # Saltar si no hay SKU o es de prueba
        if not sku or sku == "0" or "PRUEBA" in nombre.upper() or "TEST" in nombre.upper():
            continue
        
        descripcion = str(row.get("desc", "")).strip()
        
        # IVA
        iva_val = row.get("ivaPct")
        iva = str(iva_val) if iva_val is not None else ""
        
        marca = str(row.get("marcaRaw", "")).strip()
        rubro = str(row.get("rubro", "")).strip()
        
        # PRECIOS: Lógica de Identidad entre listas (convertidos de forma segura a int)
        precio_pvp = safe_int(row.get("pvp"))
        precio_lista_base = safe_int(row.get("precioBase"))
        precio_14_20 = safe_int(row.get("lista14"))
        precio_20_30 = safe_int(row.get("lista20"))
        precio_liqui = safe_int(row.get("liquidacion"))
        
        precio_pesos = precio_lista_base
        regla_trigger = False
        motivo_regla = "Identidad"
        
        if precio_liqui > 0:
            # REGLA LIQUIDACIÓN: Sincronizar productos en liquidación calculando LISTA LIQUIDACION * 1.23
            # Aplica para todos los SKUs (incluyendo marca Beepaw < 11432) de manera puntual.
            precio_pesos = int(round(precio_liqui * 1.23))
            regla_trigger = True
            motivo_regla = "Liqui_1.23"
        else:
            if precio_lista_base > 0 and precio_lista_base == precio_14_20 == precio_20_30:
                if precio_pvp > 0:
                    calculado = int(round(precio_pvp / 2))
                    if precio_lista_base == precio_pvp or calculado > precio_lista_base:
                        precio_pesos = calculado
                        regla_trigger = True
                        motivo_regla = "PVP/2"
                else:
                    # NUEVA REGLA (04/05): Si no hay PVP y los precios de lista son idénticos, sumamos 21%
                    precio_pesos = int(round(precio_lista_base * 1.21))
                    regla_trigger = True
                    motivo_regla = "Base+21% (Iden)"

            # REGLA PROTECCIÓN GENÉRICOS (para productos NO en liquidación):
            # Si es Genérico >= 11432 y no hay PVP:
            try:
                val_sku = int(sku)
                if val_sku >= 11432 and "GENERICOS" in marca.upper() and precio_pvp <= 0:
                    precio_pesos = precio_lista_base
                    regla_trigger = True
                    motivo_regla = "Gen_Base_Directo"
            except:
                pass
            
            # Fallback histórico para SKUs nuevos sin lista base (>= 11432)
            if precio_pesos <= 0:
                try:
                    val_sku = int(sku)
                    if val_sku >= 11432 and precio_pvp > 0:
                        precio_pesos = int(round(precio_pvp / 2))
                        regla_trigger = True
                        motivo_regla = "PVP/2 (Fallback)"
                except:
                    pass
 
        # Mostrar en log si se aplicó alguna regla especial
        if regla_trigger:
            # Solo logueamos si el precio calculado es diferente al de LISTA BASE
            if precio_pesos != precio_lista_base:
                print(f"ℹ️ REGLA {motivo_regla}: SKU {sku} ({nombre}) -> Aplicado: ${precio_pesos} (Base era ${precio_lista_base})")

        # Stock directo desde la API
        stock_fisico_raw = safe_int(row.get("stockNum"))
        # Regla: si stockNum es menor a 10 unidades, se trata como stock 0 / NOSTOCK
        stock_fisico = stock_fisico_raw if stock_fisico_raw >= 10 else 0

        # Tránsito (enBarco, zonaFranca, enCamino, cantidadTransito)
        en_barco = safe_int(row.get("enBarco"))
        zona_franca = safe_int(row.get("zonaFranca"))
        en_camino = safe_int(row.get("enCamino"))
        transito_total = safe_int(row.get("cantidadTransito"))
        if transito_total == 0:
            transito_total = en_barco + zona_franca + en_camino

        # Regla: si no hay reposición o el tránsito es menor a 10 unidades, se anula
        if sku in SKUS_SIN_REPOSICION or transito_total < 10:
            stock_ingresos = 0
            fecha_ingreso = ""
        else:
            stock_ingresos = transito_total
            fecha_ingreso = str(row.get("etaRaw") or "").strip()

        # Determinar estado de stock de manera precisa
        if stock_fisico > 0:
            if precio_liqui > 0:
                estado_stock = "STOCK LIQUIDACION"
            else:
                estado_stock = "STOCK"
        elif stock_ingresos > 0:
            if fecha_ingreso:
                estado_stock = f"PREVENTA ({fecha_ingreso})"
            else:
                estado_stock = "PREVENTA PROX."
        else:
            if precio_liqui > 0:
                estado_stock = "NOSTOCK LIQUIDACION"
            else:
                estado_stock = "NOSTOCK"

        # Foto
        foto_id = netlify_mapping.get(FOTO_DE_OTRO_SKU.get(sku, sku), "")
        
        # 2. Verificar existencia y datos previos para evitar re-procesamiento innecesario
        existing = {}
        try:
            res_existing = supabase.table(PRODUCT_TABLE).select("precio_pesos", "img_url", "foto_drive_id").eq("codigo", sku).execute()
            if res_existing.data:
                existing = res_existing.data[0]
        except:
            pass

        # Upsert en Supabase (Tabla productos operativa)
        product_data = {
            "codigo": sku,
            "producto": nombre,
            "descripcion": descripcion,
            "iva": iva,
            "precio_pesos": precio_pesos,
            "precio_pvp": precio_pvp,
            "stock_estado": estado_stock,
            "stock_fisico": stock_fisico,
            "ean": str(row.get("ean", "")).replace('/', '').strip(),
            "rubro": rubro,
            "marca": marca,
            "ingresos": fecha_ingreso,
            "stock_ingresos": stock_ingresos,
            # Variantes: la API ya agrupa los SKUs que son color/medida de un mismo producto
            "agrupador": clean_text(row.get("agrupador")),
            "caracteristica": clean_text(row.get("caracteristica")),
            "color": clean_text(row.get("colorCol")),
            "categorizacion": clean_text(row.get("categorizacion")),
            "updated_at": datetime.now().isoformat()
        }

        # ID de la foto en Drive (para "Descargar foto" en JPG); solo se escribe si la API lo trae
        drive_id = clean_drive_id(foto_id)
        if drive_id:
            product_data["drive_id"] = drive_id

        # Lógica de Imagen. foto_drive_id = archivo de Drive del que salió la foto que
        # tenemos en Storage (migración 0010):
        #  - sin foto: se busca (Drive y, si falla, los repos de GitHub)
        #  - el proveedor cambió la foto en Drive (drive_id != foto_drive_id): se rebaja,
        #    solo desde Drive; si Drive falla se mantiene la actual y se reintenta en la
        #    próxima corrida
        if not existing.get("img_url"):
            img_url, de_drive = process_image(foto_id, sku)
            if img_url:
                product_data["img_url"] = img_url
                if de_drive and drive_id:
                    product_data["foto_drive_id"] = drive_id
                stats["fotos_procesadas"] += 1
        else:
            product_data["img_url"] = existing["img_url"]
            if drive_id and drive_id != existing.get("foto_drive_id"):
                img_url, de_drive = process_image(drive_id, sku, solo_drive=True)
                if img_url and de_drive:
                    product_data["foto_drive_id"] = drive_id
                    stats["fotos_actualizadas"] += 1
                    logs.append(f"📷 FOTO NUEVA: {sku} - {nombre}")

        try:
            # Upsert usando 'codigo' como identificador único
            res = supabase.table(PRODUCT_TABLE).upsert(product_data, on_conflict="codigo").execute()
            
            if existing:
                old_price = existing.get("precio_pesos", 0)
                if old_price != precio_pesos:
                    stats["precios_cambiados"] += 1
                    logs.append(f"📈 PRECIO: {sku} - {nombre} (${old_price} -> ${precio_pesos})")
                stats["actualizados"] += 1
            else:
                stats["nuevos"] += 1
                logs.append(f"🆕 NUEVO: {sku} - {nombre}")
        except Exception as e:
            print(f"❌ Error guardando {sku}: {e}")
            # Si hay error, no incrementamos stats de éxito

    # Alerta Discord
    summary = f"🔄 **Sincronización Completada**\n"
    summary += f"- Nuevos: {stats['nuevos']}\n"
    summary += f"- Actualizados: {stats['actualizados']}\n"
    summary += f"- Cambios precio: {stats['precios_cambiados']}\n"
    summary += f"- Fotos procesadas: {stats['fotos_procesadas']}\n"
    summary += f"- Fotos cambiadas por el proveedor: {stats['fotos_actualizadas']}\n"
    
    if logs:
        log_text = "\n".join(logs[:15]) # Top 15 cambios
        if len(logs) > 15: log_text += f"\n... y {len(logs)-15} cambios más."
        summary += f"\n**Detalle:**\n{log_text}"

    send_discord_alert(summary)
    print(f"Sincronización finalizada satisfactoriamente.")

if __name__ == "__main__":
    run_sync()
