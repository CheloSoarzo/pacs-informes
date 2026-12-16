"""Prueba: médicos de atención ven las imágenes desde la ficha clínica, sin otra clave.

Requiere corriendo (bases nuevas, datos ficticios):
  - dev/mock_orthanc.py                                  (PACS simulado en :8042)
  - la app de informes en :8000 con ADMIN_PASSWORD=clave-prueba-123 INTEGRACION_TOKEN=token-prueba
  - la agenda en :3000 con MODULO_CLINICO=1 DEMO_DATOS=true ADMIN_CLAVE=clave-agenda-123
    PACS_URL=http://localhost:8000 PACS_PUBLICO_URL=http://localhost:8000 INTEGRACION_TOKEN=token-prueba

    python dev/prueba_ficha_imagenes.py
"""
import re
import time
from datetime import date

import requests

A, P = "http://localhost:3000", "http://localhost:8000"
fallas = 0


def chk(c, m):
    global fallas
    fallas += (not c)
    print(("OK   " if c else "FALLA ") + m)


def agenda(u):
    s = requests.Session()
    s.post(A + "/api/login", json={"usuario": u, "clave": "clave-agenda-123"})
    return s


def pacs(u, c):
    s = requests.Session()
    s.post(P + "/login", data={"usuario": u, "clave": c})
    t = s.get(P + "/").text
    m = re.search(r'name="csrf" value="([^"]+)"', t)
    s.csrf = m.group(1) if m else ""
    return s


adm = agenda("admin")
dra = agenda("drasoto")
prof = dra.get(A + "/api/clinica/yo").json()
chk(prof.get("id"), f"la médica demo está vinculada a un profesional ({prof.get('nombre')})")

# El paciente PEREZ (12.345.678-5, ficticio) tiene hora con ella; GONZALEZ (9.876.543-2) no
r = adm.post(A + "/api/citas", json={"equipo": f"m{prof['id']}", "fecha": date.today().isoformat(), "hora": "07:00",
                                     "paciente": "PEREZ SOTO JUAN ANDRES", "rut": "12.345.678-5", "sobrecupo": True})
chk(r.status_code == 201, f"cita de prueba en su agenda ({r.status_code} {r.text[:80]})")

# 1) Pase firmado desde la ficha
r = dra.post(A + "/api/clinica/imagenes", json={"rut": "12.345.678-5"})
chk(r.ok and "/clinica/entrar?t=" in r.json().get("url", ""), "la ficha entrega el enlace firmado al PACS")
url = r.json()["url"]
r = dra.post(A + "/api/clinica/imagenes", json={"rut": "9.876.543-2"})
chk(r.status_code == 403, "un paciente que no es suyo: no hay enlace (" + r.json().get("error", "") + ")")
chk(agenda("recepcion").post(A + "/api/clinica/imagenes", json={"rut": "12.345.678-5"}).status_code == 403,
    "recepción no puede pedir el enlace")

# 2) Entra al PACS sin clave y ve todo el historial del paciente
nav = requests.Session()
r = nav.get(url)
chk(r.ok and "/ficha/12345678-5" in r.url, f"entra directo a la ficha del paciente en el PACS ({r.url.replace(P, '')})")
ids = set(re.findall(r'href="/estudio/([^"]+)"', r.text))
chk({"est-ct"} <= ids and len(ids) >= 2, f"ve todo su historial, de cualquier fecha ({len(ids)} exámenes)")
chk("MARIA JOSE" not in r.text and "CATALINA" not in r.text, "no ve exámenes de otros pacientes")
chk(nav.get(P + "/estudio/est-ct").ok, "abre un examen del paciente")
chk(nav.get(P + "/estudio/est-us").status_code == 403, "no abre el examen de otro paciente")
lista = nav.get(P + "/?desde=2000-01-01").text
chk("GONZALEZ" not in lista and "MUÑOZ" not in lista and "PEREZ" in lista, "en la lista solo aparecen sus pacientes")

# 3) Visor (OHIF/Stone): Caddy pregunta a /api/auth/pacs por cada estudio
def visor(s, uid):
    return s.get(P + "/api/auth/pacs", headers={"X-Forwarded-Method": "GET",
                                                 "X-Forwarded-Uri": f"/dicom-web/studies/{uid}/series"}).status_code
chk(visor(nav, "1.2.826.0.1.1") == 200, "el visor abre las imágenes de su paciente")
chk(visor(nav, "1.2.826.0.1.2") == 403, "el visor no abre las de otro paciente")

# 4) El enlace sirve una sola vez, vence y no se puede falsificar
chk(requests.get(url).status_code == 403, "el mismo enlace no sirve dos veces")
cuerpo, firma = url.split("t=")[1].rsplit(".", 1)
chk(requests.get(P + "/clinica/entrar?t=" + cuerpo + "." + firma[:-2] + "xx").status_code == 403, "un enlace alterado no sirve")
chk(requests.get(P + "/clinica/entrar").status_code == 403, "sin enlace no entra")

# 5) Su usuario del PACS no tiene clave: no puede entrar por el login normal
s = pacs("ficha-%d" % prof["id"], "")
chk("/login" in s.get(P + "/").url, "no se puede entrar con el usuario del médico por el login")

