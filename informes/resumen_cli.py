"""Resumen diario del estado de los sistemas y avisos por correo (lo usa el comando `pacs`).

    python resumen_cli.py datos --fecha 2026-11-10
        JSON con lo de este PACS ese día: estudios por equipo, último envío de cada equipo, informes
        pendientes y estudios que el visor diagnóstico no puede abrir.
    python resumen_cli.py enviar --para correo@x.cl   (lee de la entrada el JSON armado por `pacs resumen`)
    python resumen_cli.py aviso --para correo@x.cl --asunto "..."   (lee el texto del aviso de la entrada)
    python resumen_cli.py probar --para correo@x.cl
"""
import argparse
import html
import json
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta

import requests

import correo
from config import Config

URL = Config.ORTHANC_URL.rstrip("/")
S = requests.Session()
if Config.ORTHANC_USER:
    S.auth = (Config.ORTHANC_USER, Config.ORTHANC_PASSWORD)
DIAS_SIN_ENVIO = 3          # aviso si un equipo que envió en el último mes lleva estos días sin enviar


def _get(path, **kw):
    r = S.get(URL + path, timeout=kw.pop("timeout", 60), **kw)
    r.raise_for_status()
    return r.json()


def _equipo(serie_tags):
    mod = serie_tags.get("Modality", "?")
    fab = (serie_tags.get("Manufacturer") or "").strip()
    fab = fab.split()[0].title() if fab else "sin marca"
    return f"{mod} {fab}"


def _estudios(desde, hasta):
    """Estudios con StudyDate entre desde y hasta (YYYYMMDD), con su equipo y sus series."""
    res = S.post(URL + "/tools/find", json={"Level": "Study", "Expand": True, "Limit": 3000,
                                            "Query": {"StudyDate": f"{desde}-{hasta}"}}, timeout=120).json()
    out = []
    for e in res:
        series = e.get("Series") or []
        eq = "?"
        if series:
            try:
                eq = _equipo(_get(f"/series/{series[0]}").get("MainDicomTags", {}))
            except requests.RequestException:
                pass
        out.append({"id": e["ID"], "fecha": e.get("MainDicomTags", {}).get("StudyDate", ""),
                    "uid": e.get("MainDicomTags", {}).get("StudyInstanceUID", ""), "equipo": eq, "series": series})
    return out


def _visor_falla(est):
    """True si el visor diagnóstico (DICOMweb) no puede leer alguna serie del estudio."""
    for se in est["series"]:
        try:
            s = _get(f"/series/{se}")
            inst = s.get("Instances") or []
            if not inst:
                continue
            sop = _get(f"/instances/{inst[0]}").get("MainDicomTags", {}).get("SOPInstanceUID", "")
            r = S.get(URL + f"/dicom-web/studies/{est['uid']}/series/{s['MainDicomTags'].get('SeriesInstanceUID', '')}"
                            f"/instances/{sop}/metadata", timeout=120)
            if r.status_code != 200:
                return True
        except requests.RequestException:
            return True
    return False


def datos(fecha):
    d = datetime.strptime(fecha, "%Y-%m-%d").date()
    dia = d.strftime("%Y%m%d")
    out = {"centro": Config.CENTRO_NOMBRE or "", "fecha": fecha}
    try:
        mes = _estudios((d - timedelta(days=30)).strftime("%Y%m%d"), dia)
        del_dia = [e for e in mes if e["fecha"] == dia]
        por_equipo = {}
        for e in del_dia:
            por_equipo[e["equipo"]] = por_equipo.get(e["equipo"], 0) + 1
        ultimo = {}
        for e in mes:
            ultimo[e["equipo"]] = max(ultimo.get(e["equipo"], ""), e["fecha"])
        out["estudios"] = len(del_dia)
        out["por_equipo"] = por_equipo
        out["ultimo_envio"] = {k: f"{v[:4]}-{v[4:6]}-{v[6:]}" for k, v in ultimo.items()}
        out["visor_falla"] = [e["id"] for e in del_dia if _visor_falla(e)]
    except Exception as e:  # noqa: BLE001
        out["error_pacs"] = str(e)[:200]
    try:
        db = sqlite3.connect(os.path.join(Config.DATA_DIR, "informes.db"), timeout=10)

        def n(sql, *a):
            try:
                return db.execute(sql, a).fetchone()[0] or 0
            except sqlite3.Error:
                return 0
        out["por_validar"] = n("SELECT COUNT(*) FROM informes WHERE estado='por_validar'")
        out["dictados_pendientes"] = n("SELECT COUNT(*) FROM dictados WHERE estado IN ('pendiente','tomado')")
        out["validados_dia"] = n("SELECT COUNT(*) FROM informes WHERE estado='firmado' AND substr(firmado_en,1,10)=?", fecha)
        out["citas_dia"] = n("SELECT COUNT(*) FROM ordenes WHERE eliminada=0 AND fecha=? "
                             "AND estado_agenda NOT IN ('cancelado','ausente')", fecha)
    except Exception as e:  # noqa: BLE001
        out["error_db"] = str(e)[:200]
    # Compresión de la noche (la escribe comprimir.py) y espacio que ocupan las imágenes
    try:
        with open(os.path.join(Config.DATA_DIR, "compresion-ultima.json")) as f:
            out["compresion"] = json.load(f)
    except (OSError, ValueError):
        pass
    # Disco frío: lo escribe disco_frio.py cuando pasa estudios al HDD
    try:
        with open(os.path.join(Config.DATA_DIR, "disco-frio.json")) as f:
            r = json.load(f)
        h = [x for x in r.get("historial") or [] if not x.get("prueba")]
        out["frio"] = {"estudios": len(r.get("movidos") or {}), "ultimo": h[-1] if h else None}
    except (OSError, ValueError):
        pass
    try:
        st = _get("/statistics")
        out["imagenes_mb"] = st.get("TotalDiskSizeMB")
        out["imagenes_n"] = st.get("CountInstances")
    except Exception:  # noqa: BLE001
        pass
    return out


