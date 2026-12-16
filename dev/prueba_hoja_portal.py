"""Prueba: la hoja de acceso en línea sale SIEMPRE con la clave del paciente, en cada pago (examen o consulta médica),
y con esa misma clave el paciente entra al portal y ve todo. Requiere el PACS en :8000 y la agenda en :3000 con
MODULO_CLINICO=1 DEMO_DATOS=true conectada al PACS (base nueva). Datos ficticios."""
import datetime
import os
import re
import sqlite3
import time
from zoneinfo import ZoneInfo

import requests

A, P = "http://localhost:3000", "http://localhost:8000"
AG = os.environ.get("AGDB", "/tmp/run/w/ag/agenda.db")
fallas = 0


def chk(c, m):
    global fallas
    fallas += (not c)
    print(("OK   " if c else "FALLA ") + m)


a = requests.Session()
a.post(A + "/api/login", json={"usuario": "recepcion", "clave": "clave-agenda-123"})
hoy = datetime.datetime.now(ZoneInfo("America/Santiago")).date().isoformat()
m1 = "m%d" % sqlite3.connect(AG).execute("SELECT id FROM profesionales ORDER BY id LIMIT 1").fetchone()[0]


def cita(eq, hora, pac, rut, valor=25000):
    r = a.post(A + "/api/citas", json={"fecha": hoy, "hora": hora, "equipo": eq, "paciente": pac, "rut": rut, "prevision": "Particular",
                                       "duracion": 15, "examenes": [{"nombre": "Consulta" if eq.startswith("m") else "RX TORAX", "valor": valor}], "sobrecupo": True})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def portal(rut, clave):
    s = requests.Session()
    csrf = re.search(r'name="csrf" value="([^"]+)"', s.get(P + "/paciente").text).group(1)
    t = s.post(P + "/paciente", data={"csrf": csrf, "rut": rut, "clave": clave}).text
    return t + (s.get(P + "/paciente/examenes", params={"s": "examenes"}).text if "Mis accesos" in t else "")


RUT = "17.111.222-2"
# 1. Primera consulta médica pagada: se crea la clave
c1 = cita(m1, "16:00", "TERESA PRUEBA FICTICIA", RUT)
r = a.post(A + f"/api/citas/{c1}/pago", json={"medio": "Efectivo"}).json()
chk(r.get("portal") and r["portal"].get("estado") == "nueva" and r["portal"].get("clave"), "al pagar una CONSULTA médica se crea la clave del portal")
clave = r["portal"]["clave"]
# 2. La hoja se reimprime siempre con la misma clave (varias veces)
hojas = [a.get(A + f"/api/citas/{c1}/hoja").json() for _ in range(5)]
chk(all(h["clave"] == clave and not h["nueva"] for h in hojas), "5 reimpresiones de la hoja: siempre con la misma clave")
# 3. Segunda consulta y un examen: el paciente ya tiene clave y la hoja sale con ella
c2 = cita(m1, "16:30", "TERESA PRUEBA FICTICIA", RUT)
r2 = a.post(A + f"/api/citas/{c2}/pago", json={"medio": "Efectivo"}).json()
chk(r2["portal"]["estado"] == "existente", "segundo pago: el paciente ya tiene clave (no se cambia)")
chk(a.get(A + f"/api/citas/{c2}/hoja").json()["clave"] == clave, "la hoja de la segunda consulta sale con su clave de siempre")
c3 = cita("rx", "17:00", "TERESA PRUEBA FICTICIA", RUT, 20000)
r3 = a.post(A + f"/api/citas/{c3}/pago", json={"medio": "Efectivo"}).json()
chk(r3["portal"]["estado"] == "existente" and a.get(A + f"/api/citas/{c3}/hoja").json()["clave"] == clave,
    "la hoja del examen de imágenes también sale con la misma clave")
vistas = sqlite3.connect(AG).execute("SELECT COUNT(*) FROM portal_claves_vistas WHERE rut='171112222'").fetchone()[0]
chk(vistas >= 7, f"cada impresión de la clave queda registrada ({vistas})")
# 4. Con esa clave entra al portal y ve exámenes y horas médicas
time.sleep(4)
t = portal(RUT, clave)
chk("Mis horas" in t and "RX TORAX" in t.upper(), "con esa clave entra al portal: ve su examen y sus horas médicas")
# 5. Paciente sin clave (no ha pagado): la hoja crea la clave
c4 = cita(m1, "17:30", "MANUEL SIN CLAVE DEMO", "16.987.654-1")
h4 = a.get(A + f"/api/citas/{c4}/hoja").json()
chk(h4["clave"] and h4["nueva"], "paciente que aún no tenía clave: la hoja la crea y sale con ella")
chk(a.get(A + f"/api/citas/{c4}/hoja").json()["clave"] == h4["clave"], "y la siguiente impresión sale con la misma")
# 6. Clave antigua que no se puede recuperar: se crea una nueva y la hoja sale con ella
con = sqlite3.connect(AG)
con.execute("UPDATE portal_claves SET clave_cifrada='' WHERE rut='171112222'")
con.commit()
h5 = a.get(A + f"/api/citas/{c1}/hoja").json()
chk(h5["clave"] and h5["nueva"] and h5["clave"] != clave, "clave antigua irrecuperable: la hoja sale con una clave nueva")
time.sleep(4)
chk("Mis horas" in portal(RUT, h5["clave"]), "la clave nueva entra al portal")
chk("Mis horas médicas" not in portal(RUT, clave), "la antigua ya no sirve")
# 7. Sin RUT: no hay clave
c6 = cita(m1, "18:00", "SIN DOCUMENTO", "")
chk(a.get(A + f"/api/citas/{c6}/hoja").json().get("motivo") == "sin_rut", "cita sin RUT: avisa que falta el RUT")
# 8. Solo lectura no puede imprimir claves
print("\nFALLAS:", fallas)
