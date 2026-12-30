"""Integración con la agenda: órdenes, worklist DICOM, estados y portal del paciente.

La agenda envía cada cita como una "orden" con su número de acceso (AccessionNumber). Con eso:
  - se escribe la lista de trabajo (worklist) que leen los equipos: el tecnólogo elige al paciente
    en el equipo y el estudio llega al PACS con el mismo número de acceso;
  - el estudio queda unido a la cita, y la agenda ve el avance (imágenes, informado, entregado);
  - el paciente entra con su RUT y la clave que le dieron al pagar, y ve sus exámenes.

Variables:
  INTEGRACION_TOKEN   clave compartida con la agenda (la misma en ambos lados). Vacía = desactivada.
  WORKLIST_DIR        carpeta compartida con Orthanc (plugin Worklists). Vacía = sin worklist.
  MWL_MODALIDAD_TC / _RX / _ECO   modalidad DICOM de cada equipo (CT, CR, US por defecto)
  MWL_AET_TC / _RX / _ECO         AE Title del equipo, si se quiere que cada uno vea solo lo suyo
  MWL_INCLUIR         "llegados" (por defecto: pagados o marcados como llegó) o "todos"
  MWL_CHARSET         juego de caracteres del worklist (ISO_IR 100 = latín, sirve para tildes y ñ)
"""
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import unicodedata
import uuid
from datetime import date, datetime, timedelta

from flask import abort, flash, jsonify, make_response, redirect, render_template, request, session, url_for

from config import Config
from core import app, centro_info, link_vigente, login_requerido, nuevo_link, pacs, registrar, usuario_actual
from db import ahora, auditar, get_db

TOKEN = os.environ.get("INTEGRACION_TOKEN", "").strip()
WORKLIST_DIR = os.environ.get("WORKLIST_DIR", "").strip()
MODALIDAD = {"tc": os.environ.get("MWL_MODALIDAD_TC", "CT") or "CT",
             "rx": os.environ.get("MWL_MODALIDAD_RX", "CR") or "CR",
             "eco": os.environ.get("MWL_MODALIDAD_ECO", "US") or "US"}
AET_EQUIPO = {k: (os.environ.get(f"MWL_AET_{k.upper()}", "") or "").strip()[:16] for k in ("tc", "rx", "eco")}
MWL_INCLUIR = (os.environ.get("MWL_INCLUIR", "llegados") or "llegados").strip().lower()
MWL_CHARSET = os.environ.get("MWL_CHARSET", "ISO_IR 100") or "ISO_IR 100"
MWL_DIAS = int(os.environ.get("MWL_DIAS", "1") or 1)          # hoy y los N días siguientes
PORTAL_MINUTOS = int(os.environ.get("PORTAL_MINUTOS", "60") or 60)

SCHEMA = """
CREATE TABLE IF NOT EXISTS ordenes (
    accesion TEXT PRIMARY KEY,
    cita_id INTEGER,
    fecha TEXT NOT NULL, hora TEXT DEFAULT '', duracion INTEGER DEFAULT 15,
    equipo TEXT DEFAULT '', modalidad TEXT DEFAULT '',
    paciente TEXT DEFAULT '', rut TEXT DEFAULT '', rut_norm TEXT DEFAULT '', fecha_nac TEXT DEFAULT '',
    email TEXT DEFAULT '', telefono TEXT DEFAULT '', medico TEXT DEFAULT '', prevision TEXT DEFAULT '',
    examen TEXT DEFAULT '', examenes TEXT DEFAULT '', notas TEXT DEFAULT '',
    estado_agenda TEXT DEFAULT '', pagado INTEGER NOT NULL DEFAULT 0, eliminada INTEGER NOT NULL DEFAULT 0,
    estudio_id TEXT DEFAULT '',                  -- estudio de Orthanc unido por número de acceso
    visto_portal TEXT DEFAULT '',                -- primera vez que el paciente abrió el informe en línea
    recibido TEXT NOT NULL, actualizado TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ordenes_rut ON ordenes(rut_norm);
CREATE INDEX IF NOT EXISTS ix_ordenes_fecha ON ordenes(fecha);
CREATE INDEX IF NOT EXISTS ix_ordenes_estudio ON ordenes(estudio_id);

-- Estudios unidos a cada orden. Una cita con varios exámenes (ej. RX de columna, pelvis y rodilla) puede
-- llegar como varios estudios: todos quedan unidos a la misma cita. ordenes.estudio_id guarda el primero.
CREATE TABLE IF NOT EXISTS orden_estudios (
    estudio_id TEXT PRIMARY KEY,
    accesion TEXT NOT NULL,
    como TEXT DEFAULT '',
    unido_en TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_orden_estudios_acc ON orden_estudios(accesion);

-- Consultas médicas y documentos (recetas, órdenes de exámenes...) del módulo clínico de la agenda, solo para
-- mostrarlos al paciente en el portal. No entran a la lista de trabajo. html: copia del documento tal como se imprimió.
CREATE TABLE IF NOT EXISTS portal_clinica (
    clave TEXT PRIMARY KEY,
    rut_norm TEXT NOT NULL,
    tipo TEXT NOT NULL,
    fecha TEXT NOT NULL, hora TEXT DEFAULT '',
    titulo TEXT DEFAULT '', profesional TEXT DEFAULT '', especialidad TEXT DEFAULT '',
    estado TEXT DEFAULT '', codigo TEXT DEFAULT '', anulado INTEGER NOT NULL DEFAULT 0,
    html TEXT DEFAULT '',
    datos TEXT DEFAULT '',
    actualizado TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_portal_clinica_rut ON portal_clinica(rut_norm);

-- Clave del paciente para el portal (la crea la agenda al pagar; aquí solo llega el hash)
CREATE TABLE IF NOT EXISTS portal_pacientes (
    rut_norm TEXT PRIMARY KEY,
    clave_hash TEXT NOT NULL,
    actualizado TEXT NOT NULL
);
"""


def preparar_db():
    import sqlite3
    path = os.path.join(Config.DATA_DIR, "informes.db")
    con = sqlite3.connect(path, timeout=30)
    con.executescript(SCHEMA)
    # borrado_en: el estudio unido se borró del PACS; la agenda vuelve a «sin imágenes» hasta que llegue otro
    cols = {r[1] for r in con.execute("PRAGMA table_info(ordenes)")}
    if "borrado_en" not in cols:
        con.execute("ALTER TABLE ordenes ADD COLUMN borrado_en TEXT DEFAULT ''")
    # medico_id: médico solicitante elegido en la agenda (usuario del PACS con acceso); 0 = escrito a mano
    if "medico_id" not in cols:
        con.execute("ALTER TABLE ordenes ADD COLUMN medico_id INTEGER DEFAULT 0")
    # vistos: cuándo vio el paciente cada sección del portal (para marcar lo nuevo en los accesos)
    if "vistos" not in {r[1] for r in con.execute("PRAGMA table_info(portal_pacientes)")}:
        con.execute("ALTER TABLE portal_pacientes ADD COLUMN vistos TEXT DEFAULT ''")
    # datos: contenido del documento clínico para armar su PDF en el portal
    if "datos" not in {r[1] for r in con.execute("PRAGMA table_info(portal_clinica)")}:
        con.execute("ALTER TABLE portal_clinica ADD COLUMN datos TEXT DEFAULT ''")
    # Uniones anteriores (una orden = un estudio) pasan a la tabla de estudios por orden
    con.execute("""INSERT OR IGNORE INTO orden_estudios (estudio_id, accesion, como, unido_en)
        SELECT estudio_id, accesion, 'anterior', actualizado FROM ordenes WHERE estudio_id != ''""")
    # Exámenes siempre en MAYÚSCULAS (así se ven en los equipos); corrige órdenes antiguas
    for acc, ex, exs in con.execute("SELECT accesion, examen, examenes FROM ordenes").fetchall():
        try:
            lista = json.loads(exs or "[]")
            nueva = json.dumps([dict(e, nombre=str(e.get("nombre") or "").upper()) for e in lista], ensure_ascii=False)
        except (ValueError, AttributeError):
            nueva = exs
        if (ex or "") != (ex or "").upper() or (exs or "[]") != nueva:
            con.execute("UPDATE ordenes SET examen=?, examenes=? WHERE accesion=?", ((ex or "").upper(), nueva, acc))
    con.commit()
    con.close()


preparar_db()


# ------------------------------------------------------------------ utilidades
def norm_rut(rut):
    return re.sub(r"[^0-9kK]", "", str(rut or "")).upper()


def es_pasaporte(clave):
    """Las claves de pacientes extranjeros sin RUT son «P» + el pasaporte (un RUT nunca lleva letras salvo la K final)."""
    return bool(re.fullmatch(r"P[0-9A-Z]{5,}", clave or ""))


def rut_valido(r):
    r = norm_rut(r)
    if not (7 <= len(r) <= 9) or not r[:-1].isdigit():
        return False
    suma, mul = 0, 2
    for d in reversed(r[:-1]):
        suma += int(d) * mul
        mul = 2 if mul == 7 else mul + 1
    res = 11 - suma % 11
    return r[-1] == ("0" if res == 11 else "K" if res == 10 else str(res))