# ---------- armar el correo ----------
def _fecha_cl(f):
    return f"{f[8:10]}/{f[5:7]}/{f[:4]}" if f and len(f) >= 10 else f


def _gb(b):
    return f"{(b or 0) / 1e9:,.1f} GB".replace(",", "X").replace(".", ",").replace("X", ".")


def _mb(m):
    """MB → texto corto: 950 MB, 5,2 GB"""
    m = float(m or 0)
    t = f"{m / 1024:,.1f} GB" if m >= 1024 else f"{m:,.0f} MB"
    return t.replace(",", "X").replace(".", ",").replace("X", ".")


def _linea_frio(nom, p, fecha, avisos, lineas):
    """Solo el día que se pasaron estudios al disco frío (día 1 de cada mes) o si hubo problemas."""
    u = (p.get("frio") or {}).get("ultimo")
    if not u or (u.get("fecha") or "")[:10] < fecha:
        return
    txt = (f"{nom}: se pasaron al disco frío {u.get('estudios', 0)} estudios de meses anteriores "
           f"({_gb(u.get('bytes') or 0)}) · {u.get('esperan', 0)} siguen en el disco rápido esperando informe")
    lineas.append(txt)
    if u.get("errores"):
        avisos.append(f"{nom}: al pasar estudios al disco frío hubo {u['errores']} tandas con problemas "
                      f"(se reintenta el próximo mes; detalle: /var/log/pacs-disco-frio.log)")


def _linea_compresion(nom, p, fecha, avisos, lineas):
    c = p.get("compresion")
    total = f"imágenes guardadas: {_mb(p['imagenes_mb'])}" if p.get("imagenes_mb") is not None else ""
    if not c:
        if total:
            lineas.append(f"{nom}: {total} · compresión: sin datos todavía")
        return
    hecha = (c.get("fecha") or "")[:10]
    vieja = hecha < date.today().isoformat()      # la compresión corre a las 02:00, antes del correo de las 08:00
    if c.get("imagenes"):
        a, d = (c.get("antes") or 0) / 1048576, (c.get("despues") or 0) / 1048576
        ahorro = round(100 * (1 - d / a)) if a else 0
        txt = f"compresión de la noche: {c['imagenes']} imágenes de {c.get('estudios', 0)} estudios, " \
              f"{_mb(a)} → {_mb(d)} (−{ahorro} %)"
    else:
        txt = "compresión de la noche: no había imágenes nuevas por comprimir"
    partes = [txt]
    if c.get("excluidas"):
        partes.append(f"sin comprimir a propósito ({', '.join('CR Fujifilm' if x == 'FUJI' else x.title() for x in c.get('excluir') or [])}): "
                      f"{_mb((c.get('excluidas_bytes') or 0) / 1048576)}")
    if total:
        partes.append(total)
    if c.get("avisos"):
        partes.append(f"{c['avisos']} imágenes con aviso")
    if vieja:
        partes[0] = f"la compresión no corrió anoche (la última fue el {_fecha_cl(hecha)})"
    (avisos if vieja else lineas).append(f"{nom}: " + " · ".join(partes))


def _pesos(n):
    n = round(n or 0)
    return ("-" if n < 0 else "") + "$" + f"{abs(n):,}".replace(",", ".")


EQUIPOS = {"tc": "TC", "rx": "RX", "eco": "Eco"}


DIAS_SEMANA = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def _dia_cl(iso):
    """'2026-11-13' -> 'viernes 13/11/2026'."""
    try:
        d = date.fromisoformat(iso)
        return f"{DIAS_SEMANA[d.weekday()]} {d:%d/%m/%Y}"
    except (TypeError, ValueError):
        return iso or ""


