"""«Corregir datos» propone el nombre de la agenda cuando el RUT es el mismo. Datos ficticios.

Requiere dev/mock_orthanc.py y la app en :8000 con ADMIN_PASSWORD=clave-prueba-123 INTEGRACION_TOKEN=token-prueba
(base nueva) y Playwright con Chrome."""
import os
from datetime import date

import requests
from playwright.sync_api import sync_playwright

P, O = "http://localhost:8000", "http://localhost:8042"; fallas = 0


def chk(c, m):
    global fallas; fallas += (not c); print(("OK   " if c else "FALLA ") + m)


def orden(acc, paciente, rut):
    r = requests.post(P + "/api/integracion/ordenes", headers={"Authorization": "Bearer token-prueba"}, json={"ordenes": [{
        "accesion": acc, "cita_id": 1, "fecha": date.today().isoformat(), "hora": "09:00", "equipo": "rx",
        "paciente": paciente, "rut": rut, "examen": "RX TORAX", "estado": "llego", "pagado": True}]})
    assert r.json()["recibidas"] == 1


def llega(eid, nombre, rut):
    requests.post(O + "/dev/llega", json={"AccessionNumber": "X" + eid, "id": eid, "PatientID": rut, "PatientName": nombre,
                                          "Modality": "CR", "StudyDescription": "RX TORAX"}).raise_for_status()


orden("A1", "Ana María Soto Vera", "11.111.111-1"); llega("est-a", "SOTO^VERA ANA", "11111111-1")
orden("A2", "Luis de la Fuente Ríos", "22.222.222-2"); llega("est-b", "DE LA FUENTE RÍOS^LUIS", "22222222-2")
llega("est-c", "PINO^RUZ CARLA", "12345678-5")
s = requests.Session(); s.post(P + "/login", data={"usuario": "admin", "clave": "clave-prueba-123"})
j = lambda e: s.get(f"{P}/estudio/{e}/datos").json()
chk(j("est-a")["agenda"] == {"apellidos": "SOTO VERA", "nombres": "ANA MARÍA"}, "propone el nombre de la agenda")
chk(j("est-b")["agenda"] is None, "si el nombre ya está bien no propone nada (y «de la» va con el apellido)")
chk(j("est-c")["agenda"] is None, "RUT sin cita en la agenda: no propone nada")

with sync_playwright() as pw:
    b = pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    pg = b.new_page(viewport={"width": 1100, "height": 800})
    pg.goto(P + "/login"); pg.fill("[name=usuario]", "admin"); pg.fill("[name=clave]", "clave-prueba-123"); pg.keyboard.press("Enter")
    pg.wait_for_load_state("networkidle"); pg.goto(P + "/estudio/est-a", wait_until="domcontentloaded")
    pg.click("[data-editar-paciente]"); pg.wait_for_selector("#dlg-paciente-agenda:visible")
    if os.environ.get("FOTO"):
        pg.locator("#dlg-paciente").screenshot(path=os.environ["FOTO"])
    pg.click("#dlg-paciente-usar")
    chk(pg.input_value("[name=apellidos]") == "SOTO VERA" and pg.input_value("[name=nombres]") == "ANA MARÍA", "el botón llena los campos")
    chk(j("est-a")["datos"]["apellidos"] == "SOTO", "todavía no se guarda nada")
    pg.click("#dlg-paciente-guardar"); pg.wait_for_load_state("domcontentloaded"); pg.wait_for_timeout(1500)
    chk(j("est-a")["datos"]["apellidos"] == "SOTO VERA" and j("est-a")["agenda"] is None, "al guardar queda corregido")
    b.close()
print("FALLAS:", fallas)