def doc_norm(valor):
    """Clave del paciente: su RUT si es válido; si no, es extranjero y la clave es «P» + el número tal como se escribió
    (solo letras y números). Debe ser igual a docNorm() de la agenda."""
    r = norm_rut(valor)
    if rut_valido(r):
        return r
    s = re.sub(r"[^0-9A-Z]", "", str(valor or "").upper())
    return "P" + s if len(s) >= 5 else r


def doc_base(clave):
    """Extranjero registrado con la casilla «Paciente extranjero» (la agenda guarda «PAS AB123»: clave PPASAB123),
    pero en un equipo sin worklist el tecnólogo escribe solo AB123 (clave PAB123): es el mismo documento."""
    clave = clave or ""
    return "P" + clave[4:] if clave.startswith("PPAS") and len(clave) >= 9 else clave


def doc_claves(clave):
    """Las claves con que puede estar guardado el mismo documento (con y sin «PAS»)."""
    if not es_pasaporte(clave):
        return [clave]
    b = doc_base(clave)
    return list(dict.fromkeys([clave, b, "PPAS" + b[1:]]))


def mismo_doc(a, b):
    return bool(a) and doc_base(a) == doc_base(b)


def doc_ok(clave):
    return len(clave or "") >= 7 or es_pasaporte(clave)


def rut_con_guion(rut_norm):
    if es_pasaporte(rut_norm):
        return rut_norm[1:]
    return f"{rut_norm[:-1]}-{rut_norm[-1]}" if len(rut_norm) >= 2 else rut_norm


def rut_visible(rut_norm):
    """12345678K → 12.345.678-K · PAB123456 → Pasaporte AB123456"""
    if es_pasaporte(rut_norm):
        return "Pasaporte " + re.sub(r"^PAS", "", rut_norm[1:])
    if len(rut_norm) < 2:
        return rut_norm
    cuerpo = rut_norm[:-1]
    return f"{int(cuerpo):,}".replace(",", ".") + "-" + rut_norm[-1] if cuerpo.isdigit() else rut_con_guion(rut_norm)


def verificar_clave_agenda(clave, guardada):
    """Verifica una clave con el formato de la agenda (Node): scrypt$<sal>$<hash hex>."""
    try:
        tipo, sal, h = str(guardada).split("$")
    except ValueError:
        return False
    if tipo != "scrypt" or not sal or not h:
        return False
    calc = hashlib.scrypt(str(clave).encode(), salt=sal.encode(), n=16384, r=8, p=1, dklen=64, maxmem=64 * 1024 * 1024)
    return hmac.compare_digest(calc.hex(), h.lower())


def _token_ok():
    enviado = request.headers.get("Authorization", "")
    enviado = enviado[7:] if enviado.startswith("Bearer ") else ""
    return bool(TOKEN) and secrets.compare_digest(enviado, TOKEN)


def _entero(v):
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


@app.route("/api/integracion/medicos")
def medicos_para_agenda():
    """Médicos del centro (perfil «Médicos solicitantes») para la lista de la cita en la agenda."""
    if not _token_ok():
        abort(404)
    from medicos_solicitantes import medicos_solicitantes
    return jsonify(medicos=[{"id": m["id"], "nombre": m["nombre"]} for m in medicos_solicitantes()])


def _txt(v, n):
    return str(v if v is not None else "").strip()[:n]


# ------------------------------------------------------------------ API para la agenda
@app.route("/api/integracion/ordenes", methods=["POST"])
def recibir_ordenes():
    if not _token_ok():
        abort(404)
    datos = request.get_json(silent=True) or {}
    db = get_db()
    n = 0
    for o in (datos.get("ordenes") or [])[:200]:
        acc = _txt(o.get("accesion"), 16)
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,16}", acc):
            continue
        rn_ag = str(o.get("rut_norm") or "")
        rut_n = rn_ag if re.fullmatch(r"P[0-9A-Z]{5,}|[0-9]*K?", rn_ag) and rn_ag else doc_norm(o.get("rut"))
        examenes = o.get("examenes") if isinstance(o.get("examenes"), list) else []
        fila = {
            "accesion": acc, "cita_id": int(o.get("cita_id") or 0) or None,
            "fecha": _txt(o.get("fecha"), 10), "hora": _txt(o.get("hora"), 5), "duracion": int(o.get("duracion") or 15),
            "equipo": _txt(o.get("equipo"), 5), "modalidad": MODALIDAD.get(_txt(o.get("equipo"), 5), ""),
            "paciente": _txt(o.get("paciente"), 120), "rut": _txt(o.get("rut"), 20), "rut_norm": rut_n,
            "fecha_nac": _txt(o.get("fecha_nac"), 10), "email": _txt(o.get("email"), 120),
            "telefono": _txt(o.get("telefono"), 30), "medico": _txt(o.get("medico"), 120).upper(),
            "medico_id": _entero(o.get("medico_id")),
            "prevision": _txt(o.get("prevision"), 40), "examen": _txt(o.get("examen"), 600).upper(),
            "examenes": json.dumps([{"codigo": _txt(e.get("codigo"), 20), "nombre": _txt(e.get("nombre"), 160).upper()}
                                    for e in examenes[:10] if isinstance(e, dict)], ensure_ascii=False),
            "notas": _txt(o.get("notas"), 2000), "estado_agenda": _txt(o.get("estado"), 20),
            "pagado": 1 if o.get("pagado") else 0, "eliminada": 1 if o.get("eliminada") else 0, "ts": ahora(),
        }
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fila["fecha"]):
            continue
        db.execute("""INSERT INTO ordenes (accesion, cita_id, fecha, hora, duracion, equipo, modalidad, paciente, rut, rut_norm,
                fecha_nac, email, telefono, medico, medico_id, prevision, examen, examenes, notas, estado_agenda, pagado,
                eliminada, recibido, actualizado)
            VALUES (:accesion,:cita_id,:fecha,:hora,:duracion,:equipo,:modalidad,:paciente,:rut,:rut_norm,:fecha_nac,:email,
                :telefono,:medico,:medico_id,:prevision,:examen,:examenes,:notas,:estado_agenda,:pagado,:eliminada,:ts,:ts)
            ON CONFLICT(accesion) DO UPDATE SET cita_id=:cita_id, fecha=:fecha, hora=:hora, duracion=:duracion, equipo=:equipo,
                modalidad=:modalidad, paciente=:paciente, rut=:rut, rut_norm=:rut_norm, fecha_nac=:fecha_nac, email=:email,
                telefono=:telefono, medico=:medico, medico_id=:medico_id, prevision=:prevision, examen=:examen, examenes=:examenes, notas=:notas,
                estado_agenda=:estado_agenda, pagado=:pagado, eliminada=:eliminada, actualizado=:ts""", fila)
        clave = _txt(o.get("clave_hash"), 300)
        if rut_n and clave.startswith("scrypt$"):
            db.execute("""INSERT INTO portal_pacientes (rut_norm, clave_hash, actualizado) VALUES (?,?,?)
                ON CONFLICT(rut_norm) DO UPDATE SET clave_hash=excluded.clave_hash, actualizado=excluded.actualizado""",
                       (rut_n, clave, ahora()))
        unida = db.execute("SELECT * FROM ordenes WHERE accesion=?", (acc,)).fetchone()
        if unida and unida["estudio_id"]:
            aplicar_medico(db, unida)   # cambió el médico en una cita que ya tiene imágenes
        n += 1
    db.commit()
    _worklist_seguro()
    return jsonify(ok=True, recibidas=n)


TIPOS_PORTAL = {"consulta", "receta", "orden", "certificado", "interconsulta", "indicaciones"}


@app.route("/api/integracion/portal", methods=["POST"])
def recibir_portal():
    """Consultas médicas y documentos del módulo clínico de la agenda, para el portal del paciente."""
    if not _token_ok():
        abort(404)
    datos = request.get_json(silent=True) or {}
    db = get_db()
    n = 0
    for r in (datos.get("registros") or [])[:100]:
        if not isinstance(r, dict):
            continue
        clave = _txt(r.get("clave"), 40)
        if not re.fullmatch(r"(cita|doc):\d{1,10}", clave):
            continue
        if r.get("eliminada"):
            db.execute("DELETE FROM portal_clinica WHERE clave=?", (clave,))
            n += 1
            continue
        rut_n = str(r.get("rut_norm") or "")
        tipo = _txt(r.get("tipo"), 20)
        fecha = _txt(r.get("fecha"), 10)
        if not re.fullmatch(r"P[0-9A-Z]{5,}|[0-9]{6,9}K?|[0-9]{7,9}", rut_n) or tipo not in TIPOS_PORTAL \
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fecha):
            continue
        html = str(r.get("html") or "") if tipo != "consulta" else ""
        if len(html) > 800_000:
            html = ""
        datos_pdf = ""
        if tipo != "consulta" and isinstance(r.get("datos"), dict):
            datos_pdf = json.dumps(r["datos"], ensure_ascii=False)
            if len(datos_pdf) > 200_000:
                datos_pdf = ""
        db.execute("""INSERT INTO portal_clinica (clave, rut_norm, tipo, fecha, hora, titulo, profesional, especialidad, estado,
                codigo, anulado, html, datos, actualizado) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(clave) DO UPDATE SET rut_norm=excluded.rut_norm, tipo=excluded.tipo, fecha=excluded.fecha, hora=excluded.hora,
                titulo=excluded.titulo, profesional=excluded.profesional, especialidad=excluded.especialidad, estado=excluded.estado,
                codigo=excluded.codigo, anulado=excluded.anulado, html=excluded.html, datos=excluded.datos, actualizado=excluded.actualizado""",
                   (clave, rut_n, tipo, fecha, _txt(r.get("hora"), 5), _txt(r.get("titulo"), 120), _txt(r.get("profesional"), 120),
                    _txt(r.get("especialidad"), 120), _txt(r.get("estado"), 20), _txt(r.get("codigo"), 20),
                    1 if r.get("anulado") else 0, html, datos_pdf, ahora()))
        ch = _txt(r.get("clave_hash"), 300)
        if ch.startswith("scrypt$"):
            db.execute("""INSERT INTO portal_pacientes (rut_norm, clave_hash, actualizado) VALUES (?,?,?)
                ON CONFLICT(rut_norm) DO UPDATE SET clave_hash=excluded.clave_hash, actualizado=excluded.actualizado""",
                       (rut_n, ch, ahora()))
        n += 1
    db.commit()
    return jsonify(ok=True, recibidos=n)