def _texto_deposito(tj):
    """Depósito estimado de las ventas con tarjeta (comisión aproximada del proveedor, ej. Klap)."""
    deps = tj.get("depositos") or []
    if len(deps) > 3:      # semana o mes: el total y entre qué días
        cuando = f"{len(deps)} depósitos, entre el {_dia_cl(deps[0]['fecha'])} y el {_dia_cl(deps[-1]['fecha'])}"
    else:
        cuando = " · ".join(f"{_dia_cl(d['fecha'])}" + (f" {_pesos(d['neto'])}" if len(deps) > 1 else "") for d in deps)
    return (f"tarjetas {_pesos(tj.get('bruto'))} − comisión {tj.get('proveedor') or ''} {_pesos(tj.get('comision'))}"
            + (f" − IVA {_pesos(tj.get('iva'))}" if tj.get("iva") else "")
            + f" → debería depositarse {_pesos(tj.get('neto'))} " + ("en " if len(deps) > 3 else "el ") + f"{cuando} (aproximado)")


def _total_dia(c):
    """Total del día: lo recaudado en caja, lo que bonifican los bonos (Fonasa/isapre) y lo que pagan los seguros complementarios."""
    return (c.get("recaudado") or 0) + (c.get("bonificacion") or 0) + ((c.get("seguros") or {}).get("monto") or 0)


def _caja(nom, c, avisos):
    """Líneas de caja de un centro (y avisos si la caja no se cerró o hay diferencia)."""
    if not c:
        return []
    if c.get("error"):
        avisos.append(f"{nom}: no se pudo leer la caja ({c['error']})")
        return []
    if not c.get("atenciones") and not c.get("cierre"):
        return [f"{nom}: sin pagos registrados"]
    # Total del día y su desglose: cada medio de pago y los bonos (la suma da el total)
    desglose = [(k, v["monto"]) for k, v in sorted(c.get("por_medio", {}).items(), key=lambda x: -x[1]["monto"]) if v["monto"]]
    if c.get("bonificacion"):
        desglose.append(("Bonos (bonificación)", c.get("bonificacion")))
    sg = c.get("seguros") or {}
    if sg.get("monto"):
        desglose.append((f"Seguros complementarios, por cobrar ({sg.get('cantidad', 0)})", sg.get("monto")))
    prev = ", ".join(f"{k} {v['cantidad']}" for k, v in sorted(c.get("por_prevision", {}).items()))
    nombres = c.get("nombres") or {}
    eq = ", ".join(f"{EQUIPOS.get(k) or nombres.get(k) or k} {_pesos((v.get('monto') or 0) + (v.get('bonificacion') or 0))}"
                   for k, v in sorted(c.get("por_equipo", {}).items()))
    out = [f"{nom}: Total del día {_pesos(_total_dia(c))} en {c.get('atenciones', 0)} atenciones"]
    out += [f"{nom} ·   • {k}: {_pesos(m)}" for k, m in desglose]
    bx = c.get("bonos_externos") or {}
    if bx.get("cantidad"):
        out.append(f"{nom} · de los bonos, {bx['cantidad']} externo{'s' if bx['cantidad'] != 1 else ''} (comprado{'s' if bx['cantidad'] != 1 else ''} en Fonasa): {_pesos(bx.get('monto'))}")
    if c.get("descuentos"):
        out.append(f"{nom} · descuentos aplicados: {_pesos(c.get('descuentos'))} (ya restados del total)")
    if eq:
        out.append(f"{nom} · por equipo: {eq}")
    if prev:
        out.append(f"{nom} · previsión: {prev}")
    ctr = c.get("contraste") or {}
    if ctr.get("cantidad"):
        out.append(f"{nom} · medio de contraste: {ctr['cantidad']} · {_pesos(ctr.get('monto'))} (incluido en el total)")
    tj = c.get("tarjetas")
    if tj and tj.get("neto"):
        out.append(f"{nom} · {_texto_deposito(tj)}")
    if c.get("anulados"):
        out.append(f"{nom} · {c['anulados']} pago{'s' if c['anulados'] != 1 else ''} anulado{'s' if c['anulados'] != 1 else ''}")
    dias = c.get("por_dia")
    if dias is not None:          # semana o mes: cierres por día en vez del cierre del día
        con = [d for d in dias if d.get("atenciones")]
        sin = [d for d in con if not d.get("cerrada")]
        out.append(f"{nom} · {len(con)} días con atención, {len(con) - len(sin)} con caja cerrada")
        if sin:
            avisos.append(f"{nom}: {len(sin)} día{'s' if len(sin) != 1 else ''} sin cierre de caja ("
                          + ", ".join(_fecha_cl(d['fecha'])[:5] for d in sin) + ")")
        if c.get("diferencias"):
            avisos.append(f"{nom}: diferencias de caja en el período por {_pesos(c['diferencias'])}")
        return out
    if c.get("cajas"):            # varias cajas, cada una con su cierre
        for cj in c["cajas"]:
            n2 = f"{nom} · caja {cj['nombre']}"
            ci = cj.get("cierre")
            if ci:
                dif = ci.get("diferencia") or 0
                out.append(f"{n2}: {_pesos(cj.get('recaudado'))} · cerrada{(' por ' + ci['por']) if ci.get('por') else ''}"
                           + (" · sin diferencia" if not dif else f" · diferencia {_pesos(dif)}"))
                if dif:
                    avisos.append(f"{n2}: diferencia de caja de {_pesos(dif)} ({'sobra' if dif > 0 else 'falta'} efectivo)"
                                  + (f" · {ci['observaciones']}" if ci.get("observaciones") else ""))
            elif cj.get("atenciones"):
                out.append(f"{n2}: {_pesos(cj.get('recaudado'))} · sin cerrar")
                avisos.append(f"{n2}: no se cerró (efectivo esperado {_pesos(cj.get('efectivo_esperado'))})")
        return out
    ci = c.get("cierre")
    if ci:
        dif = ci.get("diferencia") or 0
        txt = (f"Cierre de caja{(' por ' + ci['por']) if ci.get('por') else ''}: efectivo esperado "
               f"{_pesos(c.get('efectivo_esperado'))}, contado {_pesos(ci.get('efectivo_contado'))}")
        if dif:
            avisos.append(f"{nom}: diferencia de caja de {_pesos(dif)} ({'sobra' if dif > 0 else 'falta'} efectivo)"
                          + (f" · {ci['observaciones']}" if ci.get("observaciones") else ""))
        out.append(f"{nom} · {txt}" + (" · sin diferencia" if not dif else ""))
    elif c.get("atenciones"):
        avisos.append(f"{nom}: la caja del día no se cerró (efectivo esperado {_pesos(c.get('efectivo_esperado'))})")
    return out