# 6) Externos sin cambios: la lista de médicos solicitantes de la agenda no incluye a los médicos de atención
meds = requests.get(P + "/api/integracion/medicos", headers={"Authorization": "Bearer token-prueba"}).json()["medicos"]
chk(all(not m["nombre"].startswith(prof["nombre"][:6]) or "ficha" not in m.get("usuario", "") for m in meds)
    and not any(m["id"] for m in meds if m["nombre"] == f"{prof['titulo']} {prof['nombre']}".strip()),
    "los médicos de atención no aparecen como médicos solicitantes")

# 7) Auditoría
adm_p = pacs("admin", "clave-prueba-123")
aud = adm_p.get(P + "/admin/auditoria?q=ficha-").text
chk("entrada_ficha_clinica" in aud, "la entrada queda en la auditoría del PACS")
aud_ag = adm.get(A + "/api/auditoria?rut=123456785")
chk(aud_ag.ok and any(x["accion"] == "ver_imagenes" for x in aud_ag.json()), "y en la auditoría de la ficha clínica")

# 8) Médico que YA tenía cuenta en el PACS: se vincula en Profesionales y usa esa misma cuenta
t = adm_p.get(P + "/admin/usuarios").text
perf = dict((n, int(i)) for i, n in re.findall(r'<option value="(\d+)"[^>]*>([^<]+)</option>', t))
adm_p.post(P + "/admin/usuarios", data={"csrf": adm_p.csrf, "usuario": "drmora-pacs", "nombre": "Dr. Pedro Mora",
                                        "perfil_id": perf["Médicos solicitantes"], "clave": "clave-larga-123", "activo": "on"})
tec_id = perf["Tecnólogos"]
adm_p.post(P + "/admin/usuarios", data={"csrf": adm_p.csrf, "usuario": "tec1", "nombre": "TM Prueba",
                                        "perfil_id": tec_id, "clave": "clave-larga-123", "activo": "on"})
meds = adm.get(A + "/api/medicos").json()
mora_pacs = next((m["id"] for m in meds if m["nombre"] == "Dr. Pedro Mora"), None)
chk(mora_pacs, "la agenda ofrece las cuentas del PACS de los médicos")
# Hoy ya ve un examen asignado (de otro paciente), como cualquier derivador
tec = pacs("tec1", "clave-larga-123")
tec.post(P + "/estudio/est-us/acceso-medico", data={"csrf": tec.csrf, "usuario_id": mora_pacs, "accion": "agregar"})
drmora = agenda("drmora")
pm = drmora.get(A + "/api/clinica/yo").json()
profs = adm.get(A + "/api/profesionales").json()
pr = next(p for p in profs if p["id"] == pm["id"])
r = adm.put(A + f"/api/profesionales/{pm['id']}", json={**pr, "pacs_usuario_id": mora_pacs})
chk(r.ok, f"se vincula su cuenta del PACS en Profesionales ({r.status_code})")
otro = next(p for p in profs if p["id"] != pm["id"])
r = adm.put(A + f"/api/profesionales/{otro['id']}", json={**otro, "pacs_usuario_id": mora_pacs})
chk(r.status_code == 409, "la misma cuenta no se puede vincular a dos médicos")
adm.post(A + "/api/citas", json={"equipo": f"m{pm['id']}", "fecha": date.today().isoformat(), "hora": "07:15",
                                 "paciente": "PEREZ SOTO JUAN ANDRES", "rut": "12.345.678-5", "sobrecupo": True})
url = drmora.post(A + "/api/clinica/imagenes", json={"rut": "12.345.678-5"}).json()["url"]
nav2 = requests.Session()
r = nav2.get(url)
chk(r.ok and "Dr. Pedro Mora" in r.text, "entra con su misma cuenta del PACS")
usuarios = adm_p.get(P + "/admin/usuarios").text
chk(f"ficha-{pm['id']}" not in usuarios, "no se le crea una segunda cuenta")
chk(nav2.get(P + "/estudio/est-ct").ok, "ve el historial del paciente que atiende")
chk(nav2.get(P + "/estudio/est-us").ok, "y sigue viendo lo que ya tenía asignado")
chk(nav2.get(P + "/estudio/est-rx").status_code == 403, "pero no otros pacientes")
viejo = pacs("drmora-pacs", "clave-larga-123")
chk(viejo.get(P + "/estudio/est-ct").ok, "con su clave de siempre en el PACS ve lo mismo")
# Una cuenta de administrador no sirve para entrar sin clave
pa = adm.put(A + f"/api/profesionales/{pm['id']}", json={**pr, "pacs_usuario_id": 1})
url = drmora.post(A + "/api/clinica/imagenes", json={"rut": "12.345.678-5"}).json()["url"]
nav3 = requests.Session(); r = nav3.get(url)
chk(nav3.get(P + "/admin/usuarios").status_code == 403,
    "si se vincula por error una cuenta de administrador, no se usa (entra con una cuenta propia limitada)")

print(f"\n{'TODO OK' if not fallas else f'{fallas} FALLAS'}")