@app.route("/api/integracion/estados")
def estados_para_agenda():
    """Avance de cada examen (imágenes recibidas, informado, entregado) para la agenda."""
    if not _token_ok():
        abort(404)
    desde = request.args.get("desde", "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", desde):
        desde = (date.today() - timedelta(days=60)).isoformat()
    unir_estudios()
    _worklist_seguro()
    out = [{"accesion": o["accesion"], "estado": e, "detalle": d}
           for o, e, d in (estado_de(o) for o in get_db().execute(
               "SELECT * FROM ordenes WHERE fecha>=? AND eliminada=0 AND estudio_id!=''", (desde,)).fetchall())
           if e]
    # Exámenes cuyo estudio se borró del PACS: la agenda debe volver a mostrarlos sin imágenes
    out += [{"accesion": o["accesion"], "estado": "sin_imagenes", "detalle": {}}
            for o in get_db().execute("SELECT accesion FROM ordenes WHERE fecha>=? AND eliminada=0 AND estudio_id='' "
                                      "AND COALESCE(borrado_en,'')!=''", (desde,)).fetchall()]
    # pacs_url: la agenda la usa para el botón «Ver en el PACS»
    return jsonify(estados=out, pacs_url=Config.PUBLIC_BASE_URL)


# Modalidades DICOM que puede enviar cada equipo de la agenda
FAMILIA = {"tc": {"CT"}, "rx": {"CR", "DX", "DR", "RF", "OT"}, "eco": {"US"}}


# Citas que no son un examen sino un complemento del examen de esa visita (se agendan aparte para cobrarlos):
# «Contraste», «Medio de contraste», «Sedación», «Anestesia», «Insumo». No cuentan al unir la cita con su estudio
# y en el portal se muestran junto al examen («TC de tórax + Contraste»).
_COMPLEMENTO = re.compile(r"^((MEDIO|MATERIAL|DOSIS)( DE)? )?CONTRASTE\b|^(SEDACION|ANESTESIA|INSUMOS?)\b")


def es_complemento(examen):
    t = unicodedata.normalize("NFKD", str(examen or "")).encode("ascii", "ignore").decode().upper().strip()
    return bool(t) and bool(_COMPLEMENTO.match(t))


def estudios_de_orden(db, accesion):
    """Todos los estudios unidos a una orden (el primero que llegó va primero)."""
    return [r[0] for r in db.execute("SELECT estudio_id FROM orden_estudios WHERE accesion=? ORDER BY unido_en, rowid",
                                     (accesion,))]


def orden_unida(db, estudio_id):
    """Orden de la agenda a la que está unido un estudio (o None)."""
    return db.execute("""SELECT o.* FROM orden_estudios x JOIN ordenes o ON o.accesion=x.accesion
        WHERE x.estudio_id=? AND o.eliminada=0""", (estudio_id,)).fetchone()


PARTICULAS = {"DE", "DEL", "LA", "LAS", "LOS", "Y", "SAN", "SANTA", "VAN", "VON", "DI", "DA"}


def separar_nombre(nombre):
    """«Francisca Belén Salazar Rojas» (nombres y luego apellidos, como se escribe en la agenda) -> (apellidos, nombres).
    Se toman los dos últimos como apellidos («de la Fuente» cuenta como uno). Es una propuesta: la persona la revisa."""
    grupos, previas = [], []
    for w in (nombre or "").upper().replace("^", " ").split():
        previas.append(w)
        if w not in PARTICULAS:
            grupos.append(" ".join(previas))
            previas = []
    if previas:
        grupos.append(" ".join(previas))
    if len(grupos) < 2:
        return " ".join(grupos), ""
    n = 2 if len(grupos) > 2 else 1
    return " ".join(grupos[-n:]), " ".join(grupos[:-n])


def nombre_en_agenda(estudio_id, paciente_id):
    """Nombre con que está el paciente en la agenda, solo si el RUT es el mismo: {apellidos, nombres} o None.
    Primero la cita unida al estudio; si no hay, su última cita."""
    clave = doc_norm(paciente_id)
    if not doc_ok(clave):
        return None
    db = get_db()
    o = orden_unida(db, estudio_id)
    if not (o and o["paciente"] and mismo_doc(clave, o["rut_norm"])):
        claves = doc_claves(clave)
        o = db.execute("SELECT * FROM ordenes WHERE rut_norm IN (%s) AND eliminada=0 AND paciente<>'' "
                       "ORDER BY fecha DESC, hora DESC LIMIT 1" % ",".join("?" * len(claves)), claves).fetchone()
    if not o:
        return None
    apellidos, nombres = separar_nombre(o["paciente"])
    return {"apellidos": apellidos[:64], "nombres": nombres[:64]} if apellidos and nombres else None


def _usados(db):
    return {r[0] for r in db.execute("SELECT estudio_id FROM orden_estudios")}


def _n_examenes(o):
    try:
        return max(1, len(json.loads(o["examenes"] or "[]")))
    except ValueError:
        return 1


def aplicar_medico(db, o):
    """El médico solicitante de la cita pasa a todos sus estudios: queda como solicitante (sale en el informe) y,
    si es un médico del centro (usuario del PACS), recibe acceso para ver cada estudio con su usuario."""
    for eid in estudios_de_orden(db, o["accesion"]):
        _aplicar_medico_estudio(db, o, eid)


def _aplicar_medico_estudio(db, o, eid):
    nombre = (o["medico"] or "").strip().upper()
    mid = o["medico_id"] if "medico_id" in o.keys() else 0
    db.execute("INSERT OR IGNORE INTO estudio_meta (estudio_id) VALUES (?)", (eid,))
    if nombre:
        db.execute("UPDATE estudio_meta SET solicitante_manual=? WHERE estudio_id=?", (nombre, eid))
        # el informe en curso (no validado) toma el médico de la cita si no se escribió otro a mano
        db.execute("UPDATE informes SET solicitante=? WHERE estudio_id=? AND estado!='firmado' AND "
                   "COALESCE(solicitante,'') IN ('', ?)", (nombre, eid, nombre))
    # accesos que vienen de la agenda: se reemplazan por el médico actual de la cita
    db.execute("DELETE FROM estudio_accesos WHERE estudio_id=? AND origen='agenda' AND usuario_id!=?", (eid, mid or 0))
    if mid and db.execute("SELECT 1 FROM usuarios u JOIN perfiles p ON p.id=u.perfil_id "
                          "WHERE u.id=? AND u.activo=1 AND p.solo_solicitados=1", (mid,)).fetchone():
        db.execute("INSERT OR IGNORE INTO estudio_accesos (estudio_id, usuario_id, asignado_por, asignado_en, origen) "
                   "VALUES (?,?,NULL,?,'agenda')", (eid, mid, ahora()))


def _unir(db, o, estudio_id, como):
    db.execute("INSERT OR IGNORE INTO orden_estudios (estudio_id, accesion, como, unido_en) VALUES (?,?,?,?)",
               (estudio_id, o["accesion"], como, ahora()))
    # el primer estudio queda como principal de la cita (estado en la agenda, botón «Ver en el PACS»)
    db.execute("UPDATE ordenes SET estudio_id=? WHERE accesion=? AND estudio_id=''", (estudio_id, o["accesion"]))
    _aplicar_medico_estudio(db, db.execute("SELECT * FROM ordenes WHERE accesion=?", (o["accesion"],)).fetchone(), estudio_id)
    # Correo y teléfono del paciente para enviarle el informe
    db.execute("INSERT OR IGNORE INTO estudio_meta (estudio_id) VALUES (?)", (estudio_id,))
    db.execute("""UPDATE estudio_meta SET paciente_email=CASE WHEN COALESCE(paciente_email,'')='' THEN ? ELSE paciente_email END,
        paciente_telefono=CASE WHEN COALESCE(paciente_telefono,'')='' THEN ? ELSE paciente_telefono END WHERE estudio_id=?""",
               (o["email"], o["telefono"], estudio_id))
    db.execute("INSERT INTO auditoria (ts, usuario, accion, detalle, ip) VALUES (?,?,?,?,?)",
               (ahora(), "sistema" if como != "manual" else "", "unir_orden", f"{o['accesion']} → {estudio_id} ({como})", ""))


