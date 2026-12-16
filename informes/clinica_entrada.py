"""Médicos de atención (ficha clínica de la agenda): entran al PACS sin otra clave y ven el historial de imágenes
de los pacientes que atienden.

Cómo funciona:
  1. En la ficha clínica, el médico toca «Ver imágenes». La agenda revisa que el paciente sea suyo (tiene o tuvo
     hora en su agenda, o lo atendió) y arma un pase firmado con la clave compartida INTEGRACION_TOKEN:
     quién es el médico, el RUT del paciente, y un vencimiento de 2 minutos. El pase sirve una sola vez.
  2. El PACS revisa la firma y abre la sesión del médico: con la cuenta que ya tenía en el PACS, si en la agenda
     (Profesionales → «Su usuario en el PACS») se la vincularon; si no, con un usuario propio (perfil «Médicos de
     atención») que se crea solo la primera vez, sin clave: ese solo entra desde la ficha clínica.
  3. El médico queda con acceso a ese paciente (tabla accesos_paciente) y ve todos sus exámenes, de cualquier
     fecha, con el informe recién cuando está validado. Cada entrada y cada examen abierto quedan en la auditoría.

Los médicos solicitantes externos y los usuarios que ya existían no cambian.
"""
import base64
import hashlib
import hmac
import json
import secrets
import time

from flask import abort, redirect, render_template_string, request, session, url_for
from werkzeug.security import generate_password_hash

from core import app, csrf_token, ip
from db import ahora, auditar, get_db

PERFIL = "medicos_atencion"
VIGENCIA_MAX = 300          # segundos: un pase con vencimiento más lejano se rechaza (relojes desfasados: 5 min)

SCHEMA = """
CREATE TABLE IF NOT EXISTS accesos_paciente (
    usuario_id INTEGER NOT NULL,
    rut_norm TEXT NOT NULL,
    otorgado_en TEXT NOT NULL,
    ultimo_en TEXT NOT NULL,
    origen TEXT DEFAULT 'ficha_clinica',
    PRIMARY KEY (usuario_id, rut_norm)
);
CREATE TABLE IF NOT EXISTS pases_usados (
    nonce TEXT PRIMARY KEY,
    usado_en INTEGER NOT NULL
);
"""


def _token():
    from integracion import TOKEN
    return TOKEN