def armar(info):
    """Devuelve (asunto, texto, html) a partir del JSON que arma `pacs resumen`."""
    fecha = info.get("fecha", date.today().isoformat())
    avisos, lineas = [], []
    srv = info.get("servidor", {})
    total, usado = srv.get("disco_total") or 0, srv.get("disco_usado") or 0
    pct = round(100 * usado / total) if total else 0
    (avisos if pct >= 80 else lineas).append(
        f"Disco del servidor: {pct} % usado ({_gb(total - usado)} libres de {_gb(total)})")
    ft, fu = srv.get("frio_total") or 0, srv.get("frio_usado") or 0
    if ft:
        fpct = round(100 * fu / ft)
        (avisos if fpct >= 80 else lineas).append(
            f"Disco frío (HDD): {fpct} % usado ({_gb(ft - fu)} libres de {_gb(ft)})")
    r = info.get("respaldo") or {}
    if not r.get("configurado"):
        avisos.append("Respaldo externo: no está configurado")
    elif r.get("estado", "").startswith("ok"):
        partes = r["estado"].split()
        cuando = f"{_fecha_cl(partes[1])} {partes[2][:5]}" if len(partes) >= 3 else ""
        viejo = len(partes) >= 2 and partes[1] < (datetime.strptime(fecha, "%Y-%m-%d").date() - timedelta(days=1)).isoformat()
        (avisos if viejo else lineas).append(f"Respaldo externo: último OK el {cuando}" + (" (hace más de un día)" if viejo else ""))
    else:
        avisos.append(f"Respaldo externo: falló ({r.get('estado') or 'sin datos'})")
    for c in info.get("contenedores_caidos", []):
        avisos.append(f"Servicio detenido: {c}")
    for p in info.get("pacs", []):
        nom = p.get("centro") or p.get("nombre", "")
        if p.get("error_pacs") or p.get("error_db"):
            avisos.append(f"{nom}: no se pudo revisar ({p.get('error_pacs') or p.get('error_db')})")
            continue
        eq = ", ".join(f"{k} {v}" for k, v in sorted(p.get("por_equipo", {}).items())) or "sin estudios"
        lineas.append(f"{nom}: {p.get('estudios', 0)} estudios ({eq}) · {p.get('citas_dia', 0)} citas en la agenda · "
                      f"{p.get('validados_dia', 0)} informes validados")
        pend = p.get("por_validar", 0) + p.get("dictados_pendientes", 0)
        if pend:
            lineas.append(f"{nom}: {p.get('dictados_pendientes', 0)} dictados por transcribir · "
                          f"{p.get('por_validar', 0)} informes por validar")
        _linea_compresion(nom, p, fecha, avisos, lineas)
        _linea_frio(nom, p, fecha, avisos, lineas)
        if p.get("visor_falla"):
            avisos.append(f"{nom}: {len(p['visor_falla'])} estudios del día que el visor diagnóstico no abre")
        hoy = datetime.strptime(fecha, "%Y-%m-%d").date()
        for equipo, ult in sorted(p.get("ultimo_envio", {}).items()):
            dias = (hoy - datetime.strptime(ult, "%Y-%m-%d").date()).days
            if dias >= DIAS_SIN_ENVIO:
                avisos.append(f"{nom}: el equipo {equipo} no envía imágenes desde el {_fecha_cl(ult)} ({dias} días)")
    caja = []
    for p in info.get("pacs", []):
        caja += _caja(p.get("centro") or p.get("nombre", ""), p.get("caja"), avisos)
    asunto = (f"⚠️ {len(avisos)} aviso{'s' if len(avisos) != 1 else ''}" if avisos else "✅ Todo OK") + \
        f" · Estado de los sistemas {_fecha_cl(fecha)}"
    texto = f"Estado de los sistemas · {_fecha_cl(fecha)}\n\n" + \
        "".join(f"⚠️ {a}\n" for a in avisos) + "".join(f"✅ {x}\n" for x in lineas) + \
        (("\nCaja\n" + "".join(f"💵 {x}\n" for x in caja)) if caja else "") + \
        f"\nVersión {info.get('version', '')} · © 2026 Raxio by MSC26\n"
    filas = "".join(f'<tr><td style="padding:6px 8px;vertical-align:top">⚠️</td><td style="padding:6px 8px;color:#9A3412">'
                    f'<b>{html.escape(a)}</b></td></tr>' for a in avisos) + \
        "".join(f'<tr><td style="padding:6px 8px;vertical-align:top">✅</td><td style="padding:6px 8px">{html.escape(x)}</td></tr>'
                for x in lineas)
    cuerpo = (f'<div style="font-family:system-ui,Segoe UI,Arial,sans-serif;font-size:15px;color:#1E293B;max-width:640px">'
              f'<h2 style="font-size:18px;margin:0 0 12px">Estado de los sistemas · {_fecha_cl(fecha)}</h2>'
              f'<table style="border-collapse:collapse;width:100%">{filas}</table>'
              + (f'<h3 style="font-size:16px;margin:18px 0 6px">Caja</h3><table style="border-collapse:collapse;width:100%">'
                 + "".join(f'<tr><td style="padding:5px 8px;vertical-align:top">💵</td><td style="padding:5px 8px">{html.escape(x)}</td></tr>'
                           for x in caja) + '</table>' if caja else '') +
              f'<p style="color:#64748B;font-size:12px;margin-top:16px">Versión {html.escape(info.get("version", ""))}'
              f' · © 2026 Raxio by MSC26</p></div>')
    return asunto, texto, cuerpo


MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]


def _titulos_caja(info):
    """(título, nombre corto para el asunto, nombre del PDF) según sea día, semana o mes."""
    fecha, desde, hasta = info.get("fecha", ""), info.get("desde") or info.get("fecha", ""), info.get("hasta") or info.get("fecha", "")
    per = info.get("periodo") or ""
    if per == "semana":
        t = f"Caja semanal · {_fecha_cl(desde)[:5]} al {_fecha_cl(hasta)}"
        return t, t, f"caja-semana-{desde}.pdf"
    if per == "mes":
        m = f"{MESES[int(desde[5:7]) - 1]} {desde[:4]}" if len(desde) >= 7 else desde
        t = f"Caja de {m}" + ("" if (date.fromisoformat(hasta) + timedelta(days=1)).day == 1 else f" (al {_fecha_cl(hasta)})")
        return t, t, f"caja-mes-{desde[:7]}.pdf"
    return f"Caja del día · {_fecha_cl(fecha)}", f"Caja {_fecha_cl(fecha)}", f"caja-{fecha}.pdf"


def _fila_caja(t):
    """Fila del correo de caja: el total destacado y el desglose (efectivo, débito, bonos…) con sangría."""
    if t.startswith("Total del día"):
        return f'<tr><td style="padding:6px 8px;font-size:16px"><b>{html.escape(t)}</b></td></tr>'
    if t.startswith("• "):
        k, _, v = t[2:].partition(": ")
        return (f'<tr><td style="padding:2px 8px 2px 28px"><span style="display:inline-block;min-width:190px">{html.escape(k)}</span>'
                f'<b>{html.escape(v)}</b></td></tr>')
    return f'<tr><td style="padding:4px 8px;color:#475569">{html.escape(t)}</td></tr>'