def separar_estudio(db, estudio_id):
    """Quita un estudio de su cita (lo separó un usuario o se borró del PACS). Devuelve la accesión o ''."""
    x = db.execute("SELECT accesion FROM orden_estudios WHERE estudio_id=?", (estudio_id,)).fetchone()
    acc = x["accesion"] if x else ""
    db.execute("DELETE FROM orden_estudios WHERE estudio_id=?", (estudio_id,))
    db.execute("DELETE FROM estudio_accesos WHERE estudio_id=? AND origen='agenda'", (estudio_id,))
    for o in db.execute("SELECT accesion FROM ordenes WHERE estudio_id=?", (estudio_id,)).fetchall():
        acc = acc or o["accesion"]
        resto = estudios_de_orden(db, o["accesion"])
        # si quedan otros estudios, el siguiente pasa a principal; si no, la agenda vuelve a «sin imágenes»
        db.execute("UPDATE ordenes SET estudio_id=?, borrado_en=? WHERE accesion=?",
                   (resto[0] if resto else "", "" if resto else ahora(), o["accesion"]))
    return acc


def _estudios_del_dia(fecha, rut_norm):
    """Estudios de Orthanc de esa fecha cuyo PatientID es ese RUT (con o sin puntos y guion)."""
    if not doc_ok(rut_norm):
        return []
    res = pacs.post_json("/tools/find", {
        "Level": "Study", "Expand": True, "CaseSensitive": False, "Limit": 20,
        "Query": {"StudyDate": re.sub(r"\D", "", fecha), "PatientID": "*" + "*".join(rut_con_guion(doc_base(rut_norm)).replace("-", "")) + "*"},
        "RequestedTags": ["ModalitiesInStudy"]}) or []
    out = []
    for e in res:
        if not mismo_doc(doc_norm(e.get("PatientMainDicomTags", {}).get("PatientID", "")), rut_norm):
            continue
        mods = (e.get("RequestedTags", {}).get("ModalitiesInStudy") or e.get("MainDicomTags", {}).get("ModalitiesInStudy") or "")
        out.append({"id": e["ID"], "mods": {m for m in mods.split("\\") if m and m not in ("SR", "PR", "KO")}})
    return out


_repaso_hecho = False


def _palabras(nombre):
    """Palabras de un nombre sin tildes ni mayúsculas (DICOM «ILLANES LASTRA^IGNACIO» o agenda «Ignacio Illanes Lastra»)."""
    t = unicodedata.normalize("NFKD", str(nombre or "")).encode("ascii", "ignore").decode().upper()
    return {w for w in re.split(r"[^A-Z]+", t) if len(w) >= 2}


def _unir_por_nombre(db, ordenes, usados):
    """Estudios con el RUT mal escrito en el equipo (RUT no válido): se unen por nombre + fecha + tipo de equipo,
    solo si hay una única cita posible sin estudio y todas las palabras del nombre del estudio están en la cita."""
    por_fecha = {}
    for o in ordenes:
        if not o["estudio_id"] and not es_complemento(o["examen"]):
            por_fecha.setdefault(o["fecha"], []).append(o)
    for fecha, citas in por_fecha.items():
        res = pacs.post_json("/tools/find", {"Level": "Study", "Expand": True, "Limit": 200,
                                             "Query": {"StudyDate": re.sub(r"\D", "", fecha)},
                                             "RequestedTags": ["ModalitiesInStudy"]}) or []
        for e in res:
            if e["ID"] in usados:
                continue
            pt = e.get("PatientMainDicomTags", {})
            pid = pt.get("PatientID", "")
            if rut_valido(norm_rut(pid)) or not re.fullmatch(r"[\d.\-\s]*\d[\d.\-\s]*[kK]?", pid or ""):
                continue        # solo RUT mal escritos (números que no son un RUT válido)
            nombre = _palabras(pt.get("PatientName", ""))
            if len(nombre) < 2:
                continue
            mods = e.get("RequestedTags", {}).get("ModalitiesInStudy") or e.get("MainDicomTags", {}).get("ModalitiesInStudy") or ""
            mods = {m for m in mods.split("\\") if m and m not in ("SR", "PR", "KO")}
            posibles = [o for o in citas if not o["estudio_id"] and (mods & FAMILIA.get(o["equipo"], set()) or not mods)
                        and nombre <= _palabras(o["paciente"])]
            if len(posibles) == 1:
                _unir(db, posibles[0], e["ID"], "nombre (el RUT del estudio no es válido)")
                usados.add(e["ID"])


def unir_estudios():
    """Une las órdenes recientes con su estudio en Orthanc.

    1) Por número de acceso (cuando el equipo usó el worklist o el tecnólogo lo escribió).
    2) Sin worklist: por RUT + fecha + tipo de equipo, solo si hay una única coincidencia posible.
       Si el paciente tiene dos exámenes del mismo tipo ese día, no se adivina: se une a mano en el estudio."""
    global _repaso_hecho
    db = get_db()
    hoy = date.today()
    # La primera vez (al actualizar) se repasa el último mes: así se suman solos los estudios que antes
    # quedaron separados de su cita. Después basta la última semana.
    dias = 7 if _repaso_hecho else 30
    _repaso_hecho = True
    hace = (hoy - timedelta(days=dias)).isoformat()
    # Las citas ya unidas se revisan solo hasta ayer: los demás exámenes de la misma cita llegan el mismo día
    reciente = (hoy - timedelta(days=1 if dias == 7 else dias)).isoformat()
    revisar = db.execute("""SELECT * FROM ordenes WHERE eliminada=0 AND fecha>=? AND fecha<=?
        AND estado_agenda NOT IN ('cancelado','ausente') AND (estudio_id='' OR fecha>=?)""",
                         (hace, hoy.isoformat(), reciente)).fetchall()
    usados = _usados(db)
    try:
        # 0) Al actualizar: citas unidas a un estudio que ya no existe en el PACS (ej. se le corrigió el RUT con una
        #    versión anterior y el PACS le dio otro ID): se sueltan, y abajo se vuelven a unir con el estudio actual
        if dias == 30:
            for x in db.execute("""SELECT x.estudio_id FROM orden_estudios x JOIN ordenes o ON o.accesion=x.accesion
                    WHERE o.fecha>=?""", (hace,)).fetchall():
                if pacs.get_json(f"/studies/{x['estudio_id']}") is None:
                    separar_estudio(db, x["estudio_id"])
                    usados.discard(x["estudio_id"])
            revisar = db.execute("""SELECT * FROM ordenes WHERE eliminada=0 AND fecha>=? AND fecha<=?
                AND estado_agenda NOT IN ('cancelado','ausente') AND (estudio_id='' OR fecha>=?)""",
                                 (hace, hoy.isoformat(), reciente)).fetchall()
        # 1) Por número de acceso: todos los estudios con ese número quedan unidos a la cita
        for o in revisar[:400]:
            res = pacs.post_json("/tools/find", {"Level": "Study", "Query": {"AccessionNumber": o["accesion"]}, "Limit": 12}) or []
            for r in res:
                estudio_id = r if isinstance(r, str) else r.get("ID", "")
                if estudio_id and estudio_id not in usados:
                    _unir(db, o, estudio_id, "número de acceso")
                    usados.add(estudio_id)
        # 2) Sin worklist: RUT + fecha + equipo. Si el paciente tiene una sola cita de ese equipo ese día,
        #    todos sus estudios de ese tipo y fecha son de esa cita (ej. RX de columna, pelvis y rodilla).
        grupos = {}
        for o in db.execute("""SELECT * FROM ordenes WHERE eliminada=0 AND fecha>=? AND fecha<=?
                AND estado_agenda NOT IN ('cancelado','ausente') AND rut_norm!=''""", (hace, hoy.isoformat())).fetchall():
            grupos.setdefault((o["rut_norm"], o["fecha"], o["equipo"]), []).append(o)
        for (rut, fecha, equipo), ordenes in grupos.items():
            # Las citas de complemento (ej. «Contraste») no cuentan: son parte del examen de esa visita
            reales = [x for x in ordenes if not es_complemento(x["examen"])]
            extras = [x for x in ordenes if es_complemento(x["examen"])]
            if len(reales) != 1:
                continue        # dos citas del mismo equipo el mismo día: no se adivina, se une a mano
            o = reales[0]
            if not (o["estudio_id"] and fecha < reciente):
                fam = FAMILIA.get(equipo, set())
                for e in _estudios_del_dia(fecha, rut):
                    if e["id"] not in usados and (e["mods"] & fam or not e["mods"]):
                        _unir(db, o, e["id"], "RUT y fecha")
                        usados.add(e["id"])
            # el complemento muestra en la agenda el mismo estado que su examen (con imágenes, informe listo)
            principal = db.execute("SELECT estudio_id FROM ordenes WHERE accesion=?", (o["accesion"],)).fetchone()
            if principal and principal["estudio_id"]:
                for x in extras:
                    if not x["estudio_id"]:
                        db.execute("UPDATE ordenes SET estudio_id=? WHERE accesion=? AND estudio_id=''",
                                   (principal["estudio_id"], x["accesion"]))
        # 3) RUT mal escrito en el equipo: por nombre + fecha + equipo (solo con una única cita posible)
        _unir_por_nombre(db, db.execute("""SELECT * FROM ordenes WHERE eliminada=0 AND fecha>=? AND fecha<=?
            AND estado_agenda NOT IN ('cancelado','ausente') AND estudio_id=''""", (hace, hoy.isoformat())).fetchall(), usados)
    except Exception as e:  # noqa: BLE001  (si el PACS no responde, se reintenta en la próxima consulta)
        app.logger.warning("No se pudieron unir estudios con la agenda: %s", e)
    db.commit()
    # 3) Fecha de nacimiento: si el equipo no la trajo (el tecnólogo escribió los datos sin el worklist),
    #    se completa en las imágenes con la de la agenda
    pendientes = {r["estudio_id"]: _fecha(r["fecha_nac"]) for r in db.execute(
        """SELECT oe.estudio_id, o.fecha_nac FROM ordenes o JOIN orden_estudios oe ON oe.accesion=o.accesion
           WHERE o.eliminada=0 AND o.fecha>=? AND o.fecha_nac!=''""", (hace,)).fetchall()
        if re.fullmatch(r"(19|20)\d{6}", _fecha(r["fecha_nac"])) and r["estudio_id"] not in _fnac_listos}
    if pendientes:
        completar_fnac_en_segundo_plano(pendientes)