def preparar_db():
    import os
    import sqlite3
    from config import Config
    con = sqlite3.connect(os.path.join(Config.DATA_DIR, "informes.db"), timeout=30)
    con.executescript(SCHEMA)
    con.commit()
    con.close()


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def leer_pase(pase):
    """Devuelve los datos del pase si la firma y el vencimiento son válidos; None si no."""
    clave = _token()
    if not clave or not pase or "." not in pase:
        return None
    cuerpo, firma = pase.rsplit(".", 1)
    esperada = base64.urlsafe_b64encode(
        hmac.new(clave.encode(), b"entrada-clinica." + cuerpo.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    if not hmac.compare_digest(firma, esperada):
        return None
    try:
        d = json.loads(_b64d(cuerpo))
    except (ValueError, json.JSONDecodeError):
        return None
    ahora_s = int(time.time())
    if not isinstance(d, dict) or not (ahora_s <= int(d.get("exp", 0)) <= ahora_s + VIGENCIA_MAX):
        return None
    if not d.get("pid") or not d.get("rut") or not d.get("n"):
        return None
    return d


def _usar_nonce(db, nonce):
    """Un pase sirve una sola vez."""
    db.execute("DELETE FROM pases_usados WHERE usado_en < ?", (int(time.time()) - 3600,))
    try:
        db.execute("INSERT INTO pases_usados (nonce, usado_en) VALUES (?, ?)", (str(nonce)[:64], int(time.time())))
        return True
    except Exception:
        return False


def _usuario_medico(db, pid, nombre):
    """Usuario del PACS del médico de atención (se crea la primera vez). Sin clave: solo entra con un pase."""
    usuario = f"ficha-{int(pid)}"
    perfil = db.execute("SELECT id FROM perfiles WHERE clave=?", (PERFIL,)).fetchone()
    if not perfil:
        abort(500, "Falta el perfil «Médicos de atención».")
    u = db.execute("SELECT * FROM usuarios WHERE usuario=?", (usuario,)).fetchone()
    nombre = str(nombre)[:120].strip() or usuario
    if not u:
        db.execute("INSERT INTO usuarios (usuario, nombre, clave_hash, perfil_id, activo, creado) VALUES (?,?,?,?,1,?)",
                   (usuario, nombre, generate_password_hash(secrets.token_urlsafe(48)), perfil[0], ahora()))
        auditar(usuario, "usuario_ficha_creado", nombre, ip())
        u = db.execute("SELECT * FROM usuarios WHERE usuario=?", (usuario,)).fetchone()
    elif u["nombre"] != nombre and not u["eliminado"]:
        db.execute("UPDATE usuarios SET nombre=? WHERE id=?", (nombre, u["id"]))
    return u


def _cuenta_existente(db, pu):
    """La cuenta que el médico ya tenía en el PACS (elegida en Profesionales de la agenda). Solo cuentas de médicos
    solicitantes: nunca un administrador ni otro perfil. None si no hay o no corresponde (entonces se crea sola)."""
    try:
        pu = int(pu or 0)
    except (TypeError, ValueError):
        return None
    if not pu:
        return None
    return db.execute("SELECT u.* FROM usuarios u JOIN perfiles p ON p.id=u.perfil_id "
                      "WHERE u.id=? AND u.eliminado=0 AND p.solo_solicitados=1 AND p.clave!='admin'", (pu,)).fetchone()


@app.route("/clinica/entrar")
def entrar_desde_ficha():
    from integracion import doc_norm, doc_ok, rut_con_guion
    d = leer_pase(request.args.get("t", ""))
    if not d:
        auditar("anónimo", "pase_ficha_invalido", "", ip())
        return render_template_string(AVISO, titulo="El enlace venció",
                                      texto="Vuelve a la ficha clínica y toca otra vez «Ver imágenes»."), 403
    db = get_db()
    if not _usar_nonce(db, d.get("j", "")):
        db.rollback()
        return render_template_string(AVISO, titulo="El enlace ya se usó",
                                      texto="Vuelve a la ficha clínica y toca otra vez «Ver imágenes»."), 403
    rn = doc_norm(d["rut"])
    if not doc_ok(rn):
        abort(400)
    u = _cuenta_existente(db, d.get("pu")) or _usuario_medico(db, d["pid"], d["n"])
    if not u["activo"] or u["eliminado"]:
        db.commit()
        auditar(u["usuario"], "pase_ficha_bloqueado", rut_con_guion(rn), ip())
        return render_template_string(AVISO, titulo="Acceso desactivado",
                                      texto="El administrador desactivó tu acceso a las imágenes."), 403
    db.execute("INSERT INTO accesos_paciente (usuario_id, rut_norm, otorgado_en, ultimo_en) VALUES (?,?,?,?) "
               "ON CONFLICT(usuario_id, rut_norm) DO UPDATE SET ultimo_en=excluded.ultimo_en",
               (u["id"], rn, ahora(), ahora()))
    db.commit()
    # Abre la sesión del médico (si había otra sesión en este navegador, se reemplaza)
    if session.get("uid") != u["id"]:
        session.clear()
        session.permanent = True
        session["uid"] = u["id"]
        csrf_token()
    auditar(u["usuario"], "entrada_ficha_clinica", rut_con_guion(rn), ip())
    acc = str(d.get("acc") or "")[:40]
    return redirect(url_for("ficha_paciente", rut=rut_con_guion(rn), **({"acc": acc} if acc else {})))


def ruts_de(u):
    """RUT (normalizados) de los pacientes que este médico de atención puede ver (una consulta por petición)."""
    from flask import g
    cache = g.setdefault("ruts_atencion", {})
    if u["id"] not in cache:
        try:
            cache[u["id"]] = {r[0] for r in get_db().execute(
                "SELECT rut_norm FROM accesos_paciente WHERE usuario_id=?", (u["id"],))}
        except Exception:     # tabla aún no creada
            cache[u["id"]] = set()
    return cache[u["id"]]


AVISO = """<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{{ titulo }}</title>
<body style="font-family:system-ui,sans-serif;max-width:28rem;margin:4rem auto;padding:0 1rem;text-align:center">
<h1 style="font-size:1.3rem">{{ titulo }}</h1><p>{{ texto }}</p></body></html>"""


preparar_db()