def armar_caja(info):
    """(asunto, texto, html) del correo de caja de las 20:00: la caja del día de cada centro."""
    fecha = info.get("fecha", date.today().isoformat())
    avisos, bloques, total, aten = [], [], 0, 0
    for p in info.get("pacs", []):
        nom = p.get("centro") or "Centro"
        lineas = _caja(nom, p.get("caja"), avisos)
        c = p.get("caja") or {}
        total += _total_dia(c)
        aten += c.get("atenciones") or 0
        if lineas:
            bloques.append((nom, lineas))
    titulo, corto, _ = _titulos_caja(info)
    asunto = (f"⚠️ {corto} · {len(avisos)} aviso{'s' if len(avisos) != 1 else ''}" if avisos
              else f"💵 {corto}") + f" · {_pesos(total)}"
    texto = f"{titulo}\n\nTotal del día de los centros: {_pesos(total)} en {aten} atenciones\n\n" + \
        "".join(f"⚠️ {a}\n" for a in avisos) + \
        "".join("\n" + "".join(f"💵 {x}\n" for x in ls) for _, ls in bloques) + \
        f"\nVersión {info.get('version', '')} · © 2026 Raxio by MSC26\n"
    filas_av = "".join(f'<tr><td style="padding:6px 8px">⚠️</td><td style="padding:6px 8px;color:#9A3412"><b>'
                       f'{html.escape(a)}</b></td></tr>' for a in avisos)
    cuerpo = (f'<div style="font-family:system-ui,Segoe UI,Arial,sans-serif;font-size:15px;color:#1E293B;max-width:640px">'
              f'<h2 style="font-size:18px;margin:0 0 4px">{html.escape(titulo)}</h2>'
              f'<p style="margin:0 0 12px;font-size:16px">Total del día de los centros: <b>{_pesos(total)}</b> en {aten} atenciones</p>'
              + (f'<table style="border-collapse:collapse;width:100%">{filas_av}</table>' if avisos else '')
              + "".join(f'<h3 style="font-size:16px;margin:16px 0 4px">{html.escape(nom)}</h3><table style="border-collapse:collapse;width:100%">'
                        + "".join(_fila_caja(x.split(nom, 1)[-1].lstrip(" ·:")) for x in ls) + '</table>' for nom, ls in bloques)
              + f'<p style="color:#64748B;font-size:12px;margin-top:16px">Versión {html.escape(info.get("version", ""))} · © 2026 Raxio by MSC26</p></div>')
    return asunto, texto, cuerpo