# ---------- fecha de nacimiento desde la agenda ----------
_fnac_listos = set()          # estudios ya revisados (con fecha) en este proceso
_fnac_candado = threading.Lock()


def completar_fnac_en_segundo_plano(pendientes):
    """Pone en el PACS la fecha de nacimiento de la agenda a los estudios que llegaron sin ella.
    Corre aparte (modificar un estudio grande toma tiempo) y solo cuando el estudio terminó de llegar."""
    if _fnac_candado.locked():
        return                # ya hay una pasada en curso; lo que falte se toma en la próxima consulta
    threading.Thread(target=_completar_fnac, args=(dict(pendientes),), daemon=True, name="fnac-agenda").start()


def _completar_fnac(pendientes):
    if not _fnac_candado.acquire(blocking=False):
        return
    try:
        for eid, fnac in pendientes.items():
            try:
                st = pacs.get_json(f"/studies/{eid}")
                if not st:
                    continue
                if (st.get("PatientMainDicomTags") or {}).get("PatientBirthDate"):
                    _fnac_listos.add(eid)          # el equipo ya la trajo (o se corrigió a mano): no se toca
                    continue
                if not st.get("IsStable"):
                    continue                       # todavía llegando imágenes: la próxima vez
                nuevo = pacs.modificar_estudio(eid, {"PatientBirthDate": fnac})   # si tiene más exámenes, va a todos
                for se in st.get("Series", []):     # el visor diagnóstico vuelve a leer los datos del paciente
                    try:
                        pacs._req("DELETE", f"/series/{se}/attachments/4301")
                    except Exception:  # noqa: BLE001
                        pass
                con = sqlite3.connect(os.path.join(Config.DATA_DIR, "informes.db"), timeout=30)
                try:
                    con.execute("UPDATE informes SET paciente_fnac=? WHERE estudio_id=? AND COALESCE(paciente_fnac,'')=''",
                                (fnac, nuevo))
                    con.execute("INSERT INTO auditoria (ts, usuario, accion, detalle, ip) VALUES (?,?,?,?,?)",
                                (ahora(), "sistema", "fecha_nacimiento_agenda", f"{nuevo}: {fnac[6:8]}/{fnac[4:6]}/{fnac[:4]}", ""))
                    con.commit()
                finally:
                    con.close()
                _fnac_listos.add(nuevo)
                app.logger.info("Fecha de nacimiento de la agenda puesta en el estudio %s", nuevo)
            except Exception as e:  # noqa: BLE001 - se reintenta en la próxima consulta
                app.logger.warning("No se pudo poner la fecha de nacimiento en %s: %s", eid, e)
    finally:
        _fnac_candado.release()


def estado_de(o):
    """('imagenes'|'informado'|'entregado'|'', detalle) de una orden."""
    if not o["estudio_id"]:
        return o, "", {}
    db = get_db()
    eids = estudios_de_orden(db, o["accesion"]) or [o["estudio_id"]]
    # Con varios estudios, la cita queda «informada» cuando todos tienen su informe validado
    infs = [db.execute("SELECT id, estado, firmado_en FROM informes WHERE estudio_id=?", (e,)).fetchone() for e in eids]
    if any(not i or i["estado"] != "firmado" for i in infs):
        return o, "imagenes", {}
    marcas = ",".join("?" * len(eids))
    entregado = o["visto_portal"] or db.execute(
        f"SELECT creado FROM entregas WHERE estudio_id IN ({marcas}) AND anulado=0 ORDER BY id LIMIT 1", eids).fetchone()
    if not entregado:
        acc = db.execute(f"SELECT ultimo_acceso FROM links WHERE informe_id IN ({','.join('?' * len(infs))}) AND accesos>0 "
                         "ORDER BY id LIMIT 1", [i["id"] for i in infs]).fetchone()
        entregado = acc["ultimo_acceso"] if acc else ""
    return o, ("entregado" if entregado else "informado"), {"firmado_en": max(i["firmado_en"] or "" for i in infs)}


def orden_de_estudio(estudio_id, accession=""):
    """Orden de la agenda que corresponde a un estudio (para mostrarla en la pantalla del estudio)."""
    db = get_db()
    o = orden_unida(db, estudio_id)
    if not o and accession:
        o = db.execute("SELECT * FROM ordenes WHERE accesion=? AND eliminada=0", (accession,)).fetchone()
        if o:
            _unir(db, o, estudio_id, "número de acceso")
            db.commit()
            o = db.execute("SELECT * FROM ordenes WHERE accesion=?", (accession,)).fetchone()
    return o


DIAS_CITA_ANTERIOR = 60     # la agenda consulta el avance de las citas de los últimos 60 días


def candidatas(est):
    """Citas de la agenda que podrían ser de este estudio (para unir a mano): mismo RUT primero, ±3 días.

    Además, las citas sin imágenes del mismo RUT de los 60 días anteriores: el paciente no vino ese día y se hizo
    el examen después. Nunca se unen solas ni vienen marcadas (otra_fecha): las elige el usuario. La cita no cambia
    de día, así que el pago y la caja quedan como están."""
    f = est.get("fecha_raw") or ""
    if len(f) < 8:
        return []
    d = date(int(f[:4]), int(f[4:6]), int(f[6:8]))
    rut = doc_norm(est.get("paciente_id"))
    claves = doc_claves(rut) if rut else [""]
    en = ",".join("?" * len(claves))
    db = get_db()
    # Citas sin imágenes, y también las ya unidas del mismo paciente (una cita con varios exámenes puede tener
    # varios estudios: este se suma a la misma cita)
    cerca = ((d - timedelta(days=3)).isoformat(), (d + timedelta(days=3)).isoformat())
    filas = db.execute("""SELECT * FROM ordenes WHERE eliminada=0 AND estado_agenda NOT IN ('cancelado') AND (
            (fecha BETWEEN ? AND ? AND (estudio_id='' OR (rut_norm IN (%s) AND rut_norm!='') OR fecha=?))
            OR (fecha>=? AND fecha<? AND estudio_id='' AND rut_norm IN (%s) AND rut_norm!=''))
        ORDER BY (rut_norm IN (%s)) DESC, ABS(julianday(fecha)-julianday(?)), hora LIMIT 15""" % (en, en, en),
                       (*cerca, *claves, d.isoformat(),
                        (d - timedelta(days=DIAS_CITA_ANTERIOR)).isoformat(), cerca[0], *claves,
                        *claves, d.isoformat())).fetchall()
    return [dict(o, mismo_rut=mismo_doc(o["rut_norm"], rut), n_estudios=len(estudios_de_orden(db, o["accesion"])),
                 otra_fecha=o["fecha"] < cerca[0]) for o in filas]


def fecha_cl(iso):
    """2026-12-04 → 04/12/2026."""
    return "/".join(reversed(iso.split("-"))) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", iso or "") else (iso or "")


app.jinja_env.filters["fecha_cl"] = fecha_cl


@app.route("/agenda/<accesion>")
@login_requerido()
def desde_agenda(accesion):
    """Botón «Ver en el PACS» de la agenda: abre la ficha del paciente (todos sus exámenes), marcando ese examen."""
    db = get_db()
    o = db.execute("SELECT rut_norm, estudio_id FROM ordenes WHERE accesion=? AND eliminada=0", (accesion,)).fetchone()
    if o and not o["estudio_id"]:
        unir_estudios()
        o = db.execute("SELECT rut_norm, estudio_id FROM ordenes WHERE accesion=? AND eliminada=0", (accesion,)).fetchone()
    if o and doc_ok(o["rut_norm"]):
        return redirect(url_for("ficha_paciente", rut=rut_con_guion(o["rut_norm"]), acc=accesion))
    if o and o["estudio_id"]:
        return redirect(url_for("estudio", estudio_id=o["estudio_id"]))
    flash(f"No se encontró el examen N° {accesion} en el PACS.", "error")
    return redirect(url_for("lista", q=accesion, desde="2000-01-01"))


