"""Corregir datos cuando el RUT corregido ya existe en el PACS como otro paciente (ej. «…-k» y «…-K»).

Necesita un Orthanc REAL (no el simulado) vacío en localhost:8042, porque el rechazo lo hace Orthanc, y la app en
localhost:8000 con ADMIN_PASSWORD=clave-prueba-123 (base nueva). Todos los datos son ficticios.
"""
import io
import re

import requests
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

B = "http://localhost:8000"; M = "http://localhost:8042"; fallas = 0


def chk(c, m):
    global fallas; fallas += (not c); print(("OK   " if c else "FALLA ") + m)


def subir(nombre, rut, desc, mod="CR", fnac="20010606", sexo="F"):
    ds = Dataset(); ds.file_meta = FileMetaDataset()
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.7"; ds.SOPInstanceUID = generate_uid()
    ds.file_meta.MediaStorageSOPClassUID = ds.SOPClassUID; ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.StudyInstanceUID = generate_uid(); ds.SeriesInstanceUID = generate_uid()
    ds.PatientName, ds.PatientID, ds.PatientBirthDate, ds.PatientSex = nombre, rut, fnac, sexo
    ds.StudyDescription, ds.Modality, ds.StudyDate, ds.StudyTime = desc, mod, "20261229", "071400"
    ds.AccessionNumber = ""; ds.InstanceNumber = 1
    ds.Rows = ds.Columns = 4; ds.SamplesPerPixel = 1; ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated = ds.BitsStored = 8; ds.HighBit = 7; ds.PixelRepresentation = 0; ds.PixelData = bytes(16)
    b = io.BytesIO(); ds.save_as(b, enforce_file_format=True)
    return requests.post(M + "/instances", data=b.getvalue()).json()["ParentStudy"], ds.StudyInstanceUID


def por_uid(uid):
    return [requests.get(f"{M}/studies/{x['ID']}").json() for x in requests.post(M + "/tools/lookup", data=uid).json()
            if x["Type"] == "Study"]


s = requests.Session(); s.post(B + "/login", data={"usuario": "admin", "clave": "clave-prueba-123"})
csrf = re.search(r'name="csrf" value="([^"]+)"', s.get(B + "/").text).group(1)


def corregir(eid, **cambios):
    d = s.get(f"{B}/estudio/{eid}/datos").json()["datos"]
    return s.post(f"{B}/estudio/{eid}/datos", data={**d, **cambios, "csrf": csrf})


# --- el caso de Rancagua: la eco llegó con «-K» y la RX con «-k» y los apellidos mezclados
eco, u_eco = subir("SOTO VERA^ANA MARIA", "11222333-K", "ECO ABD", "US")
rx, u_rx = subir("SOTO^VERA ANA", "11222333-k", "RX TORAX")
s.post(f"{B}/estudio/{rx}/notas", data={"csrf": csrf, "texto": "nota de la RX"})
r = corregir(rx, apellidos="SOTO VERA", nombres="ANA")
chk(r.ok and "No se pudo completar" not in r.text, "corregir la RX no da error")
e = por_uid(u_rx)
chk(len(e) == 1 and e[0]["PatientMainDicomTags"]["PatientID"] == "11222333-K", "la RX queda una sola vez, con el RUT en «K»")
chk(e[0]["ParentPatient"] == por_uid(u_eco)[0]["ParentPatient"], "RX y eco quedan en el mismo paciente")
chk(e[0]["PatientMainDicomTags"]["PatientName"] == "SOTO VERA^ANA MARIA", "la RX toma el nombre de sus otros exámenes")
chk("ANA MARIA SOTO VERA" in r.text and "nota de la RX" in r.text, "la pantalla avisa el nombre y la nota siguió a la RX")

# --- después se puede cambiar el nombre, y cambia en todos
r = corregir(e[0]["ID"], nombres="ANA MARÍA JOSÉ")
chk(r.ok and all(por_uid(u)[0]["PatientMainDicomTags"]["PatientName"].startswith("SOTO VERA^ANA MAR") and
                 "JOS" in por_uid(u)[0]["PatientMainDicomTags"]["PatientName"] for u in (u_eco, u_rx)),
    "volver a corregir el nombre cambia los dos exámenes")

# --- «-k» con varios exámenes: se unen todos
a1, u1 = subir("DIAZ LEON^EVA", "10333444-K", "ECO", "US")
b1, v1 = subir("DIAZ^LEON EVA", "10333444-k", "RX MANO"); b2, v2 = subir("DIAZ^LEON EVA", "10333444-k", "RX PIE")
r = corregir(b1, apellidos="DIAZ LEON", nombres="EVA", descripcion="RX MANO DERECHA")
chk(r.ok and len({por_uid(u)[0]["ParentPatient"] for u in (u1, v1, v2)}) == 1, "varios exámenes con «-k»: se unen todos")
chk(por_uid(v1)[0]["MainDicomTags"]["StudyDescription"] == "RX MANO DERECHA"
    and por_uid(v2)[0]["MainDicomTags"]["StudyDescription"] == "RX PIE", "la descripción cambia solo en el examen corregido")

# --- RUT equivocado que es de otra persona: no se mezcla nada
o, uo = subir("PINO RUZ^LUIS", "9555666-7", "TC", "CT", "19600101", "M")
x, ux = subir("PINO RUZ^CARLA", "8777888-9", "RX")
r = corregir(x, rut="9555666-7")
chk("LUIS PINO RUZ" in r.text and por_uid(ux)[0]["PatientMainDicomTags"]["PatientID"] == "8777888-9",
    "RUT de otra persona: avisa de quién es y no cambia nada")

# --- examen mal archivado en otro paciente: se mueve solo ese
m1, w1 = subir("PINO RUZ^LUIS", "9555666-7", "RX DE CARLA")
r = corregir(m1, apellidos="PINO RUZ", nombres="CARLA", rut="8777888-9")
chk(r.ok and por_uid(w1)[0]["PatientMainDicomTags"]["PatientID"] == "8777888-9"
    and por_uid(uo)[0]["PatientMainDicomTags"]["PatientID"] == "9555666-7", "examen de otra persona: se mueve solo ese examen")

# --- el paciente existente no tiene fecha de nacimiento ni sexo
n1, y1 = subir("MORA GIL^SARA", "7111222-K", "ECO", "US", "", "")
n2, y2 = subir("MORA^GIL SARA", "7111222-k", "RX")
r = corregir(n2, apellidos="MORA GIL", nombres="SARA")
chk(r.ok and por_uid(y1)[0]["ParentPatient"] == por_uid(y2)[0]["ParentPatient"], "une aunque al otro le falten datos")

print("FALLAS:", fallas)
raise SystemExit(bool(fallas))