def pdf_caja(info):
    """PDF de la caja del día: resumen y detalle de cada pago, por centro (A4 horizontal)."""
    import io
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    titulo_doc, _, _ = _titulos_caja(info)
    AZUL, GRIS, ROJO = colors.HexColor("#1E3A5F"), colors.HexColor("#F1F5F9"), colors.HexColor("#9A3412")
    st = {"t": ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=16, leading=20, textColor=AZUL, spaceAfter=4),
          "h": ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=12.5, textColor=AZUL, spaceBefore=10, spaceAfter=4),
          "n": ParagraphStyle("n", fontName="Helvetica", fontSize=9.5, leading=12),
          "c": ParagraphStyle("c", fontName="Helvetica", fontSize=8, leading=9.5),
          "a": ParagraphStyle("a", fontName="Helvetica-Bold", fontSize=9.5, leading=12, textColor=ROJO)}
    e = lambda x: html.escape(str(x or ""))  # noqa: E731
    total = sum(_total_dia(p.get("caja") or {}) for p in info.get("pacs", []))
    aten = sum((p.get("caja") or {}).get("atenciones") or 0 for p in info.get("pacs", []))
    flow = [Paragraph(e(titulo_doc), st["t"]),
            Paragraph(f"Total del día de los centros: <b>{_pesos(total)}</b> en {aten} atenciones (recaudado en caja + bonos)", st["n"])]

    def tabla(filas, anchos, cab=True, num_desde=None, estilos=()):
        t = Table(filas, colWidths=anchos, repeatRows=1 if cab else 0, hAlign="LEFT")
        ts = [("FONT", (0, 0), (-1, -1), "Helvetica", 8.5), ("VALIGN", (0, 0), (-1, -1), "TOP"),
              ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#CBD5E1")),
              ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]
        if cab:
            ts += [("BACKGROUND", (0, 0), (-1, 0), GRIS), ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8.5)]
        if num_desde is not None:
            ts.append(("ALIGN", (num_desde, 0), (-1, -1), "RIGHT"))
        t.setStyle(TableStyle(ts + list(estilos)))
        return t

    for p in info.get("pacs", []):
        nom, c = p.get("centro") or "Centro", p.get("caja") or {}
        flow.append(Paragraph(e(nom), st["h"]))
        if c.get("error"):
            flow.append(Paragraph(f"No se pudo leer la caja: {e(c['error'])}", st["a"]))
            continue
        ci = c.get("cierre")
        if not c.get("atenciones") and not ci and not c.get("pagos"):
            flow.append(Paragraph("Sin pagos registrados.", st["n"]))
            continue
        dias = c.get("por_dia")
        if dias is not None:      # semana o mes
            con = [d for d in dias if d.get("atenciones")]
            cerr = [d for d in con if d.get("cerrada")]
            ultima = ["Días con caja cerrada", f"{len(cerr)} de {len(con)}", "Diferencias", _pesos(c.get("diferencias"))]
        else:
            ultima = ["Efectivo contado", _pesos(ci["efectivo_contado"]) if ci else "caja sin cerrar",
                      "Diferencia", _pesos(ci["diferencia"]) if ci else "—"]
        ctr = c.get("contraste") or {}
        res = [["Atenciones", c.get("atenciones", 0), "Total del día", _pesos(_total_dia(c))],
               ["Recaudado", _pesos(c.get("recaudado")), "Bonificación", _pesos(c.get("bonificacion"))],
               ["Efectivo esperado", _pesos(c.get("efectivo_esperado")), "Descuentos", _pesos(c.get("descuentos"))],
               ultima] + ([["Medio de contraste", f"{ctr['cantidad']} · {_pesos(ctr.get('monto'))}", "", ""]] if ctr.get("cantidad") else []) \
            + ([["Seguros (por cobrar)", f"{(c.get('seguros') or {}).get('cantidad', 0)} · {_pesos((c.get('seguros') or {}).get('monto'))}", "", ""]]
               if (c.get("seguros") or {}).get("monto") else [])
        flow.append(tabla(res, [38 * mm, 32 * mm, 30 * mm, 32 * mm], cab=False,
                          estilos=[("FONT", (0, 0), (0, -1), "Helvetica-Bold", 8.5), ("FONT", (2, 0), (2, -1), "Helvetica-Bold", 8.5),
                                   ("ALIGN", (1, 0), (1, -1), "RIGHT"), ("ALIGN", (3, 0), (3, -1), "RIGHT")]))
        if ci and ci.get("diferencia"):
            flow.append(Paragraph(f"Diferencia de caja: {_pesos(ci['diferencia'])}"
                                  + (f" · {e(ci.get('observaciones'))}" if ci.get("observaciones") else ""), st["a"]))
        tj = c.get("tarjetas")
        if tj and tj.get("bruto"):
            fil = [["Tarjetas " + (tj.get("proveedor") or ""), "N°", "Ventas", "Comisión", "Descuento"]]
            for k, n in (("debito", "Débito"), ("credito", "Crédito")):
                x = tj.get(k) or {}
                if x.get("cantidad"):
                    fijo = (f" + {str(tj['fijo_uf']).replace('.', ',')} UF" if tj.get("fijo_uf")
                            else f" + {_pesos(tj.get('fijo'))}" if tj.get("fijo") else "")
                    tasa = f"{str(x.get('tasa')).replace('.', ',')} %" + fijo
                    fil.append([n, x["cantidad"], _pesos(x["bruto"]), tasa, "-" + _pesos(x["comision"])])
            if tj.get("iva"):
                fil.append(["IVA de la comisión", "", "", "19 %", "-" + _pesos(tj["iva"])])
            deps = tj.get("depositos") or []
            cuando = "<br/>".join(e(_dia_cl(d["fecha"])) + (f": {_pesos(d['neto'])}" if len(deps) > 1 else "") for d in deps)
            caja = Table([[Paragraph("DEBERÍA DEPOSITARSE (APROX.)", st["c"])],
                          [Paragraph(f"<b>{_pesos(tj.get('neto'))}</b>", ParagraphStyle("dep", fontName="Helvetica", fontSize=15, leading=18))],
                          [Paragraph(cuando, st["c"])]], colWidths=[62 * mm],
                         style=[("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#E1F0EE")), ("LEFTPADDING", (0, 0), (-1, -1), 8),
                                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)])
            flow += [Spacer(1, 6), Table([[tabla(fil, [34 * mm, 10 * mm, 24 * mm, 28 * mm, 24 * mm], estilos=[("ALIGN", (1, 0), (2, -1), "RIGHT"), ("ALIGN", (4, 0), (4, -1), "RIGHT")]), caja]],
                                         hAlign="LEFT", style=[("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                                               ("RIGHTPADDING", (0, 0), (-1, -1), 10)])]
        partes = []
        for titulo, k in (("Medio de pago", "por_medio"), ("Equipo", "por_equipo"), ("Previsión", "por_prevision")):
            filas = [[titulo, "N°", "Monto"]] + [[EQUIPOS.get(n, n) if k == "por_equipo" else n, v["cantidad"], _pesos(v["monto"])]
                                                  for n, v in sorted((c.get(k) or {}).items(), key=lambda x: -x[1]["monto"])]
            if len(filas) > 1:
                partes.append(tabla(filas, [34 * mm, 12 * mm, 26 * mm], num_desde=1))
        if partes:
            flow += [Spacer(1, 5), Table([partes], hAlign="LEFT", style=[("VALIGN", (0, 0), (-1, -1), "TOP"),
                                                                         ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                                                         ("RIGHTPADDING", (0, 0), (-1, -1), 10)])]
        if dias:
            DS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]
            fil = [["Día", "Atenciones", "Recaudado", "Efectivo esperado", "Cierre", "Diferencia"]]
            for d in dias:
                dd = date.fromisoformat(d["fecha"])
                fil.append([f"{DS[dd.weekday()]} {dd:%d/%m}", d.get("atenciones", 0), _pesos(d.get("recaudado")),
                            _pesos(d.get("efectivo_esperado")), "cerrada" if d.get("cerrada") else ("sin cerrar" if d.get("atenciones") else "—"),
                            _pesos(d["diferencia"]) if d.get("diferencia") else "—"])
            fil.append(["Total", c.get("atenciones", 0), _pesos(c.get("recaudado")), _pesos(c.get("efectivo_esperado")), "",
                        _pesos(c.get("diferencias")) if c.get("diferencias") else "—"])
            flow += [Spacer(1, 6), Paragraph("Por día", st["n"]),
                     tabla(fil, [24 * mm, 22 * mm, 28 * mm, 32 * mm, 22 * mm, 24 * mm], num_desde=1,
                           estilos=[("ALIGN", (4, 0), (4, -1), "LEFT"), ("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 8.5)])]
        pagos = c.get("pagos") or []
        if pagos:
            filas = [["Hora", "Paciente", "RUT", "Examen", "Previsión", "Medio de pago", "Valor", "Bonif.", "Desc.", "Pagó", "Boleta / bono"]]
            anul = []
            for i, x in enumerate(pagos, 1):
                filas.append([x.get("hora", ""), Paragraph(e(x.get("paciente")), st["c"]), x.get("rut", ""),
                              Paragraph(e(x.get("examen")), st["c"]), x.get("prevision", ""), Paragraph(e(x.get("medio")), st["c"]),
                              _pesos(x.get("valor")), _pesos(x.get("bonificacion")),
                              _pesos(x.get("descuento")) if x.get("descuento") else "", _pesos(x.get("copago")),
                              Paragraph(e(" · ".join(v for v in (x.get("boleta"), x.get("folio_bono"),
                                                         (f"contraste {_pesos(x['contraste'])}" + (f" bol. {x['boleta_contraste']}" if x.get("boleta_contraste") else ""))
                                                         if x.get("contraste") else "") if v)
                                          + (f" ANULADO: {x.get('motivo_anulacion')}" if x.get("anulado") else "")), st["c"])])
                if x.get("anulado"):
                    anul.append(("TEXTCOLOR", (0, i), (-1, i), colors.HexColor("#94A3B8")))
            flow += [Spacer(1, 6), Paragraph(f"Detalle de pagos ({len(pagos)})", st["n"]),
                     tabla(filas, [11 * mm, 44 * mm, 21 * mm, 50 * mm, 20 * mm, 36 * mm, 18 * mm, 18 * mm, 14 * mm, 18 * mm, 27 * mm],
                           estilos=[("ALIGN", (6, 0), (9, -1), "RIGHT")] + anul)]
        elif dias is None:        # en semana y mes no va la lista de pacientes
            flow.append(Paragraph("Sin pagos registrados.", st["n"]))

    def pie(canvas, doc):
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#64748B"))
        canvas.drawString(12 * mm, 8 * mm, f"{titulo_doc} · versión {info.get('version', '')} · © 2026 Raxio by MSC26")
        canvas.drawRightString(landscape(A4)[0] - 12 * mm, 8 * mm, f"Página {doc.page}")

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm, topMargin=12 * mm,
                            bottomMargin=14 * mm, title=titulo_doc, author="© 2026 Raxio by MSC26")
    doc.build(flow, onFirstPage=pie, onLaterPages=pie)
    return buf.getvalue()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("accion", choices=["datos", "enviar", "caja", "aviso", "probar"])
    ap.add_argument("--fecha", default=date.today().isoformat())
    ap.add_argument("--para", default="")
    ap.add_argument("--asunto", default="")
    a = ap.parse_args()
    try:
        if a.accion == "datos":
            print(json.dumps(datos(a.fecha)))
        elif a.accion == "enviar":
            asunto, texto, cuerpo = armar(json.load(sys.stdin))
            correo.enviar_mensaje(a.para, asunto, texto, cuerpo, nombre_remitente="Sistemas HISRIS")
            print(f"Resumen enviado a {a.para}: {asunto}")
        elif a.accion == "caja":
            info = json.load(sys.stdin)
            asunto, texto, cuerpo = armar_caja(info)
            adjuntos = []
            try:
                adjuntos.append((_titulos_caja(info)[2], pdf_caja(info), "application/pdf"))
            except Exception as e:  # noqa: BLE001 - sin PDF igual se envía el correo
                texto += f"\n(No se pudo armar el PDF: {e})\n"
            correo.enviar_mensaje(a.para, asunto, texto, cuerpo, nombre_remitente="Caja HISRIS", adjuntos=adjuntos)
            print(f"Caja enviada a {a.para}: {asunto}")
        elif a.accion == "aviso":
            texto = sys.stdin.read().strip()
            correo.enviar_mensaje(a.para, f"⚠️ {a.asunto}", texto + "\n\n© 2026 Raxio by MSC26", nombre_remitente="Sistemas HISRIS")
            print(f"Aviso enviado a {a.para}")
        elif a.accion == "probar":
            correo.enviar_mensaje(a.para, "✅ Prueba del correo de los sistemas",
                                  "El correo saliente del PACS funciona. Desde ahora te llegará el resumen diario.\n\n© 2026 Raxio by MSC26",
                                  nombre_remitente="Sistemas HISRIS")
            print(f"Correo de prueba enviado a {a.para}")
    except correo.CorreoError as e:
        print(f"Error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