@app.route("/ficha/<rut>")
@login_requerido()
def ficha_paciente(rut):
    """Ficha del paciente: todos sus exámenes en el PACS (de cualquier fecha) y sus citas de la agenda,
    unidos por el RUT. Cada usuario ve solo los exámenes que su perfil le permite."""
    from permisos import restringido
    from rutas_trabajo import armar_lista
    rn = doc_norm(rut)
    if not doc_ok(rn):
        abort(404)
    u = usuario_actual()
    estudios, _ = armar_lista({"q": rut_con_guion(doc_base(rn))})
    estudios = [e for e in estudios if mismo_doc(doc_norm(e["paciente_id"]), rn)]
    estudios.sort(key=lambda e: -(e["llegada"].timestamp() if e["llegada"] else 0))
    db = get_db()
    claves = doc_claves(rn)
    ordenes = db.execute("SELECT * FROM ordenes WHERE rut_norm IN (%s) AND eliminada=0 ORDER BY fecha DESC, hora DESC"
                         % ",".join("?" * len(claves)), claves).fetchall()
    por_estudio = {eid: o for o in ordenes for eid in estudios_de_orden(db, o["accesion"])}
    for e in estudios:
        o = por_estudio.get(e["id"])
        e["accesion_agenda"] = o["accesion"] if o else ""
    # Citas de la agenda que aún no tienen imágenes (solo para quien ve todo el archivo)
    citas = [] if restringido(u) else [o for o in ordenes if not o["estudio_id"]
                                       and (o["estado_agenda"] or "") not in ("cancelado",)]
    base = estudios[0] if estudios else None
    o0 = ordenes[0] if ordenes else None
    paciente = {
        "nombre": (base["paciente_nombre"] if base else "") or (o0["paciente"] if o0 else "") or "(sin nombre)",
        "rut": (base["paciente_id"] if base else "") or rut_con_guion(rn),
        "edad": base["edad"] if base else "",
        "sexo": base["paciente_sexo"] if base else "",
        "fnac": (base["paciente_fnac"] if base else "") or (
            "/".join(reversed(o0["fecha_nac"].split("-"))) if o0 and o0["fecha_nac"] else ""),
        "telefono": "" if restringido(u) else next((o["telefono"] for o in ordenes if o["telefono"]), ""),
        "email": "" if restringido(u) else next((o["email"] for o in ordenes if o["email"]), ""),
    }
    if not estudios and not citas:
        flash("No hay exámenes de ese RUT que puedas ver.", "error")
        return redirect(url_for("lista"))
    registrar("ver_ficha", rut_con_guion(rn))
    return render_template("ficha.html", p=paciente, estudios=estudios, citas=citas, marcar=request.args.get("acc", ""))


@app.route("/estudio/<estudio_id>/orden", methods=["POST"])
@login_requerido("editar_paciente")
def unir_orden(estudio_id):
    from core import estudio_visible
    estudio_visible(estudio_id)
    db = get_db()
    if request.form.get("accion") == "quitar":
        separar_estudio(db, estudio_id)
        db.commit()
        registrar("separar_orden", estudio_id)
        flash("El estudio quedó separado de la cita de la agenda.", "ok")
    else:
        acc = request.form.get("accesion", "")
        o = db.execute("SELECT * FROM ordenes WHERE accesion=? AND eliminada=0", (acc,)).fetchone()
        if not o:
            abort(404)
        if orden_unida(db, estudio_id):
            flash("Este estudio ya está unido a una cita.", "error")
        else:
            otros = len(estudios_de_orden(db, acc))
            _unir(db, o, estudio_id, "manual")
            db.commit()
            registrar("unir_orden", f"{acc} → {estudio_id}")
            flash(f"Estudio unido a la cita {acc} de la agenda" +
                  (f" (la cita ya tenía {otros} estudio{'s' if otros > 1 else ''}: ahora el médico solicitante ve todos)."
                   if otros else "."), "ok")
    return redirect(url_for("estudio", estudio_id=estudio_id))


app.jinja_env.globals["orden_agenda"] = lambda est: orden_de_estudio(est["id"], est.get("accession", "")) if est else None
# RUT del estudio distinto al de la cita unida (ej. mal escrito en el equipo): el estudio lo avisa para corregirlo
app.jinja_env.globals["rut_distinto"] = lambda est, o: bool(o and o["rut_norm"] and est and
                                                           not mismo_doc(doc_norm(est.get("paciente_id", "")), o["rut_norm"]))
app.jinja_env.globals["citas_candidatas"] = lambda est: candidatas(est) if est and TOKEN else []


# ------------------------------------------------------------------ worklist DICOM
def _uid_estudio(accesion):
    """StudyInstanceUID fijo para cada número de acceso (prefijo 2.25 + UUID)."""
    return "2.25." + str(uuid.uuid5(uuid.NAMESPACE_URL, f"pacs-informes/{Config.INSTANCIA}/{accesion}").int)


def _fecha(d):
    return re.sub(r"\D", "", d or "")[:8]


def _worklist_seguro():
    """El worklist nunca debe frenar la recepción de órdenes: si falla, queda en el registro y se reintenta."""
    try:
        escribir_worklist()
    except Exception as e:  # noqa: BLE001
        app.logger.warning("No se pudo escribir el worklist: %s", e)


def escribir_worklist():
    """Reescribe los archivos .wl de la carpeta del worklist (hoy y los días siguientes)."""
    if not WORKLIST_DIR:
        return
    try:
        from pydicom.dataset import Dataset, FileMetaDataset
        from pydicom.uid import ExplicitVRLittleEndian
    except ImportError:
        app.logger.warning("Falta pydicom: el worklist está desactivado")
        return
    os.makedirs(WORKLIST_DIR, exist_ok=True)
    hoy = date.today()
    hasta = (hoy + timedelta(days=MWL_DIAS)).isoformat()
    filtro = "" if MWL_INCLUIR == "todos" else "AND (pagado=1 OR estado_agenda IN ('llego','atendido'))"
    db = get_db()
    # Una cita con varios exámenes sigue en el equipo (el mismo día) hasta que lleguen tantos estudios como exámenes:
    # así el tecnólogo elige al paciente del worklist para cada uno (columna, pelvis, rodilla...)
    filas = [o for o in db.execute(f"""SELECT * FROM ordenes WHERE eliminada=0 AND fecha>=? AND fecha<=?
        AND (estudio_id='' OR fecha=?) AND estado_agenda NOT IN ('cancelado','ausente') {filtro} ORDER BY fecha, hora""",
                                   (hoy.isoformat(), hasta, hoy.isoformat())).fetchall()
             if not o["estudio_id"] or len(estudios_de_orden(db, o["accesion"])) < _n_examenes(o)]
    with open(os.path.join(WORKLIST_DIR, ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        deseados = set()
        for o in filas:
            nombre = f"{o['accesion']}.wl"
            deseados.add(nombre)
            ds = Dataset()
            ds.SpecificCharacterSet = MWL_CHARSET
            ds.AccessionNumber = o["accesion"]
            ds.PatientName = (o["paciente"] or "").upper().replace("^", " ")
            ds.PatientID = rut_con_guion(o["rut_norm"]) if o["rut_norm"] else o["accesion"]
            ds.PatientBirthDate = _fecha(o["fecha_nac"])
            ds.PatientSex = ""
            ds.ReferringPhysicianName = (o["medico"] or "").upper().replace("^", " ")
            ds.RequestedProcedureID = o["accesion"]
            ds.RequestedProcedureDescription = (o["examen"] or "").upper()[:64]
            ds.StudyInstanceUID = _uid_estudio(o["accesion"])
            ds.InstitutionName = (Config.CENTRO_NOMBRE or "")[:64]
            sps = Dataset()
            sps.Modality = o["modalidad"] or MODALIDAD.get(o["equipo"], "OT")
            sps.ScheduledStationAETitle = AET_EQUIPO.get(o["equipo"], "")
            sps.ScheduledProcedureStepStartDate = _fecha(o["fecha"])
            sps.ScheduledProcedureStepStartTime = re.sub(r"\D", "", o["hora"] or "")[:4] + "00"
            sps.ScheduledProcedureStepDescription = (o["examen"] or "").upper()[:64]
            sps.ScheduledProcedureStepID = o["accesion"]
            sps.ScheduledPerformingPhysicianName = ""
            ds.ScheduledProcedureStepSequence = [sps]
            meta = FileMetaDataset()
            meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.31"
            meta.MediaStorageSOPInstanceUID = _uid_estudio(o["accesion"] + "-wl")
            meta.TransferSyntaxUID = ExplicitVRLittleEndian
            ds.file_meta = meta
            ds.preamble = b"\0" * 128
            tmp = os.path.join(WORKLIST_DIR, "." + nombre + ".tmp")
            try:
                ds.save_as(tmp, enforce_file_format=True)
            except TypeError:  # pydicom < 3
                ds.is_little_endian, ds.is_implicit_VR = True, False
                ds.save_as(tmp, write_like_original=False)
            os.replace(tmp, os.path.join(WORKLIST_DIR, nombre))
        for f in os.listdir(WORKLIST_DIR):
            if f.endswith(".wl") and f not in deseados:
                try:
                    os.remove(os.path.join(WORKLIST_DIR, f))
                except OSError:
                    pass


# ------------------------------------------------------------------ portal del paciente
def _rut_paciente():
    rut, hasta = session.get("paciente_rut"), session.get("paciente_hasta", "")
    if not rut or hasta < ahora():
        session.pop("paciente_rut", None)
        return None
    return rut


@app.route("/paciente", methods=["GET", "POST"])
def portal_ingreso():
    if request.method == "GET" and _rut_paciente():
        return redirect(url_for("portal_examenes"))
    if request.method == "POST":
        rut = doc_norm(request.form.get("rut"))
        clave = re.sub(r"\s", "", request.form.get("clave", "")).upper()
        db = get_db()
        ipx = request.remote_addr or ""
        hace15 = (datetime.now() - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
        fallos = db.execute("SELECT COUNT(*) FROM auditoria WHERE accion='portal_fallido' AND (usuario=? OR ip=?) AND ts>?",
                            (rut, ipx, hace15)).fetchone()[0]
        if fallos >= 8:
            flash("Demasiados intentos. Espera 15 minutos e inténtalo de nuevo.", "error")
            return render_template("paciente.html", modo="ingreso", c=centro_info()), 429
        p = db.execute("SELECT * FROM portal_pacientes WHERE rut_norm=?", (rut,)).fetchone() if rut else None
        # Paciente extranjero: en la agenda se guarda como «PAS AB123456», pero el paciente escribe solo su
        # pasaporte o N° de documento
        doc = re.sub(r"[^0-9A-Z]", "", (request.form.get("rut") or "").upper())
        if not p and len(doc) >= 5:
            p = db.execute("SELECT * FROM portal_pacientes WHERE rut_norm=?", ("PPAS" + doc,)).fetchone()
            if p:
                rut = p["rut_norm"]
        if p and verificar_clave_agenda(clave, p["clave_hash"]):
            for k in [k for k in session if k.startswith("lk_")]:
                session.pop(k, None)
            session["paciente_rut"] = rut
            session["paciente_hasta"] = (datetime.now() + timedelta(minutes=PORTAL_MINUTOS)).strftime("%Y-%m-%d %H:%M:%S")
            auditar(rut, "portal_ingreso", "", ipx)
            return redirect(url_for("portal_examenes"))
        auditar(rut or "?", "portal_fallido", "", ipx)
        flash("RUT/pasaporte o clave incorrectos. Revisa la hoja que te entregaron en recepción.", "error")
    return render_template("paciente.html", modo="ingreso", c=centro_info())


@app.route("/paciente/salir", methods=["POST"])
def portal_salir():
    for k in [k for k in session if k.startswith("paciente_") or k.startswith("lk_")]:
        session.pop(k, None)
    return redirect(url_for("portal_ingreso"))


def _examenes_de(rut):
    db = get_db()
    hoy = date.today().isoformat()
    out, vistos = [], set()
    claves = doc_claves(rut)
    complementos = []
    for o in db.execute("""SELECT * FROM ordenes WHERE rut_norm IN (%s) AND eliminada=0
            AND estado_agenda NOT IN ('cancelado','ausente') ORDER BY fecha DESC, hora DESC LIMIT 60"""
                        % ",".join("?" * len(claves)), claves).fetchall():
        if es_complemento(o["examen"]):
            complementos.append(o)        # se muestran junto a su examen (ver más abajo)
            continue
        eids = estudios_de_orden(db, o["accesion"]) if o["estudio_id"] else []
        # Cita con varios estudios: un informe por estudio (ej. columna, pelvis y rodilla)
        for eid in eids:
            vistos.add(eid)
            inf = db.execute("SELECT id, estado, firmado_en, descripcion, fecha_estudio FROM informes WHERE estudio_id=?",
                             (eid,)).fetchone()
            listo = bool(inf and inf["estado"] == "firmado")
            # El examen se hizo otro día que el de la cita: el paciente ve la fecha en que se lo hizo
            fe = (inf["fecha_estudio"] if inf else "") or ""
            fe = f"{fe[:4]}-{fe[4:6]}-{fe[6:8]}" if re.fullmatch(r"\d{8}", fe) else o["fecha"]
            out.append({"fecha": fe, "hora": o["hora"] if fe == o["fecha"] else "", "fecha_cita": o["fecha"],
                        "examen": ((inf["descripcion"] if inf and len(eids) > 1 else "") or o["examen"] or "Examen"),
                        "estado": "listo" if listo else "proceso",
                        "estado_txt": "Informe disponible" if listo else "Examen realizado · informe en proceso",
                        "informe_id": inf["id"] if listo else None, "firmado_en": inf["firmado_en"] if inf else "",
                        "estudio_id": eid, "equipo": o["equipo"] or ""})
        if eids:
            continue
        if o["pagado"] or o["estado_agenda"] in ("llego", "atendido"):
            estado, txt = "proceso", "Examen realizado · informe en proceso"
        elif o["fecha"] >= hoy:
            estado, txt = "agendado", "Agendado"
        else:
            continue
        out.append({"fecha": o["fecha"], "hora": o["hora"], "examen": o["examen"] or "Examen", "estado": estado,
                    "estado_txt": txt, "informe_id": None, "firmado_en": "", "estudio_id": "", "equipo": o["equipo"] or ""})
    # Complemento (ej. «Contraste»): junto al examen de ese día y equipo; si no hay examen, como cita propia
    for o in complementos:
        nombre = (o["examen"] or "").strip().capitalize()
        examen = next((e for e in out if e.get("fecha_cita", e["fecha"]) == o["fecha"] and e.get("equipo") == (o["equipo"] or "")), None)
        if examen:
            if nombre.lower() not in examen["examen"].lower():
                examen["examen"] += f" + {nombre}"
            continue
        if o["pagado"] or o["estado_agenda"] in ("llego", "atendido"):
            estado, txt = "proceso", "Examen realizado · informe en proceso"
        elif o["fecha"] >= hoy:
            estado, txt = "agendado", "Agendado"
        else:
            continue
        out.append({"fecha": o["fecha"], "hora": o["hora"], "examen": o["examen"] or "Examen", "estado": estado,
                    "estado_txt": txt, "informe_id": None, "firmado_en": "", "estudio_id": "", "equipo": o["equipo"] or ""})
    # Informes validados del mismo paciente que no quedaron unidos a una cita (ej: exámenes anteriores, o la cita no se
    # unió sola con su estudio). Pasaporte / documento extranjero: la clave es «P» + el número, y en las imágenes viene
    # sin la «P»; se busca por el número y se confirma con doc_norm() (así un RUT con los mismos dígitos no calza).
    numeros = [c[1:] if es_pasaporte(c) else c for c in claves]
    for inf in db.execute("""SELECT id, estudio_id, fecha_estudio, descripcion, firmado_en, paciente_id FROM informes
            WHERE estado='firmado' AND UPPER(REPLACE(REPLACE(REPLACE(paciente_id,'.',''),'-',''),' ','')) IN (%s)
            ORDER BY fecha_estudio DESC LIMIT 60""" % ",".join("?" * len(numeros)), numeros).fetchall():
        if inf["estudio_id"] in vistos or not mismo_doc(doc_norm(inf["paciente_id"]), rut):
            continue
        vistos.add(inf["estudio_id"])
        f = inf["fecha_estudio"] or ""
        out.append({"fecha": f"{f[:4]}-{f[4:6]}-{f[6:8]}" if len(f) == 8 else f, "hora": "",
                    "examen": inf["descripcion"] or "Examen", "estado": "listo", "estado_txt": "Informe disponible",
                    "informe_id": inf["id"], "firmado_en": inf["firmado_en"] or "", "estudio_id": inf["estudio_id"]})
    out.sort(key=lambda e: (e["fecha"], e["hora"]), reverse=True)
    return out


ESTADO_CONSULTA = {"agendado": "Agendada", "confirmado": "Confirmada", "llego": "En atención", "atendido": "Atendida",
                   "ausente": "No asistió"}


def _clinica_de(rut):
    """Consultas médicas (anteriores y próximas) y documentos emitidos al paciente (módulo clínico de la agenda)."""
    filas = get_db().execute("SELECT rowid AS id, * FROM portal_clinica WHERE rut_norm IN (%s) ORDER BY fecha DESC, hora DESC LIMIT 200"
                             % ",".join("?" * len(doc_claves(rut))), doc_claves(rut)).fetchall()
    hoy = date.today().isoformat()
    consultas = [dict(f, estado_txt=ESTADO_CONSULTA.get(f["estado"], f["estado"] or ""), proxima=f["fecha"] >= hoy
                      and f["estado"] in ("agendado", "confirmado"))
                 for f in filas if f["tipo"] == "consulta" and f["estado"] != "cancelado"]
    documentos = [dict(f) for f in filas if f["tipo"] != "consulta" and f["html"]]
    return consultas, documentos


SECCIONES_PORTAL = {
    "examenes": "Mis exámenes", "recetas": "Recetas", "ordenes": "Órdenes de exámenes",
    "documentos": "Certificados e indicaciones", "horas": "Mis horas",
}
GRUPO_DOC = {"receta": "recetas", "orden": "ordenes", "interconsulta": "ordenes", "certificado": "documentos",
             "indicaciones": "documentos"}


@app.route("/paciente/examenes")
def portal_examenes():
    rut = _rut_paciente()
    if not rut:
        return redirect(url_for("portal_ingreso"))
    db = get_db()
    o = db.execute("SELECT paciente FROM ordenes WHERE rut_norm=? ORDER BY fecha DESC LIMIT 1", (rut,)).fetchone()
    examenes = _examenes_de(rut)
    consultas, documentos = _clinica_de(rut)
    for d in documentos:
        d["grupo"] = GRUPO_DOC.get(d["tipo"], "documentos")
    # Con recetas, órdenes u horas médicas el portal se ordena en un inicio con accesos (como una app);
    # solo con exámenes de imágenes se ve como siempre: la lista de exámenes
    clinico = bool(consultas or documentos)
    seccion = request.args.get("s", "")
    seccion = seccion if clinico and seccion in SECCIONES_PORTAL else ("inicio" if clinico else "")
    # Lo nuevo de cada sección desde la última vez que el paciente la abrió
    fila = db.execute("SELECT vistos FROM portal_pacientes WHERE rut_norm=?", (rut,)).fetchone()
    try:
        vistos = json.loads(fila["vistos"] or "{}") if fila else {}
    except ValueError:
        vistos = {}
    hoy = date.today().isoformat()
    nuevos = {"examenes": sum(1 for e in examenes if e["estado"] == "listo" and (e.get("firmado_en") or "") > vistos.get("examenes", "")),
              "horas": sum(1 for h in consultas if h["proxima"])}
    for g in ("recetas", "ordenes", "documentos"):
        nuevos[g] = sum(1 for d in documentos if d["grupo"] == g and not d["anulado"]
                        and f"{d['fecha']} {d['hora'] or '00:00'}" > vistos.get(g, ""))
    if seccion in SECCIONES_PORTAL and seccion != "horas":
        nuevos[seccion] = 0          # al abrir la sección, lo nuevo queda visto
    if seccion in SECCIONES_PORTAL and fila is not None:
        vistos[seccion] = ahora()
        db.execute("UPDATE portal_pacientes SET vistos=? WHERE rut_norm=?", (json.dumps(vistos), rut))
        db.commit()
    # Próxima hora (examen agendado o consulta médica)
    proximas = [{"fecha": e["fecha"], "hora": e["hora"] or "", "titulo": e["examen"], "detalle": "Examen de imágenes"}
                for e in examenes if e["estado"] == "agendado" and e["fecha"] >= hoy]
    proximas += [{"fecha": h["fecha"], "hora": h["hora"] or "", "titulo": h["titulo"], "detalle": h["profesional"]}
                 for h in consultas if h["proxima"]]
    proximas.sort(key=lambda x: (x["fecha"], x["hora"]))
    return render_template("paciente.html", modo="lista", c=centro_info(), examenes=examenes,
                           consultas=consultas, documentos=documentos, clinico=clinico, seccion=seccion,
                           secciones=SECCIONES_PORTAL, nuevos=nuevos, proxima=proximas[0] if proximas else None,
                           n_proximas=len(proximas), nombre=(o["paciente"] if o else ""), rut=rut_visible(rut))


@app.route("/paciente/documento/<int:doc_id>")
def portal_documento(doc_id):
    """Receta, orden u otro documento del médico, tal como se imprimió (copia guardada desde la agenda)."""
    rut = _rut_paciente()
    if not rut:
        return redirect(url_for("portal_ingreso"))
    _, documentos = _clinica_de(rut)
    d = next((x for x in documentos if x["id"] == doc_id), None)
    if not d:
        abort(404)
    auditar(rut, "portal_ver_documento", f"{d['titulo']} {d['codigo']}", request.remote_addr or "")
    nonce = secrets.token_urlsafe(12)
    btn = "padding:8px 16px;border-radius:8px;border:1px solid #1f4fd1;text-decoration:none;font:inherit;cursor:pointer"
    pdf = (f'<a href="{url_for("portal_documento_pdf", doc_id=doc_id)}" style="{btn};background:#1f4fd1;color:#fff">'
           f'Descargar PDF</a>') if d.get("datos") else ""
    barra = (f'<div style="max-width:800px;margin:14px auto 0;padding:0 12px;display:flex;gap:8px;justify-content:space-between;'
             f'flex-wrap:wrap;font:14px system-ui,sans-serif" class="no-imprimir"><a href="{url_for("portal_examenes", s=GRUPO_DOC.get(d["tipo"], "documentos"))}" '
             f'style="padding:8px 14px;border:1px solid #bbb;border-radius:8px;color:#222;text-decoration:none;background:#fff">'
             f'← Volver</a><span style="display:flex;gap:8px">'
             f'<button id="imp" style="{btn};background:#fff;color:#1f4fd1">Imprimir</button>{pdf}</span></div>'
             f'<style>@media print{{.no-imprimir{{display:none!important}}}}</style>'
             f'<script nonce="{nonce}">document.getElementById("imp").onclick=function(){{try{{window.print()}}catch(e){{}}}}</script>')
    html = d["html"]
    html = html.replace("<body>", "<body>" + barra, 1) if "<body>" in html else barra + html
    resp = make_response(html)
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Content-Security-Policy"] = (f"default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
                                               f"script-src 'nonce-{nonce}'; base-uri 'none'; form-action 'none'")
    return resp


@app.route("/paciente/documento/<int:doc_id>.pdf")
def portal_documento_pdf(doc_id):
    """El mismo documento en PDF (descarga): funciona en cualquier celular, también donde «Imprimir» no hace nada."""
    rut = _rut_paciente()
    if not rut:
        return redirect(url_for("portal_ingreso"))
    _, documentos = _clinica_de(rut)
    d = next((x for x in documentos if x["id"] == doc_id), None)
    if not d or not d.get("datos"):
        abort(404)
    try:
        datos = json.loads(d["datos"])
    except ValueError:
        abort(404)
    import documento_pdf
    pdf = documento_pdf.generar(datos, d.get("html") or "")
    auditar(rut, "portal_descargar_documento", f"{d['titulo']} {d['codigo']}", request.remote_addr or "")
    nombre = re.sub(r"[^A-Za-z0-9_-]+", "-", unicodedata.normalize("NFKD", f"{d['titulo']}-{d['fecha']}").encode("ascii", "ignore").decode()).strip("-")
    resp = make_response(pdf)
    resp.headers["Content-Type"] = "application/pdf"
    resp.headers["Content-Disposition"] = f'attachment; filename="{nombre or "documento"}.pdf"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/paciente/ver/<int:inf_id>")
def portal_ver(inf_id):
    rut = _rut_paciente()
    if not rut:
        return redirect(url_for("portal_ingreso"))
    if not any(e["informe_id"] == inf_id for e in _examenes_de(rut)):
        abort(404)
    db = get_db()
    link = link_vigente(inf_id)
    if not link:
        nuevo_link(inf_id)
        link = link_vigente(inf_id)
    session[f"lk_{link['id']}"] = True     # ya se identificó con RUT y clave: no se le pide la clave del link
    inf = db.execute("SELECT estudio_id FROM informes WHERE id=?", (inf_id,)).fetchone()
    o = orden_unida(db, inf["estudio_id"])
    primera = not (o and o["visto_portal"])
    if o and not o["visto_portal"]:
        db.execute("UPDATE ordenes SET visto_portal=? WHERE accesion=?", (ahora(), o["accesion"]))
    if primera and not db.execute("SELECT 1 FROM entregas WHERE estudio_id=? AND tipo='portal' AND anulado=0",
                                  (inf["estudio_id"],)).fetchone():
        db.execute("INSERT INTO entregas (estudio_id, tipo, detalle, usuario_id, creado) VALUES (?,?,?,?,?)",
                   (inf["estudio_id"], "portal", "Visto por el paciente en el portal", None, ahora()))
    db.commit()
    auditar(rut, "portal_ver_informe", f"informe {inf_id}", request.remote_addr or "")
    return redirect(url_for("publico", token=link["token"]))


# Imágenes del paciente aunque el informe aún no esté listo (apenas el estudio llega al PACS)
def _estudio_del_paciente(estudio_id):
    rut = _rut_paciente()
    if not rut:
        return None, None
    e = next((x for x in _examenes_de(rut) if x["estudio_id"] == estudio_id), None)
    return (rut, e) if e else (rut, None)


@app.route("/paciente/imagenes/<estudio_id>")
def portal_imagenes(estudio_id):
    rut, e = _estudio_del_paciente(estudio_id)
    if not rut:
        return redirect(url_for("portal_ingreso"))
    if not e:
        abort(404)
    auditar(rut, "portal_ver_imagenes", f"estudio {estudio_id}", request.remote_addr or "")
    from rutas_publico import visor_ohif_de
    return render_template("paciente_imagenes.html", c=centro_info(), e=e, estudio_id=estudio_id,
                           visor_ohif=visor_ohif_de(estudio_id))


@app.route("/paciente/imagenes/<estudio_id>/series")
def portal_series(estudio_id):
    rut, e = _estudio_del_paciente(estudio_id)
    if not e:
        abort(404)
    return jsonify(series=pacs.series_visor(estudio_id))


@app.route("/paciente/imagenes/<estudio_id>/img/<instancia_id>")
def portal_img(estudio_id, instancia_id):
    rut, e = _estudio_del_paciente(estudio_id)
    if not e or not pacs.instancia_pertenece(instancia_id, estudio_id):
        abort(404)
    from rutas_publico import ventana_pedida
    r = pacs.preview(instancia_id, *ventana_pedida())
    if r is None:
        abort(404)
    from flask import Response
    return Response(r.content, mimetype=r.headers.get("Content-Type", "image/png"),
                    headers={"Cache-Control": "private, max-age=3600"})


@app.after_request
def _sin_cache_portal(resp):
    if request.path.startswith("/paciente"):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp
